"""Guarded browser setup steps from effective skills."""

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from loguru import logger

from core.skills_registry import resolve_effective_skills, skill_origin
from host_access import browser_cli, browser_control
from host_access.browser_domain import registrable_domain
from infra import config
from infra.database import get_db
from infra.system_package import SYSTEM_VERSION
from infra.tool_result_errors import ToolResultText
from tools.base import Tool
from tools.browser_runtime import COMMAND_FAILED, BrowserOwnerError, _execution_context, _run_owned, _run_owned_checked

_SAFE_NAME = re.compile(r"[a-z0-9-]+")
_RETRY_PAUSE_S = 1.0  # between selector waits, so an instant error is not a tight loop of browser launches
_GUARD_REFUSALS = (browser_control.PASSWORD_PAGE, browser_control.PERSON_STEP,
                   browser_control.PASSWORD_DECLINED, browser_control.PERSON_STEP_DECLINED,
                   browser_control.PASSWORD_SAVED_LOGIN.partition("{site}")[0])  # its words before the site it names
# The guard answers that put a task for the page in the person's list. Any other one leaves the next move to the agent.
_HANDED_OVER = (browser_control.PASSWORD_PAGE, browser_control.PERSON_STEP)
_NATIVE = "agent-browser command failed"  # how browser_cli starts an error in agent-browser's own words
# How agent-browser 0.31.2 starts its answer when it finds no target to act on. A covered one has its own sentence.
_NO_TARGET = ("Element not found", "Element exists but is not visible")


def _result(**value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def _stopped(**value: object) -> ToolResultText:
    """A run that stopped short and wasn't handed to the person: an error, or a step not finished or declined."""
    return ToolResultText(_result(ok=False, **value), failed=True)


async def _call(args: list[str], *, thread_id: str) -> str:
    try:
        return await _run_owned(args, thread_id=thread_id)
    except BrowserOwnerError as exc:
        if exc.text.removeprefix("Error: ").startswith(_GUARD_REFUSALS):
            return exc.text
        raise


def _allowed(url: str, domains: set[str]) -> bool:
    try:
        parsed = urlparse(url)
        return parsed.scheme in {"http", "https"} and registrable_domain(parsed.hostname or "") in domains
    except ValueError:
        return False


def _load(steps: str, thread_id: str, project_id: str | None) -> tuple[dict[str, Any] | None, str | None]:
    parts = steps.split("/")
    if len(parts) != 2 or not all(_SAFE_NAME.fullmatch(part) for part in parts):
        return None, "unknown steps file"
    db = get_db()
    try:
        skills = resolve_effective_skills(thread_id=thread_id, project_id=project_id, workspace=config.WORKSPACE, db=db)
    finally:
        db.close()
    skill = next((row for row in skills.included if row.name == parts[0]), None)
    if skill is None:
        return None, "unknown steps file"
    try:
        folder = skill.path.parent.resolve()
        steps_dir = (folder / "steps").resolve()
        path = (steps_dir / f"{parts[1]}.json").resolve()
        if steps_dir != folder / "steps" or not path.is_relative_to(steps_dir):
            return None, "unknown steps file"
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, json.JSONDecodeError):
        return None, "unknown steps file"
    origin = skill_origin(skill) or {}
    version = SYSTEM_VERSION if skill.scope == "system" else origin.get("version") or origin.get("sha256") or skill.metadata.get("version") or "unversioned"
    logger.info("browser setup steps source={} skill={} version={}", "system" if skill.scope == "system" else "installed", skill.name, version)
    return data, _validate(data)


def _validate(data: object) -> str | None:
    if not isinstance(data, dict) or not {"domains", "steps"} <= set(data) or set(data) - {"domains", "steps", "note"}:
        return "steps file must contain domains and steps"
    domains, sequence = data["domains"], data["steps"]
    if not isinstance(domains, list) or not domains or not all(isinstance(item, str) and item for item in domains):
        return "domains must be a non-empty list"
    if not isinstance(sequence, list) or not sequence:
        return "steps must be a non-empty list"
    identifiers: set[str] = set()
    allowed = {"goto": {"url", "reload"}, "click": {"selector"}, "type": {"selector", "value"},
               "wait_for": {"selector", "timeout", "ms"}}
    for step in sequence:
        if not isinstance(step, dict) or not {"id", "says", "action"} <= set(step):
            return "each step needs id, says and action"
        identifier, says, action = step["id"], step["says"], step["action"]
        if not isinstance(identifier, str) or not identifier or identifier in identifiers or not isinstance(says, str) or not says:
            return "each step needs a unique id and says"
        identifiers.add(identifier)
        if not isinstance(action, str) or action not in allowed:
            return "step action must be goto, click, type or wait_for"
        if set(step) - {"id", "says", "action"} - allowed[action]:
            return "unknown step key"
        if action == "goto" and not (step.get("reload") is True or isinstance(step.get("url"), str) and _allowed(step["url"], set(domains))):
            return "goto must use an allowed http(s) URL or reload"
        if action == "click" and not isinstance(step.get("selector"), str):
            return "click needs a selector"
        if action == "type" and (not isinstance(step.get("selector"), str) or not isinstance(step.get("value"), str)):
            return "type needs selector and value"
        if action == "wait_for":
            selector, timeout, milliseconds = step.get("selector"), step.get("timeout"), step.get("ms")
            if not ((isinstance(selector, str) and isinstance(timeout, int) and timeout > 0 and milliseconds is None) or
                    (selector is None and timeout is None and isinstance(milliseconds, int) and milliseconds > 0)):
                return "wait_for needs selector and positive timeout, or positive ms"
    return None


class BrowserRunStepsTool(Tool):
    """Run checked foreground setup steps through the guarded browser session."""

    name = "browser_run_steps"
    description = (
        "Run a browser setup file from a System or installed skill in the visible browser. Returns a safe miss or guard "
        "result so you can resume at that step. If the browser fails partway, `steps` lists what ran and `step` is the "
        "one to go on from; `may_have_run` means that step may already have run. If it is a click that creates or "
        "sends something, don't repeat it, here or by hand, even if a skill says to do the stopped step yourself, and "
        "don't look at the page to find out: call again with `start_at` set to the step after it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "steps": {"type": "string", "description": "System or installed skill step file, for example google-setup/console-project."},
            "start_at": {"type": "string", "description": "Optional step id to resume from."},
        },
        "required": ["steps"],
    }

    async def execute(self, steps: str, start_at: str | None = None, **kwargs: Any) -> str:
        thread_id, project_id = _execution_context(kwargs)
        data, error = await asyncio.to_thread(_load, steps, thread_id, project_id) if isinstance(steps, str) else (None, "unknown steps file")
        if error or data is None:
            return _stopped(error=error or "unknown steps file")
        sequence = data["steps"]
        identifiers = [step["id"] for step in sequence]
        if start_at is not None and start_at not in identifiers:
            return _stopped(error="start_at must name a step")
        begin = identifiers.index(start_at) if start_at else 0
        return await _run_steps(sequence[begin:], set(data["domains"]), thread_id)


async def _run_steps(sequence: list[dict[str, Any]], domains: set[str], thread_id: str) -> str:
    """Run ``sequence`` in order. A step is done once its command returned, so a stop after that names the next one."""
    done: list[str] = []
    sent = False  # the step's own command is out, and the browser's error says whether it may have acted
    try:
        for step in sequence:
            identifier, says = step["id"], step["says"]
            expected = step.get("selector", "action")
            if step["action"] in {"click", "type"}:
                saw, allowed, refusal = await _saw(thread_id, expected, domains)
                if refusal:
                    return _guard_result(identifier, says, refusal)
                if not allowed:
                    return _stopped(steps=done, step=identifier, says=says, saw=saw)
            sent = True
            result = await _perform(step, thread_id)
            sent = False
            if result.startswith("Error:"):
                message = result.removeprefix("Error: ")
                if message.startswith(_GUARD_REFUSALS):
                    return _guard_result(identifier, says, message)
                return await _miss(thread_id, identifier, says, expected, domains)
            done.append(identifier)
            following = sequence[len(done)] if len(done) < len(sequence) else {}
            saw, allowed, refusal = await _saw(thread_id, following.get("selector", "action"), domains)
            if refusal:
                if not following:
                    return _result(ok=True, steps=done, message=refusal)
                return _guard_result(following["id"], following["says"], refusal)
            if not allowed:
                return _stopped(steps=done, **_named(sequence, done), saw=saw)
    except BrowserOwnerError as exc:
        unsure = {"may_have_run": True} if sent and exc.may_have_run else {}
        return _stopped(error=exc.text.removeprefix("Error: "), steps=done, **_named(sequence, done), **unsure)
    return _result(ok=True, steps=done)


async def _perform(step: dict[str, Any], thread_id: str) -> str:
    """Run one step's command and return its answer; a wait for something on the page tries until its own time is up."""
    deadline = time.monotonic() + step.get("timeout", 0)
    while True:
        result = await _call(_command(step), thread_id=thread_id)
        message = result.removeprefix("Error: ")
        if step["action"] != "wait_for" and result.startswith("Error:") and not _came_first(message):
            # agent-browser's own words can quote the page, so a fixed sentence stands in for them.
            raise BrowserOwnerError(f"Error: {COMMAND_FAILED}" if message.startswith(_NATIVE) else result)
        if (step["action"] != "wait_for" or "selector" not in step or message.startswith(_GUARD_REFUSALS) or
                not (result.startswith("Error:") or result.startswith(browser_cli.WAIT_TIMED_OUT)) or
                time.monotonic() >= deadline):
            break
        await asyncio.sleep(_RETRY_PAUSE_S)
    # A note may follow the sentence. Another step's answer can start with the page's own title.
    if step["action"] == "wait_for" and result.startswith(browser_cli.WAIT_TIMED_OUT):
        return "Error: wait timed out"
    return result


def _came_first(message: str) -> bool:
    """Whether an error is known to come before the step's command acts: a guard's refusal, or a target that can't be used.

    Any other one may follow the action: a client that gave up, a lost connection, an answer that was withheld.
    """
    answer = message.removeprefix(f"{_NATIVE}: ")
    return (message.startswith(_GUARD_REFUSALS) or answer.startswith(_NO_TARGET) or
            answer.startswith("Element '") and "' is covered by <" in answer)


def _named(sequence: list[dict[str, Any]], done: list[str]) -> dict[str, str]:
    """The step to go on from, or nothing when every step ran."""
    return {"step": sequence[len(done)]["id"], "says": sequence[len(done)]["says"]} if len(done) < len(sequence) else {}


def _command(step: dict[str, Any]) -> list[str]:
    action = step["action"]
    if action == "goto":
        return ["reload"] if step.get("reload") else ["open", step["url"]]
    if action == "click":
        return ["click", step["selector"]]
    if action == "type":
        return ["fill", step["selector"], step["value"]]
    return ["wait", str(step["ms"])] if "ms" in step else ["wait", step["selector"]]


def _guard_result(identifier: str, says: str, message: str) -> str:
    """A step the page guard stopped, resumed at ``start_at``: done only when it was handed to the person."""
    if message.startswith(_HANDED_OVER):
        return _result(ok=False, step=identifier, says=says, message=message, start_at=identifier)
    return _stopped(step=identifier, says=says, message=message, start_at=identifier)


async def _saw(thread_id: str, expected: str, domains: set[str]) -> tuple[dict[str, str], bool, str | None]:
    title = await _call(["get", "title"], thread_id=thread_id)
    message = title.removeprefix("Error: ") if title.startswith("Error:") else ""
    if message.startswith(_GUARD_REFUSALS):
        return {"title": "", "url_path": "", "missing": expected}, False, message
    try:
        url, allowed = await _run_owned_checked(
            ["get", "url"], thread_id=thread_id,
            trusted_check=lambda text: _allowed(browser_cli.rendered_field(text, "url") or "", domains),
        )
    except BrowserOwnerError as exc:
        if exc.text.removeprefix("Error: ").startswith(_GUARD_REFUSALS):
            return {"title": "", "url_path": "", "missing": expected}, False, exc.text.removeprefix("Error: ")
        raise
    message = url.removeprefix("Error: ") if url.startswith("Error:") else ""
    if message.startswith(_GUARD_REFUSALS):
        return {"title": "", "url_path": "", "missing": expected}, False, message
    safe_title = browser_cli.rendered_field(title, "title") or ""
    safe_url = browser_cli.rendered_field(url, "url") or ""
    try:
        path = urlparse(safe_url).path
    except ValueError:
        path = ""
    return {"title": safe_title, "url_path": path, "missing": expected}, allowed, None


async def _miss(thread_id: str, identifier: str, says: str, expected: str, domains: set[str]) -> str:
    saw, _allowed_site, refusal = await _saw(thread_id, expected, domains)
    if refusal:
        return _guard_result(identifier, says, refusal)
    return _stopped(step=identifier, says=says, saw=saw)
