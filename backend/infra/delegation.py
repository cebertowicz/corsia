"""Delegated-thread model validation: creation requires an explicit nonblank model."""

from __future__ import annotations

import json
from pathlib import Path

_SEED_PATH = Path(__file__).parent / "delegation_defaults.json"

class DelegationModelRequired(RuntimeError):
    """A delegated-thread creation request omitted a usable model."""


def _load_delisted_models() -> set[str]:
    """Model ids the JSON seed marks as retired/delisted."""
    if not _SEED_PATH.exists():
        return set()
    try:
        data = json.loads(_SEED_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return set()
    return {m for m in (data.get("delisted_models") or []) if m}


def is_delisted_model(model: str | None) -> bool:
    """True when ``model`` is a data-configured retired model id/alias."""
    value = (model or "").strip()
    return bool(value and value in _load_delisted_models())


def require_explicit_thread_model(passed_model: str | None) -> str:
    """Return the explicit model a newly created delegated thread runs.

    No system default is consulted: an absent or blank model fails before any
    thread exists.
    """
    if passed_model and passed_model.strip():
        return passed_model.strip()
    raise DelegationModelRequired(
        "No model for delegated thread: model is required and was omitted or "
        "blank. Pass an explicit dispatchable model id from the model catalog "
        "and resend."
    )
