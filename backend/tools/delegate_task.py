"""delegate_task: create a hidden worker, send it the task, and hand it a plan task.

Model resolution and the caller's context come from ``tools.delegation``,
looked up through the module so one patch point serves every tool.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING, Any

from core.thread_identity import thread_agent_identity
from infra.db_async import run_in_db
from infra.fresh_threads import create_visible_fresh_thread
from infra.send_service import send_thread_input
from infra.send_types import InboxQueuedInput
from infra.tool_result_errors import ToolResultText
from llm.delegation_model import dispatch_scope, eligible_delegation_model
from subagents.cc_invocation import CONFINEMENT_NONE, CONFINEMENT_UNTRUSTED, CONFINEMENTS
from tools import delegation
from tools.base import Tool
from tools.delegation_effort import EFFORT_FIELD, admit_effort, parse_effort
from tools.handed_task import VERSION_FIELD, version_refusal, with_task_line

if TYPE_CHECKING:
    from subagents.cc_spawn import RuleStart

logger = logging.getLogger(__name__)

#: Shown only to a caller that is itself a delegated worker (decision 6c8347eb).
#: Guidance, never a refusal: any depth of delegation stays allowed.
WORKER_NOTE = (
    "You are a delegated worker yourself, so the brief you were given is still"
    " yours. Verify this worker's result when it returns and do the rest"
    " yourself; hand off only a separable part, never the whole brief."
)


class DelegateTaskTool(Tool):
    """Create a hidden delegated child, send it the initial task, and hand it a plan task."""

    @property
    def name(self) -> str:
        return "delegate_task"

    @property
    def description(self) -> str:
        return (
            "Delegate a self-contained task to a hidden child thread using the "
            "required explicit model. This is the atomic create-child-and-send-first-"
            "message workflow; use the smaller delegate_* tools when you need "
            "separate steps. The worker takes over your current plan task unless "
            "plan_node_id names another task or 'none'; the result's plan_task says "
            "which. Confinement 'untrusted' is for a worker that must read content from a source "
            "neither you nor the person controls, which could carry injected instructions, "
            "whatever the job (for example, an outside contributor's code or mail from an "
            "unknown sender); it limits the worker to file reads in read_paths. "
            "The result is its final message."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return delegation._tool_schema(
            {
                "task": {"type": "string", "description": "Task for the child thread"},
                "title": {
                    "type": ["string", "null"],
                    "description": "Optional child title",
                },
                "model": {
                    "type": "string",
                    "pattern": r"\S",
                    "description": (
                        "Required explicit model id; there is no system default. "
                        "claude-code/* uses Claude Code; other ids use delegated "
                        "thread send."
                    ),
                },
                "account_id": {"type": ["string", "null"], "description": "Optional permitted vendor account; separate from the exact model."},
                "provider": {
                    "type": ["string", "null"],
                    "description": "Optional provider prefix for shorthand model names.",
                },
                "plan_node_id": {
                    "type": ["string", "null"],
                    "description": (
                        "Plan task the worker takes over; it leaves your slot and "
                        "its result returns through it. Default: your current task. "
                        "'none' keeps your task and returns the result as a chat message."
                    ),
                },
                "version": VERSION_FIELD,
                "confinement": {
                    "type": ["string", "null"], "enum": [*CONFINEMENTS, None],
                    "description": (
                        "Default 'none': usual tools. 'untrusted': file reads in "
                        "read_paths only, for content from a source neither you nor the person controls "
                        "that could carry injected instructions; any model."
                    ),
                },
                "effort": EFFORT_FIELD,
                "read_paths": {
                    "type": ["array", "null"], "items": {"type": "string"},
                    "description": (
                        "With confinement 'untrusted': the directories the worker may "
                        "read. Each must be one you can read yourself."
                    ),
                },
            },
            ["task", "model"],
        )

    async def execute(self, task: str, **kwargs: Any) -> str:
        from plans import public

        context = await delegation.read_context(kwargs)
        if isinstance(context, str):
            return context
        parent_thread_id, parent = context
        if not task.strip():
            return "Error: task is required"
        requested = kwargs.get("plan_node_id")
        try:
            step = await run_in_db(partial(
                public.choose_delegated_step, parent_thread_id, requested,
            ))
        except public.PlanInputError as exc:
            return f"Error: invalid request, fix and resend - {exc}"
        version = kwargs.get("version")
        refused = await version_refusal(step, version)
        if refused is not None:
            return refused
        started = await _spawn(
            parent_thread_id, parent, with_task_line(task.strip(), step, parent_thread_id), kwargs,
        )
        if isinstance(started, str):
            return started
        started["plan_task"] = await _hand_over(
            step, started["thread_id"], parent, requested, version=version,
        )
        # A persistent agent may carry a spawner and is not a worker; a row
        # missing a column answers None, so a running worker keeps its receipt.
        if thread_agent_identity(parent)[1]:
            started["worker_note"] = WORKER_NOTE
        return delegation._json(started)


async def _spawn(
    parent_thread_id: str, parent: dict[str, Any], task: str, kwargs: dict[str, Any],
    *, rule_start: RuleStart | None = None,
) -> dict[str, Any] | str:
    """Start the worker; its receipt, or an error string with nothing started.

    ``rule_start`` is a rule-started worker's (R23), never a caller's: it records the
    worker before its first turn.
    """
    from infra.delegation import DelegationModelRequired, require_explicit_thread_model

    try:
        requested_model = require_explicit_thread_model(delegation._requested_model_id(
            kwargs.get("model"), kwargs.get("provider")
        ))
    except DelegationModelRequired as e:
        return f"Error: {e}"
    confined = _confinement_args(kwargs)
    if isinstance(confined, str):
        return confined
    confinement, read_paths = confined
    scope = dispatch_scope(kwargs, parent.get("project_id"), started_by=(parent_thread_id,))
    # A rule-started worker's level was checked with its workflow's settings.
    effort, effort_error = (kwargs.get("effort"), None) if rule_start is not None else parse_effort(kwargs)
    if effort_error:
        return effort_error
    receipt: dict[str, str] = {}
    if effort is None or rule_start is not None:
        own = rule_start is not None and requested_model == parent.get("model")  # its chat's, not a choice
        model, refusal = await run_in_db(partial(eligible_delegation_model, requested_model, own=own, **scope))
        refusal = refusal and f"Error: {refusal}"
    else:
        model, receipt, refusal = await admit_effort(requested_model, effort, scope)
    if refusal:
        return refusal
    try:
        requested_is_cc = await run_in_db(delegation._is_cc_model, model)
    except Exception as exc:
        return f"Error: requested model could not be resolved: {exc}"
    if not requested_is_cc and delegation._is_delisted(model):
        return f"Error: requested model {model} is retired or unavailable."
    if requested_is_cc:
        started = await _spawn_claude_code_child(
            parent_thread_id=parent_thread_id,
            task=task,
            title=kwargs.get("title"),
            model_id=model, account_id=kwargs.get("account_id"),
            confinement=confinement, read_paths=read_paths, rule_start=rule_start,
            effort=effort, max_turns=kwargs.get("max_turns"),
        )
        return {**started, **receipt} if isinstance(started, dict) else started
    if confinement == CONFINEMENT_UNTRUSTED and rule_start is None:
        from llm.resolution import resolve_execution_target
        from subagents.cc_confinement import ConfinementRefused
        from subagents.codex_confinement import verify_version

        target = await run_in_db(resolve_execution_target, model)
        if target.harness == "codex":
            try:
                await verify_version()
            except ConfinementRefused as exc:
                return f"Error: {exc}"
    # Eligibility above is the sole catalog gate for all delegation paths.
    started = await _spawn_native_child(parent_thread_id, parent, task, kwargs, model,
                                        confinement, read_paths, rule_start, effort)
    return {**started, **receipt} if isinstance(started, dict) else started


async def _spawn_native_child(
    parent_thread_id: str, parent: dict[str, Any], task: str, kwargs: dict[str, Any],
    model: str, confinement: str, read_paths: list[str], rule_start: RuleStart | None,
    effort: str | None = None,
) -> dict[str, Any] | str:
    """Start a native or local worker (``untrusted`` confined to its read paths when asked)."""
    confined_dirs = await _native_read_dirs(parent_thread_id, confinement, read_paths)
    if isinstance(confined_dirs, str):
        return confined_dirs
    child_title = kwargs.get("title") or task[:60] or "Subagent"
    try:
        thread_row = await create_visible_fresh_thread(
            confined_read_dirs=confined_dirs,
            user_id=parent["user_id"] or "",
            profile=parent.get("profile") or "personal",
            title=child_title,
            model=model,
            project_id=parent.get("project_id"),
            spawned_by=parent_thread_id,
            thread_kind="subagent",
            emit_spawn_chip=True,
            account_id=kwargs.get("account_id"), actor_thread_id=parent_thread_id,
            reasoning_effort=effort,
        )
        if rule_start is not None:
            await rule_start(thread_row["id"])
        result = await send_thread_input(
            thread_row["id"],
            thread_row,
            task,
            user={"id": parent["user_id"] or ""},
            metadata={
                "sender_kind": "agent",
                "from_thread": parent_thread_id,
                "from_title": parent.get("title") or "",
            },
            native_mode="delegation",
            reasoning_effort=effort,
        )
    except Exception as e:
        return f"Error delegating task: {e}"
    if isinstance(result, InboxQueuedInput):
        return delegation._queued_result(thread_row["id"], result)
    return {
        "ok": True,
        "thread_id": thread_row["id"],
        "model": model,
        "driver": result.driver,
        "duplicate": result.duplicate,
    }


async def _native_read_dirs(
    parent_thread_id: str, confinement: str, read_paths: list[str],
) -> tuple[str, ...] | str:
    """A confined worker's read dirs, checked as the parent's own reads.

    ``()`` when unconfined; every harness preserves the stored read boundary.
    """
    from infra.fresh_threads import resolve_spawn_working_dir

    if confinement == CONFINEMENT_NONE:
        return ()
    working_dir, _project = await run_in_db(resolve_spawn_working_dir, parent_thread_id)
    return await _readable_dirs(parent_thread_id, read_paths, working_dir)


async def _readable_dirs(
    parent_thread_id: str, read_paths: list[str], working_dir: str,
) -> tuple[str, ...] | str:
    """``read_paths`` checked as the parent's reads from ``working_dir``, or the refusal."""
    from subagents.cc_confinement import ConfinementRefused, require_readable_dirs

    try:
        return await asyncio.to_thread(require_readable_dirs, read_paths, working_dir, thread_id=parent_thread_id)
    except ConfinementRefused as e:
        return f"Error: {e}"


def _confinement_args(kwargs: dict[str, Any]) -> tuple[str, list[str]] | str:
    """The requested confinement and read paths, or an error string."""
    confinement = kwargs.get("confinement") or CONFINEMENT_NONE
    read_paths = list(kwargs.get("read_paths") or [])
    if confinement not in CONFINEMENTS:
        return f"Error: confinement must be one of {', '.join(CONFINEMENTS)}."
    if (confinement == CONFINEMENT_UNTRUSTED) != bool(read_paths):
        return (
            "Error: confinement 'untrusted' needs read_paths, the directories the "
            "worker may read, and read_paths needs confinement 'untrusted'."
        )
    return confinement, read_paths


async def _hand_over(
    step, child_thread_id: str, parent: dict[str, Any], requested, *, via: str = "delegate_task",
    version: str | None = None,
) -> dict:
    """Attach the worker to its task and say what happened.

    The worker already has its message, so no failure here may lose the
    receipt: any error becomes a ``plan_task`` note naming the worker to attach
    by hand. ``delegate_send`` reuses this for a worker it hands a named task.
    """
    from plans import public

    said = partial(
        public.delegated_plan_task, step, requested=requested,
        child_thread_id=child_thread_id,
    )
    if step is None:
        return said()
    try:
        deferred = await run_in_db(partial(
            public.hand_over_delegated_step, step, child_thread_id, parent, via=via, version=version,
        ))
    except Exception as exc:
        if not isinstance(exc, (public.PlanError, PermissionError)):
            logger.exception("%s hand-over to %s failed", via, child_thread_id)
        return said(error=str(exc) or type(exc).__name__)
    try:
        public.deliver_deferred(deferred)
        await public.drive_deferred(deferred)
    except Exception:
        logger.exception("%s hand-over wake for %s failed", via, child_thread_id)
    return said()


def _cc_start_inputs(
    parent_thread_id: str, model_id: str,
) -> tuple[str, Any, str, str | None] | str:
    """A Claude Code start's binary, target, working folder and project id, or the refusal.

    The start's database reads, as one job for the DB pool.
    """
    from connections.models import get_connection
    from infra.fresh_threads import resolve_spawn_working_dir

    conn = get_connection("claude-code")
    if not conn:
        return "Error: Claude Code connection is not configured."
    binary = (conn.get("config") or {}).get("binary", "claude")
    try:
        target = delegation._resolve_cc_target(model_id)
    except Exception as exc:
        return f"Error: Claude Code delegation blocked: {exc}"
    if not target.available:
        return (
            "Error: Claude Code delegation blocked: "
            f"{target.catalog_id} is unavailable ({target.availability_reason})"
        )
    working_dir, project_id = resolve_spawn_working_dir(parent_thread_id)
    return binary, target, working_dir, project_id


async def _spawn_claude_code_child(
    *,
    parent_thread_id: str,
    task: str,
    title: str | None,
    model_id: str,
    account_id: str | None = None,
    confinement: str = CONFINEMENT_NONE,
    read_paths: list[str] | None = None,
    rule_start: RuleStart | None = None,
    effort: str | None = None,
    max_turns: int | None = None,
) -> dict[str, Any] | str:
    """Spawn a Claude Code child."""
    from subagents import cc_runtime
    from subagents.cc_runtime_helpers import CCWorkingDirMissing

    inputs = await run_in_db(_cc_start_inputs, parent_thread_id, model_id)
    if isinstance(inputs, str):
        return inputs
    binary, target, working_dir, project_id = inputs
    read_dirs: tuple[str, ...] | str = ()
    if confinement != CONFINEMENT_NONE:
        read_dirs = await _readable_dirs(parent_thread_id, read_paths or [], working_dir)
        if isinstance(read_dirs, str):
            return read_dirs
    try:
        child_id = await cc_runtime.spawn(
            parent_thread_id,
            task,
            binary=binary,
            target=target,
            working_dir=working_dir,
            title=title,
            project_id=project_id, account_id=account_id,
            confinement=confinement, read_dirs=read_dirs, rule_start=rule_start,
            effort=effort, max_turns=max_turns,
        )
    except CCWorkingDirMissing as e:
        return ToolResultText(f"Cannot delegate to Claude Code: {e}", failed=True)
    except Exception as e:
        return f"Error delegating to Claude Code: {e}"
    return {"ok": True, "thread_id": child_id, "model": target.catalog_id}
