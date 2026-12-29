"""Agent model-selection control using the canonical FIFO switch owner."""
from __future__ import annotations

from functools import partial
from typing import Any

from infra.db_async import run_in_db
from infra.tool_result_errors import ToolResultText
from tools.base import Tool


async def _eligible(model: str, thread_id: str | None, account_id: str | None) -> tuple[str | None, str | None]:
    """The model the switch uses, or the refusal the set-model route gives for the same ask.

    A target the caller can't reach has no chat to read a hold from: the model's own answer comes
    first there, then "Thread not found".
    """
    from infra.local_only import LocalityRefused
    from llm import delegation_model
    from tools import delegation

    if thread_id is None:
        return await run_in_db(partial(delegation.eligible_delegation_model, model, account_id=account_id))
    try:
        return await run_in_db(partial(
            delegation_model.eligible_switch_model, model, thread_id=thread_id, account_id=account_id))
    except LocalityRefused as exc:
        return None, str(exc)


class DelegateSetModelTool(Tool):
    """Switch a delegated thread's selected model."""

    @property
    def name(self) -> str:
        return "delegate_set_model"

    @property
    def description(self) -> str:
        return (
            "Change a running thread's model or harness in place, for any reason "
            "(upgrade a struggling worker, route around an outage, cut cost); the thread "
            "keeps its history, so prefer this to replacing it. It does not send a turn. "
            "A history too large for the target is carried over by a checkpoint on the "
            "current model; set checkpoint_model=target to use the target model instead."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        from tools.delegation import _tool_schema

        return _tool_schema({
            "thread_id": {"type": "string", "description": "Target thread id"},
            "model": {"type": "string", "description": "Explicit dispatchable target model"},
            "account_id": {"type": ["string", "null"], "description": "Optional permitted vendor account. An idle thread moves to it; a thread with a running turn is refused."},
            "reason": {"type": ["string", "null"], "description": "Audit reason"},
            "checkpoint_model": {
                "type": ["string", "null"], "enum": ["target", None],
                "description": "Optional explicit target-model checkpoint override; omit to use the current model",
            },
        }, ["thread_id", "model"])

    async def execute(self, thread_id: str, model: str, reason: str | None = None, **kwargs: Any) -> str:
        from infra.local_only import LocalityRefused
        from tools import delegation
        from infra.thread_confinement import Reader
        from thread.model import switch_model
        from thread.model_state import ModelSwitchConflict, ModelSwitchPreparationError
        from thread.model_switch_reply import switch_reply

        context = await delegation.read_context(kwargs)
        if isinstance(context, str):
            return context
        from_thread_id, current = context
        new_model = model.strip()
        if not new_model:
            return "Error: model is required; there is no silent default."
        exists = await run_in_db(delegation._delegation_target_exists, thread_id, current["user_id"])
        selected, refusal = await _eligible(new_model, thread_id if exists else None, kwargs.get("account_id"))
        if refusal or selected is None:
            return f"Error: {refusal or f'model {new_model!r} cannot be selected.'}"
        new_model = selected
        checkpoint_override = kwargs.get("checkpoint_model")
        if checkpoint_override is not None and checkpoint_override != "target":
            return "Error: checkpoint_model may be omitted (current) or set to target."
        switch_reason = (reason or "").strip() or "delegation-tool"
        if not exists:
            return f"Error: Thread not found: {thread_id}"
        try:
            result = await switch_model(
                thread_id, new_model, user_id=current["user_id"], actor_kind="agent",
                actor_id=from_thread_id, reason=switch_reason, checkpoint_override=checkpoint_override,
                **({"account_id": kwargs["account_id"]} if kwargs.get("account_id") is not None else {}),
            )
        except ModelSwitchConflict as exc:
            return f"Error: model switch conflict: {exc}"
        except (LocalityRefused, ModelSwitchPreparationError) as exc:
            return f"Error: model switch rejected: {exc}"
        reply = await switch_reply(thread_id, new_model, checkpoint_override, result, Reader.from_tool(kwargs))
        account_id = kwargs.get("account_id")
        if account_id is not None:
            # The reply names the account the caller chose; ``changed`` alone only says whether the model moved.
            reply["account_id"] = account_id
        text = delegation._json(reply)
        return ToolResultText(text, failed=True) if reply.get("status") == "failed" else text
