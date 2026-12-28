"""What an agent is told about a model switch it asked for: committed, still pending, or failed.

``delegate_set_model`` and the delegation route both answer with this one reply.
"""

from __future__ import annotations

from typing import Any

from infra.model_switch_types import SwitchRequest, SwitchTransition
from infra.thread_confinement import Reader
from thread.model_state import ModelSwitchOutcome

# Said in place of a cause this reader may not see. It says the switch failed and what is still
# possible, so that the withholding isn't read as the reason the switch failed.
WITHHELD_CAUSE = (
    "The switch to this model failed. You can switch the thread to another model. The cause was "
    "recorded, but it can't be shown to you because it may quote messages you can't read."
)


async def switch_reply(
    thread_id: str,
    target_model: str,
    checkpoint_override: str | None,
    result: ModelSwitchOutcome | SwitchRequest | SwitchTransition,
    reader: Reader,
) -> dict[str, Any]:
    """The reply for ``result``. Only a pending one says ``accepted`` and what to call next."""
    if isinstance(result, ModelSwitchOutcome):
        return _committed(thread_id, result)
    if isinstance(result, SwitchRequest):
        return _pending(thread_id, target_model, checkpoint_override, result)
    if not isinstance(result, SwitchTransition):
        raise TypeError(f"not a model switch result: {type(result).__name__}")
    if result.committed:
        return {
            "ok": True,
            "thread_id": thread_id,
            "old_model": result.source_model,
            "new_model": result.destination_model,
            "changed": True,
        }
    from infra.db_async import run_in_db

    return {
        "ok": False,
        "thread_id": thread_id,
        "status": result.status,
        "switched": False,
        "current_model": result.source_model,
        "target_model": result.destination_model,
        "operation_id": result.operation_id,
        "error": await run_in_db(_cause_for, reader, thread_id, result.error),
    }


def _cause_for(reader: Reader, thread_id: str, cause: str | None) -> str | None:
    """The recorded cause, where the threads list would show this reader the same field."""
    if reader.is_person:
        return cause
    from infra.database import get_db
    from infra.project_fence import HistoryFence
    from infra.thread_confinement import may_read_transcript

    db = get_db()
    try:
        row = db.execute(
            "SELECT id, confinement, project_id, local_only_cut_seq FROM threads WHERE id=?", (thread_id,),
        ).fetchone()
        fence = HistoryFence.for_reader(reader, db=db)
        readable = (
            row is not None
            and may_read_transcript(reader, row)
            and not fence.fences_project(row["project_id"])
            and fence.hidden_below(row["local_only_cut_seq"]) is None
        )
        return cause if readable else WITHHELD_CAUSE
    finally:
        db.close()


def _pending(
    thread_id: str, target_model: str, checkpoint_override: str | None, request: SwitchRequest,
) -> dict[str, Any]:
    return {
        "accepted": True,
        "thread_id": thread_id,
        "target_model": target_model,
        "switched": False,
        "checkpoint_model": "target" if checkpoint_override == "target" else "current",
        "operation_id": request.operation_id,
        "status": request.status,
        "pending_model": request.destination_model,
        "checkpoint_required": not request.waiting_for_source,
        "instruction": (
            f"Call delegate_status with operation_id={request.operation_id} "
            "to observe completion or failure."
        ),
    }


def _committed(thread_id: str, outcome: ModelSwitchOutcome) -> dict[str, Any]:
    from thread.model_row import continuity_note

    projection_mode = outcome.preparation.projection_mode if outcome.preparation is not None else None
    reply: dict[str, Any] = {
        "ok": True,
        "thread_id": thread_id,
        "old_model": outcome.old_model,
        "new_model": outcome.new_model,
        "changed": outcome.changed,
        "model_updated_at": outcome.committed_at,
        "continuity": continuity_note(projection_mode=projection_mode),
    }
    if outcome.post_effects_error:
        reply["warning"] = (
            "model switch committed, but post-switch cleanup or "
            f"notification failed: {outcome.post_effects_error}"
        )
    return reply
