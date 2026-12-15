"""The optional ``effort`` value of the worker-starting tools: its field, parsing and model check."""

from __future__ import annotations

from typing import Any

from infra.db_async import run_in_db
from llm.delegation_model import eligible_delegation_row

EFFORT_FIELD: dict[str, Any] = {
    "type": ["string", "null"],
    "description": (
        "Optional: how hard the worker thinks. Leave it out unless your instructions or the person name a "
        "level; the worker then runs at its model's usual level. When you set it, use one of the levels its "
        "model takes, listed in its model_catalog row at capabilities.reasoning_config.values."
    ),
}


def parse_effort(kwargs: dict[str, Any]) -> tuple[str | None, str | None]:
    """The requested effort level (None when absent or blank), or an error with nothing started."""
    raw = kwargs.get("effort")
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "Error: effort must be a string. Nothing was started. Send it again without effort."
    return raw.strip() or None, None


def create_thread_effort(kwargs: dict[str, Any], thread_kind: str) -> tuple[str | None, str | None]:
    """``parse_effort`` for ``delegate_create_thread``, which keeps a level only for a worker."""
    effort, error = parse_effort(kwargs)
    if error is None and effort is not None and thread_kind != "subagent":
        error = (
            "Error: effort can be set only on a worker (thread_kind 'subagent'). Nothing was created. "
            "Send it again without effort, or with thread_kind 'subagent'."
        )
    return effort, error


def effort_receipt(status_row: dict[str, Any], effort: str) -> tuple[dict[str, str], str | None]:
    """Receipt fields for an accepted level, or the refusal; the check reads the model-list row."""
    from llm.effort_check import check_effort

    verdict = check_effort(status_row, effort)
    if verdict.refusal:
        return {}, verdict.refusal
    receipt = {"effort": effort}
    if verdict.note:
        receipt["effort_note"] = verdict.note
    return receipt, None


async def admit_effort(model: str, effort: str, scope: dict) -> tuple[str | None, dict[str, str], str | None]:
    """Model eligibility and the level check in one read: ``(model, receipt, error text)``."""
    model, status_row, refusal = await run_in_db(lambda: eligible_delegation_row(model, **scope))
    if refusal:
        return None, {}, f"Error: {refusal}"
    receipt, error = effort_receipt(status_row, effort) if status_row is not None else ({}, None)
    return model, receipt, error
