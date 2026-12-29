"""browser_run_steps says when a run stopped short, whatever its first word.

Its results are JSON, so the prefix rule read every stop as done (corsia#4149): an
error, a step it couldn't finish (``step``, ``says``, ``saw``), a sign-in page the agent
can fill with a saved login and a step the person declined now report failed themselves.
A run that finished, and a step handed to the person to complete and resume at
``start_at``, still read done.
"""

from __future__ import annotations

import json
import logging

import pytest
from loguru import logger

from host_access import browser_agent_verbs, browser_control
from host_access.browser_session_state import nothing_sent
from host_access.browser_sessions import BrowserSessionError
from infra.tool_result_errors import is_error_result, reported_failure
from tests.test_browser_run_steps import SAVED_LOGIN, invoke, mock_call, page_at, tool  # noqa: F401
from tools import browser_run_steps, browser_runtime

_HINT = "Analyze the error above"


def _failed(result: str) -> None:
    assert reported_failure(result) is True
    assert is_error_result(result)


def _done(result: str) -> None:
    assert reported_failure(result) is False
    assert not is_error_result(result)


async def _run(tool, monkeypatch, responses, **kwargs) -> str:  # noqa: F811
    async def fake_run(args, **_run_kwargs):
        return responses.pop(0)

    mock_call(monkeypatch, fake_run)
    return await tool.execute("google-setup/console-project", _thread_id="thread", **kwargs)


@pytest.mark.asyncio
async def test_a_finished_run_is_done(tool, monkeypatch):  # noqa: F811
    mock_call(monkeypatch, page_at("https://console.cloud.google.com/one", []))
    result = await tool.execute("google-setup/console-project", _thread_id="thread")
    assert json.loads(result)["ok"] is True
    _done(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [browser_control.PERSON_STEP, SAVED_LOGIN])
async def test_a_finished_run_that_ends_on_a_guarded_page_is_done(tool, monkeypatch, message):  # noqa: F811
    result = await _run(tool, monkeypatch, ["ok", f"Error: {message}"], start_at="project-ready")
    assert json.loads(result) == {"ok": True, "steps": ["project-ready"], "message": message}
    _done(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("responses, start_at", [
    ([f"Error: {browser_control.PASSWORD_PAGE} Post nothing in chat."], "project-page"),
    ([f"Error: {browser_control.PERSON_STEP}"], "project-page"),
    (["ok", f"Error: {browser_control.PASSWORD_PAGE}"], "project-name"),
])
async def test_a_step_handed_to_the_person_is_done(tool, monkeypatch, responses, start_at):  # noqa: F811
    result = await _run(tool, monkeypatch, responses)
    assert json.loads(result)["start_at"] == start_at
    _done(result)


@pytest.mark.asyncio
async def test_a_raised_person_step_is_done(tool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def run_browser(*_args, **_kwargs):
        raise BrowserSessionError(browser_control.PASSWORD_PAGE)

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = await tool.execute("google-setup/console-project", _thread_id="thread")
    assert json.loads(result)["start_at"] == "project-page"
    _done(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("responses, start_at", [
    ([f"Error: {SAVED_LOGIN}"], "project-page"),  # the step itself met the page
    (["ok", f"Error: {SAVED_LOGIN}"], "project-name"),  # the step ran, then the page asked for a password
    ([browser_agent_verbs.NOT_FOUND, f"Error: {SAVED_LOGIN}"], "project-page"),  # met while reading what a failed step left
])
async def test_a_sign_in_page_the_agent_can_fill_is_failed(tool, monkeypatch, responses, start_at):  # noqa: F811
    # No task opens for the person: the agent has to fill the saved login and call again.
    result = json.loads(text := await _run(tool, monkeypatch, responses))
    assert (result["ok"], result["message"], result["start_at"]) == (False, SAVED_LOGIN, start_at)
    _failed(text)


@pytest.mark.asyncio
async def test_a_raised_saved_login_refusal_is_failed(tool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def run_browser(*_args, **_kwargs):
        raise BrowserSessionError(SAVED_LOGIN)

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = await tool.execute("google-setup/console-project", _thread_id="thread")
    assert json.loads(result)["message"] == SAVED_LOGIN
    _failed(result)


@pytest.mark.asyncio
async def test_a_sign_in_page_with_no_task_for_the_person_is_failed(tool, monkeypatch):  # noqa: F811
    # This message also sends the person to the browser, but nobody has a task, so it is no pause.
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def run_browser(*_args, **_kwargs):
        with nothing_sent():  # the guard raises it before the command
            raise BrowserSessionError(browser_control.PASSWORD_PAGE_UNRECORDED)

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = await tool.execute("google-setup/console-project", _thread_id="thread")
    assert json.loads(result) == {"ok": False, "error": browser_control.PASSWORD_PAGE_UNRECORDED, "steps": [],
                                  "step": "project-page", "says": "Open Google Cloud's project page."}
    _failed(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [
    [f"Error: {browser_control.PERSON_STEP_DECLINED}"],
    ["ok", "Console", f"Error: {browser_control.PERSON_STEP_DECLINED}"],
    [f"Error: {browser_control.PASSWORD_DECLINED}"],
])
async def test_a_step_the_person_declined_is_failed(tool, monkeypatch, responses):  # noqa: F811
    result = await _run(tool, monkeypatch, responses)
    assert json.loads(result)["message"].startswith(("The person declined",))
    _failed(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("responses, keys", [
    # the step itself failed
    ([browser_agent_verbs.NOT_FOUND, "Console", "https://console.cloud.google.com/projectcreate"], {"ok", "step", "says", "saw"}),
    # it ran, then the page was off the allowed site
    (["ok", "Elsewhere", "https://evil.example.test/path"], {"ok", "steps", "step", "says", "saw"}),
])
async def test_a_step_it_could_not_finish_is_failed(tool, monkeypatch, responses, keys):  # noqa: F811
    result = await _run(tool, monkeypatch, responses)
    assert set(json.loads(result)) == keys
    _failed(result)


@pytest.mark.asyncio
async def test_an_off_site_page_before_a_click_is_failed(tool, monkeypatch):  # noqa: F811
    mock_call(monkeypatch, page_at("https://evil.example.test/login", []))
    result = await tool.execute("google-setup/console-client", start_at="client-name", _thread_id="thread")
    assert json.loads(result)["step"] == "client-name"
    _failed(result)


@pytest.mark.asyncio
async def test_errors_are_failed(tool, monkeypatch):  # noqa: F811
    unknown = await tool.execute("nope/none", _thread_id="thread")
    assert json.loads(unknown) == {"ok": False, "error": "unknown steps file"}
    _failed(unknown)
    bad_start = await tool.execute("google-setup/console-project", start_at="nowhere", _thread_id="thread")
    assert json.loads(bad_start) == {"ok": False, "error": "start_at must name a step"}
    _failed(bad_start)
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def closed(*_args, **_kwargs):
        raise BrowserSessionError("the browser is no longer open")

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", closed)
    owner = await tool.execute("google-setup/console-project", _thread_id="thread")
    assert json.loads(owner) == {"ok": False, "error": "the browser is no longer open", "steps": [], "step": "project-page",
                                 "says": "Open Google Cloud's project page.", "may_have_run": True}
    _failed(owner)


def _registry(tool, monkeypatch):  # noqa: F811
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(tool)

    async def _context(self):
        return {"id": "thread", "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    monkeypatch.setattr(browser_run_steps, "_execution_context", lambda _kwargs: ("thread", None))
    return registry


@pytest.mark.asyncio
async def test_a_saved_login_stop_is_copied_to_no_log_or_product_event(tool, monkeypatch, caplog):  # noqa: F811
    from tools import dispatch_ownership

    site, username = "https://accounts.saved-site.test", "saved-login-user"
    message = browser_control.PASSWORD_SAVED_LOGIN.format(site=site, username=username)
    responses, events, lines = [f"Error: {message}"], [], []

    async def fake_run(_args, **_kwargs):
        return responses.pop(0)

    mock_call(monkeypatch, fake_run)
    monkeypatch.setattr("infra.product_events.emit_product_event", lambda *args, **kwargs: events.append((args, kwargs)))
    monkeypatch.setattr("plans.public.settle_tool_dispatch", lambda *_args: True)
    caplog.set_level(logging.DEBUG)
    sink = logger.add(lambda line: lines.append(str(line)), level="DEBUG")
    try:
        result = await _registry(tool, monkeypatch).execute("browser_run_steps", {"steps": "google-setup/console-project"})
        await dispatch_ownership.settle_completed_call("browser_run_steps", "thread", "dispatch", result, None)
    finally:
        logger.remove(sink)
    assert json.loads(result)["message"] == message
    _failed(result)
    assert [args for args, _kwargs in events] == [("plan_dispatch", "unrecorded"), ("plan_dispatch", "settled")]
    copied = "\n".join([caplog.text, *lines, repr(events)])
    assert "accounts.saved-site.test" not in copied
    assert username not in copied


@pytest.mark.asyncio
async def test_through_the_registry_a_stop_has_no_generic_hint(tool, monkeypatch):  # noqa: F811
    registry = _registry(tool, monkeypatch)
    stopped = await registry.execute("browser_run_steps", {"steps": "nope/none"})
    _failed(stopped)
    assert _HINT not in stopped
    assert json.loads(stopped) == {"ok": False, "error": "unknown steps file"}
