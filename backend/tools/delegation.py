"""Delegation-native tools for creating, sending to, and repairing threads."""

from __future__ import annotations

import json
from typing import Any, Callable

from infra.db_async import run_in_db, run_read
from infra.delegation_status import model_switch_status, read_delegate_status, refused_status_text
from infra.fresh_threads import create_visible_fresh_thread
from infra.queries import get_thread_for_user
from infra.send_service import SendRejected, send_thread_input
from infra.send_types import InboxQueuedInput
from infra.thread_input_types import held_admission_line
from llm.delegation_model import dispatch_scope, eligible_delegation_model
from tools.base import Tool
from tools.delegation_effort import EFFORT_FIELD, admit_effort, create_thread_effort
from tools.delegation_completion import completion_refusal as _completion_refusal, resolve_child_turn_for_parent


def _clean(value: Any) -> str | None:
    text = (value or "").strip() if isinstance(value, str) else ""
    return text or None


def _requested_model_id(model: Any, provider: Any = None) -> str | None:
    """Normalize model/provider input into the picker model id."""
    model_id = _clean(model)
    provider_id = _clean(provider)
    if not model_id:
        return None
    if provider_id and "/" not in model_id and "@" not in model_id:
        return f"{provider_id}/{model_id}"
    return model_id


class _NotClaudeCodeModel(ValueError):
    """A resolved catalog target belongs to another execution harness."""


def _is_cc_model(model_id: str | None) -> bool:
    if not model_id:
        return False
    try:
        _resolve_cc_target(model_id)
    except _NotClaudeCodeModel:
        return False
    return True


def _resolve_cc_target(model_id: str):
    from llm.resolution import (
        ModelUnavailableError,
        resolve_execution_target,
        resolve_harness_selector,
    )

    try:
        target = resolve_execution_target(model_id)
    except ModelUnavailableError as exc:
        if not model_id.startswith("claude-code/"):
            raise _NotClaudeCodeModel(
                f"{model_id!r} is not a Claude Code model"
            ) from exc
        target = resolve_harness_selector("claude-code", model_id)
    if target.harness != "claude-code":
        raise _NotClaudeCodeModel(f"{model_id!r} is not a Claude Code model")
    return target


def _is_delisted(model_id: str | None) -> bool:
    from infra.delegation import is_delisted_model

    return is_delisted_model(model_id)


def _current_thread_context(thread_id: str) -> dict[str, Any] | None:
    """Return current thread facts used as the delegation actor."""
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute(
            "SELECT id, user_id, profile, project_id, title, agent_enabled, agent_status, "
            "lifecycle_state, archived_reason, spawned_by, local_only FROM threads WHERE id = ?",
            (thread_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        db.close()


def _require_context(kwargs: dict[str, Any]) -> tuple[str, dict[str, Any]] | str:
    thread_id = kwargs.get("_thread_id")
    if not thread_id:
        return "Error: delegation tools must be called from within a conversation."
    ctx = _current_thread_context(thread_id)
    if not ctx:
        return f"Error: current conversation '{thread_id}' was not found."
    return thread_id, ctx


async def read_context(
    kwargs: dict[str, Any], resolve: Callable[[dict[str, Any]], Any] | None = None,
) -> tuple[str, dict[str, Any]] | str:
    """``_require_context``'s answer, read off the event loop so a slow read delays only this call.

    ``resolve`` is the caller's own name for that lookup, when it has one.
    """
    return await run_read(resolve or _require_context, kwargs)


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True)


def _queued_result(thread_id: str, result: InboxQueuedInput) -> dict:
    """Render one durable message-FIFO receipt and any admission hold."""
    receipt = result.receipt
    payload = {
        "ok": True,
        "status": "queued",
        "queue_kind": "messages",
        "thread_id": thread_id,
        "duplicate": result.duplicate,
        "queued": {
            "message_id": receipt.message_id,
            "queue_order": receipt.input_order,
            "created_at": receipt.created_at,
            "delivery_revision": receipt.delivery_revision,
        },
    }
    if result.held_line is not None:
        payload["held"] = result.held_line
    return payload


def _tool_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required or [],
    }


# Keep the established private name at this module's call sites.
_resolve_child_turn_for_parent = resolve_child_turn_for_parent



async def _send_explicit_completion(
    child_thread_id: str, parent_thread_id: str, child_turn_id: str | None, content: str,
) -> str:
    """Check and admit an explicit completion."""
    refusal = await _completion_refusal(child_thread_id, child_turn_id)
    if refusal:
        return refusal
    return await _admit_completion(child_thread_id, parent_thread_id, child_turn_id, content)


async def _admit_completion(
    child_thread_id: str, parent_thread_id: str, child_turn_id: str | None, content: str,
) -> str:
    """Admit one completion message; that message is the idempotency record."""
    from infra.database import get_db

    def _parent() -> dict | None:
        db = get_db()
        try:
            row = db.execute(
                "SELECT * FROM threads WHERE id=?",
                (parent_thread_id,),
            ).fetchone()
            return None if row is None else dict(row)
        finally:
            db.close()

    parent = await run_in_db(_parent)
    if parent is None:
        return "Error: registered parent thread no longer exists"
    metadata = {
        "sender_kind": "agent",
        "from_thread": child_thread_id,
        "completion": True,
        "child_turn_id": child_turn_id,
        "terminal_status": "completed",
    }
    try:
        result = await send_thread_input(
            parent_thread_id,
            parent,
            content,
            user={"id": str(parent.get("user_id") or "")},
            metadata=metadata,
            idempotency_key=f"parent-completion:{child_turn_id}",
            native_mode="delegation",
        )
    except SendRejected as exc:
        return f"Error: {exc.detail}"
    if isinstance(result, InboxQueuedInput):
        queued = _queued_result(parent_thread_id, result)
        return _json(queued | {"completion": "accepted"})
    return _json({
        "ok": True, "thread_id": parent_thread_id,
        "completion": "accepted", "duplicate": False,
    })


class DelegateCreateThreadTool(Tool):
    """Create a delegated CORSIA thread."""

    @property
    def name(self) -> str:
        return "delegate_create_thread"

    @property
    def description(self) -> str:
        return (
            "Create a CORSIA thread for delegated work. Use thread_kind=chat for "
            "a visible thread the user may enter; use thread_kind=subagent for a "
            "hidden child of the current thread."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return _tool_schema(
            {
                "title": {"type": "string", "description": "Thread title"},
                "project_id": {
                    "type": ["string", "null"], "description": "Project scope. Defaults to the current thread's project.",
                },
                "model": {
                    "type": "string", "pattern": r"\S",
                    "description": "Required explicit dispatchable model id; there is no system default.",
                },
                "account_id": {"type": ["string", "null"], "description": "Optional permitted vendor account; separate from the exact model."},
                "provider": {
                    "type": ["string", "null"],
                    "description": "Optional provider prefix for shorthand model names.",
                },
                "thread_kind": {
                    "type": "string",
                    "enum": ["chat", "subagent"],
                    "description": "chat is visible; subagent is hidden and parented.",
                },
                "parent_thread_id": {
                    "type": ["string", "null"],
                    "description": "For thread_kind=chat: the thread this chat came from. Leave it out for a subagent; its parent is always the current thread.",
                },
                "effort": EFFORT_FIELD,
            },
            ["model"],
        )

    async def execute(self, **kwargs: Any) -> str:
        context = await read_context(kwargs)
        if isinstance(context, str):
            return context
        current_id, current = context
        thread_kind = kwargs.get("thread_kind") or "chat"
        if thread_kind not in {"chat", "subagent"}:
            return "Error: thread_kind must be chat or subagent"
        effort, effort_error = create_thread_effort(kwargs, thread_kind)
        if effort_error:
            return effort_error
        from infra.delegation import DelegationModelRequired, require_explicit_thread_model

        requested = _requested_model_id(kwargs.get("model"), kwargs.get("provider"))
        try:
            model = require_explicit_thread_model(requested)
        except DelegationModelRequired as e:
            return f"Error: {e}"
        scope = dispatch_scope(kwargs, current.get("project_id"))
        receipt: dict[str, str] = {}
        if effort is None:
            model, refusal = await run_in_db(lambda: eligible_delegation_model(model, **scope))
            refusal = refusal and f"Error: {refusal}"
        else:
            model, receipt, refusal = await admit_effort(model, effort, scope)
        if refusal:
            return refusal
        parent_thread_id = _clean(kwargs.get("parent_thread_id"))
        spawned_by = parent_thread_id or current_id if thread_kind == "subagent" else None
        parent_thread_id = parent_thread_id if thread_kind == "chat" else None
        project_id = kwargs.get("project_id")
        if project_id is None:
            project_id = current.get("project_id")

        try:
            thread_row = await create_visible_fresh_thread(
                user_id=current["user_id"] or "",
                profile=current.get("profile") or "personal",
                title=kwargs.get("title") or "New Chat",
                model=model,
                project_id=project_id,
                spawned_by=spawned_by,
                parent_thread_id=parent_thread_id,
                thread_kind=thread_kind,
                emit_spawn_chip=bool(spawned_by),
                account_id=kwargs.get("account_id"), actor_thread_id=current_id,
                reasoning_effort=effort,
            )
        except Exception as e:
            return f"Error creating delegated thread: {e}"
        return _json({
            "ok": True, "thread_id": thread_row["id"], "model": model,
            "thread_kind": thread_kind, "project_id": project_id,
            "spawned_by": spawned_by, **receipt,
        })


class DelegateStatusTool(Tool):
    """Read runtime truth and recent output for a delegated thread."""

    @property
    def name(self) -> str:
        return "delegate_status"

    @property
    def description(self) -> str:
        return (
            "Read a delegated thread's runtime status, its most recent "
            "checkpoint operation, and recent messages. It reports a held "
            "account-limit admission when a queued prefix cannot start. Pass "
            "checkpoint_id to prove whether that exact operation is still "
            "current."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return _tool_schema(
            {
                "thread_id": {"type": "string", "description": "Thread id"},
                "messages": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 50,
                    "description": "Recent messages to include",
                },
                "checkpoint_id": {
                    "type": ["string", "null"],
                    "description": "Optional exact checkpoint id to match",
                },
                "operation_id": {
                    "type": ["string", "null"],
                    "description": "Optional exact pending model-switch id to match",
                },
            },
            ["thread_id"],
        )

    async def execute(
        self,
        thread_id: str,
        messages: int = 5,
        checkpoint_id: str | None = None,
        operation_id: str | None = None,
        **kwargs: Any,
    ) -> str:
        context = await read_context(kwargs)
        if isinstance(context, str):
            return context
        _current_id, current = context
        from infra.thread_confinement import Reader, read_runtime_for
        reader = Reader.from_tool(kwargs)
        n = max(0, min(int(messages or 0), 50))
        result = await run_in_db(
            read_delegate_status, thread_id, current["user_id"], n, reader
        )
        if result is None:
            return f"Error: Thread not found: {thread_id}"
        if isinstance(result, dict):
            return refused_status_text(result)
        thread_row, active, conductor_scopes, recent, checkpoint = result
        held = thread_row.pop("held_admission")
        model_switch = model_switch_status(thread_row)
        requested_checkpoint_id = _clean(checkpoint_id)
        requested_operation_id = _clean(operation_id)
        truth = await read_runtime_for(
            reader, thread_id, thread_row,
            active_turn=active,
            conductor_scopes=conductor_scopes,
        )
        return _json(
            {
                "thread_id": thread_id,
                "title": thread_row.get("title"),
                **truth,
                "turn_active": active is not None,
                "active_turn": active,
                "model_switch": model_switch,
                "requested_operation_id": requested_operation_id,
                "requested_operation_matches": (
                    None
                    if requested_operation_id is None
                    else model_switch is not None
                    and model_switch["operation_id"] == requested_operation_id
                ),
                "checkpoint": checkpoint,
                "requested_checkpoint_id": requested_checkpoint_id,
                "requested_checkpoint_matches": (
                    None
                    if requested_checkpoint_id is None
                    else checkpoint is not None
                    and checkpoint["id"] == requested_checkpoint_id
                ),
                "recent_messages": recent,
                **({"held": held_admission_line(held)} if held is not None else {}),
            }
        )


def _delegation_target_exists(thread_id: str, user_id: str) -> bool:
    from infra.database import get_db

    db = get_db()
    try:
        return bool(get_thread_for_user(thread_id, user_id, db=db))
    finally:
        db.close()
