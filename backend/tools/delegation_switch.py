"""The replies of ``delegate_set_model`` for a switch that is pending or committed."""

from __future__ import annotations

import json
from typing import Any


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, sort_keys=True)


def _delegate_pending_switch(
    thread_id: str,
    model: str,
    checkpoint_override,
    result,
) -> str:
    from infra.model_switch_types import SwitchRequest

    return _json(
        {
            "accepted": True,
            "thread_id": thread_id,
            "target_model": model,
            "switched": False,
            "checkpoint_model": "target"
            if checkpoint_override == "target"
            else "current",
            "operation_id": result.operation_id,
            "status": result.status,
            "pending_model": getattr(result, "destination_model", model),
            "checkpoint_required": not isinstance(result, SwitchRequest),
            "instruction": (
                "Call delegate_status with operation_id="
                f"{result.operation_id} to observe completion or failure."
            ),
        }
    )


def _delegate_committed_switch(thread_id: str, outcome) -> str:
    from thread.model_row import continuity_note

    projection_mode = (
        outcome.preparation.projection_mode if outcome.preparation is not None else None
    )
    response: dict[str, Any] = {
        "ok": True,
        "thread_id": thread_id,
        "old_model": outcome.old_model,
        "new_model": outcome.new_model,
        "changed": outcome.changed,
        "model_updated_at": outcome.committed_at,
        "continuity": continuity_note(projection_mode=projection_mode),
    }
    if outcome.post_effects_error:
        response["warning"] = (
            "model switch committed, but post-switch cleanup or "
            f"notification failed: {outcome.post_effects_error}"
        )
    return _json(response)
