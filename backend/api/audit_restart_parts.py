"""One checkpoint's parts for the restart_holds read: how each is measured, held and summed."""

from __future__ import annotations

import json
import math

from core.checkpoint_snapshot_render import CAPTURE_FAILED_JSON
from core.continuity_render import (
    ContinuitySnapshotUnreadable, read_continuity_snapshot, render_continuity_entries,
)

#: The tool-definition caveat this read states, carried on every row.
_TOOL_CAVEAT = (
    "estimate: CORSIA MCP tool definitions only, and only for claude-code and "
    "codex receipts; the harness's own schemas are not recorded"
)


def _life_stats(values: list[int]) -> dict:
    """Count, median, p90 and max of the measured checkpoint lives.

    A kind with no indexed entry rows has no measured lives: count 0 with
    null median, p90 and max, the null-not-zero rule of ``_stats``.
    """
    stats = _stats(values)
    return {"count": len(values), "median": stats["median"],
            "p90": stats["p90"], "max": max(values) if values else None}


def _stats(values: list[int]) -> dict:
    """Median, p90 and total of the measured values; unmeasured reads null.

    A part with no measured values reads ``null``, never 0: a measured zero
    would report an unmeasured part as if it were that size. The reason sits
    beside it on the part -- ``null_reasons`` (tool definitions),
    ``unavailable`` (instructions), ``not_captured``/``unreadable`` (rendered
    parts), or ``checkpoints`` 0 when the kind had none in the window.
    """
    if not values:
        return {"median": None, "p90": None, "total": None}
    ordered = sorted(values)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) // 2
    p90 = ordered[min(len(ordered) - 1, max(0, math.ceil(0.9 * len(ordered)) - 1))]
    return {"median": median, "p90": p90, "total": sum(values)}


def _new_part() -> dict:
    return {
        "bytes": {"median": None, "p90": None, "total": None},
        "approx_tokens": {"median": None, "p90": None, "total": None},
        "not_captured": 0,
        "unreadable": 0,
    }


def _measure(part: dict, text: str) -> None:
    part["bytes"]["_values"] = part["bytes"].get("_values", [])
    part["approx_tokens"]["_values"] = part["approx_tokens"].get("_values", [])
    part["bytes"]["_values"].append(len(text.encode("utf-8")))
    part["approx_tokens"]["_values"].append(len(text) // 4)


def _measure_continuity(part: dict, snapshot_json: str | None) -> None:
    """Rendered saved entries; NULL never captured, off-contract unreadable.

    The renderer degrades behind a marker instead of raising, so the read
    classifies with the same shared reader first and renders only what passed.
    """
    if snapshot_json is None:
        part["not_captured"] += 1
        return
    try:
        read_continuity_snapshot(snapshot_json)
    except ContinuitySnapshotUnreadable:
        part["unreadable"] += 1
        return
    _measure(part, render_continuity_entries(snapshot_json))


def _measure_snapshot(part: dict, raw: str | None, renderer) -> None:
    """A frozen snapshot column rendered by the product's own renderer."""
    if raw is None or raw == CAPTURE_FAILED_JSON:
        part["not_captured"] += 1
        return
    try:
        json.loads(raw)
    except (TypeError, ValueError):
        part["unreadable"] += 1
        return
    _measure(part, renderer(raw))


def _new_acc() -> dict:
    return {
        "checkpoints": 0,
        "parts": {
            "summary": _new_part(),
            "saved_entries": _new_part(),
            "plan_status": _new_part(),
            "files_list": _new_part(),
            "kept_messages": _new_part(),
            "instructions_tokens": {"estimate": True, "not_from_checkpoint": True,
                                    "_values": [], "unavailable": 0},
            "tool_definition_tokens": {"estimate": True, "not_from_checkpoint": True,
                                       "caveat": _TOOL_CAVEAT, "_values": [],
                                       "null_reasons": {}},
        },
        "entry_survival": {},
        "reviewed_at_age": {},
    }


def _finish_acc(acc: dict) -> dict:
    for part in acc["parts"].values():
        if "_values" in part:  # a token-estimate part
            part["tokens"] = _stats(part.pop("_values"))
        else:  # a rendered-size part
            for key in ("bytes", "approx_tokens"):
                part[key] = _stats(part[key].pop("_values", []))
    return acc


def _record_kept(part: dict, count: int, chars: int, byte_count: int) -> None:
    """Record one checkpoint's carried tail, once all of it has been counted."""
    if not count:
        # The boundary covered everything: the zeros below are measured
        # values and record like any other value, beside the count.
        part["no_kept_messages"] = part.get("no_kept_messages", 0) + 1
    part["bytes"].setdefault("_values", []).append(byte_count)
    part["approx_tokens"].setdefault("_values", []).append(chars // 4)


def _fold(into: dict, measured: dict) -> None:
    """Add one whole checkpoint's values and counts to its kind's."""
    for key, value in measured.items():
        if key == "_values":
            into.setdefault(key, []).extend(value)
        elif isinstance(value, dict):
            _fold(into.setdefault(key, {}), value)
        elif isinstance(value, int) and not isinstance(value, bool):
            into[key] = into.get(key, 0) + value
