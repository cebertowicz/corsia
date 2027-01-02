"""Worktrees whose PR merged, with the head and time of the merge.

The PR hook records a worktree here. The nightly pass removes it once a full day
has gone by, but only while its HEAD is still the one recorded; anything newer
falls back to the ordinary idle rule. The record lives
under the state root, so a backend restart does not forget it; a missing or
unreadable record only means the ordinary idle rule applies.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import NamedTuple

from loguru import logger

from infra.fs_durability import write_atomic

_LOCK = threading.Lock()


class MergedRecord(NamedTuple):
    head: str
    merged_at: float


def _store_path() -> Path:
    from infra.config import STATE_ROOT

    return STATE_ROOT / "worktree_reaper" / "pr_terminal.json"


def _read() -> dict[str, dict[str, object]]:
    try:
        data = json.loads(_store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict[str, dict[str, object]]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    live = {key: value for key, value in data.items() if os.path.lexists(key)}
    write_atomic(path, json.dumps(live, sort_keys=True).encode("utf-8"), mode=0o600)


def _record(value: object) -> MergedRecord | None:
    """Read one stored value; None when it is damaged."""
    if not isinstance(value, dict):
        return None
    head, merged_at = value.get("head"), value.get("recorded_at")
    if isinstance(head, str) and isinstance(merged_at, (int, float)):
        return MergedRecord(head, float(merged_at))
    return None


def remember_pr_terminal(worktree: Path, head: str, merged_at: float) -> None:
    """Record that a PR holding ``worktree`` at ``head`` merged at ``merged_at``.

    The latest merge of a head counts: a second PR merged from it starts a new day,
    and a repeated or late event for an earlier merge changes nothing.
    """
    with _LOCK:
        data = _read()
        known = _record(data.get(str(worktree)))
        if known is not None and known.head == head and known.merged_at >= merged_at:
            return
        data[str(worktree)] = {"head": head, "recorded_at": merged_at}
        try:
            _write(data)
        except OSError as exc:
            logger.warning("worktree_reaper: could not record merged worktree: {}", exc)


def forget_pr_terminal(worktree: Path) -> None:
    """Drop a record once its worktree is gone."""
    with _LOCK:
        data = _read()
        if data.pop(str(worktree), None) is None:
            return
        try:
            _write(data)
        except OSError as exc:
            logger.warning("worktree_reaper: could not clear merged worktree: {}", exc)


def pr_terminal_records() -> dict[str, MergedRecord]:
    """Return recorded worktree paths mapped to their merge; a damaged record is left out."""
    with _LOCK:
        data = _read()
    records = {key: _record(value) for key, value in data.items()}
    return {key: record for key, record in records.items() if record is not None}
