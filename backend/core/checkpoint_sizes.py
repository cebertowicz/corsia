"""Save how big an installed checkpoint is and how old its entries are.

Started once per install, after it has committed. The install, the turn and the
next wake never wait for it: the numbers are worked out on the bulk read lane
with no write lock held, then filled into the row the install left, in one short
transaction. A save that fails is logged and leaves that row without sizes, which
the ``restart_holds`` report counts as not saved. It is not tried again.

Saves run one at a time. A restart can announce many installs together, and one
line of work there is enough: nothing waits for these numbers. Shutdown cancels
that work with the other background tasks (``infra.background_tasks``), and a
checkpoint still waiting stays without sizes.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from bisect import bisect_left
from collections import deque
from datetime import datetime, timedelta

from loguru import logger

from core.checkpoint_render import CHECKPOINT_NARRATIVE_HEADER
from core.checkpoint_snapshot_render import (
    ARTIFACT_HEADER, CAPTURE_FAILED_JSON, PLAN_HEADER, render_artifact_snapshot,
    render_plan_status_snapshot, rendered_unreadable,
)
from core.continuity_render import (
    ContinuitySnapshotUnreadable, read_continuity_snapshot, render_continuity_entries,
    render_entry_lines,
)
from infra.audit_stored_messages import STORED_MESSAGES_UNTIL_SQL
from infra.background_tasks import track_background_task
from infra.checkpoint_sizes import (
    AGE_BANDS, NOT_CAPTURED, UNREADABLE, FilesSize, KeptSize, KindSizes, pack, save_sizes,
)
from infra.db_async import run_bulk, run_in_db
from infra.time import utc_storage_datetime

_waiting: deque[str] = deque()
_task: asyncio.Task[None] | None = None

_CHECKPOINT_SQL = (
    "SELECT thread_id,history_epoch,generation_order,through_seq,installed_at,raw_result,"
    "continuity_snapshot_json,artifact_snapshot_json,plan_status_snapshot_json "
    "FROM checkpoints WHERE id=? AND status='installed'"
)
# Both start from the checkpoint's own entry ids, so a thread's long history of
# retired entries is never walked. CROSS JOIN keeps that order.
_LIVE_ENTRIES_SQL = (
    "SELECT e.entry_id,e.revision,e.updated_at,e.reviewed_at FROM json_each(?) held "
    "CROSS JOIN continuity_entries e ON e.thread_id=? AND e.history_epoch=? AND e.entry_id=held.value "
    "WHERE e.state='active'"
)
_FIRST_HELD_SQL = (
    "SELECT s.entry_id,min(s.first_generation_order) AS first_order FROM json_each(?) held "
    "CROSS JOIN checkpoint_entry_search s ON s.thread_id=? AND s.history_epoch=? "
    "AND s.entry_id=held.value GROUP BY s.entry_id"
)
_INSTALLED_ORDERS_SQL = (
    "SELECT generation_order FROM checkpoints WHERE thread_id=? AND history_epoch=? "
    "AND status='installed' AND generation_order<=? ORDER BY generation_order"
)


def start_save(checkpoint_id: str) -> None:
    """Queue one installed checkpoint; returns at once and never raises for its save."""
    global _task
    _waiting.append(checkpoint_id)
    loop = asyncio.get_running_loop()
    if _task is None or _task.done() or _task.get_loop() is not loop:
        _task = loop.create_task(_drain(), name="checkpoint-sizes")
        track_background_task(_task)


async def _drain() -> None:
    while _waiting:
        checkpoint_id = _waiting.popleft()
        try:
            sizes = await run_bulk(_measure, checkpoint_id)
            if sizes is not None:
                await run_in_db(save_sizes, checkpoint_id, sizes)
        except asyncio.CancelledError:
            _waiting.clear()
            raise
        except Exception:
            logger.exception("checkpoint sizes not saved: {}", checkpoint_id)


def _measure(checkpoint_id: str) -> str | None:
    from infra.database import get_db

    db = get_db()
    try:
        return measure_checkpoint(db, checkpoint_id)
    finally:
        db.close()


def measure_checkpoint(db: sqlite3.Connection, checkpoint_id: str) -> str | None:
    """The stored form of one installed checkpoint's sizes, or None when it is gone.

    Sizes are UTF-8 bytes from the renderers the agent's own text comes from.
    Kept messages are the exception: their stored size, because long tool
    results are shortened when the context is built.
    """
    row = db.execute(_CHECKPOINT_SQL, (checkpoint_id,)).fetchone()
    if row is None:
        return None
    summary = row["raw_result"]
    entries, headings = _entries(db, row)
    return pack({
        "summary": NOT_CAPTURED if summary is None else _size(CHECKPOINT_NARRATIVE_HEADER + summary),
        "plan": _plan(row["plan_status_snapshot_json"]),
        "files": _files(row["artifact_snapshot_json"]),
        "kept": _kept(db, row),
        "entries": entries,
        "headings": headings,
    })


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _plan(raw: str | None) -> int | str:
    if raw is None or raw == CAPTURE_FAILED_JSON:
        return NOT_CAPTURED
    text = render_plan_status_snapshot(raw)
    return UNREADABLE if rendered_unreadable(PLAN_HEADER, text) else _size(text)


def _files(raw: str | None) -> FilesSize | str:
    if raw is None or raw == CAPTURE_FAILED_JSON:
        return NOT_CAPTURED
    text = render_artifact_snapshot(raw)
    if rendered_unreadable(ARTIFACT_HEADER, text):
        return UNREADABLE
    snapshot = json.loads(raw)
    return FilesSize(_size(text), len(snapshot["rows"]), snapshot["omitted_count"])


def _kept(db: sqlite3.Connection, row: sqlite3.Row) -> KeptSize:
    """The tail after the boundary, up to the first message created after the install."""
    messages = stored = 0
    for message in db.execute(
        STORED_MESSAGES_UNTIL_SQL, (row["installed_at"], row["thread_id"], row["through_seq"]),
    ):
        if message["past"]:
            break
        messages += 1
        stored += message["bytes"] or 0
    return KeptSize(messages, stored)


def _entries(db: sqlite3.Connection, row: sqlite3.Row) -> tuple[dict[str, KindSizes] | str, int]:
    """Saved entries by kind, and the bytes of the headings and hint around them."""
    snapshot = row["continuity_snapshot_json"]
    if snapshot is None:
        return NOT_CAPTURED, 0
    try:
        held = read_continuity_snapshot(snapshot)
    except ContinuitySnapshotUnreadable:
        return UNREADABLE, 0
    scope = (json.dumps([entry.entry_id for entry in held]), row["thread_id"], row["history_epoch"])
    # The placement worker starts beside this read and may give one of the
    # entries it was handed a newer review time first, or clear it. Accepted: it
    # touches only the few entries this checkpoint selected.
    live = {entry["entry_id"]: entry for entry in db.execute(_LIVE_ENTRIES_SQL, scope)}
    first_held = dict(tuple(pair) for pair in db.execute(_FIRST_HELD_SQL, scope))
    orders = [order for (order,) in db.execute(
        _INSTALLED_ORDERS_SQL, (row["thread_id"], row["history_epoch"], row["generation_order"]))]
    installed_at = utc_storage_datetime(row["installed_at"])
    kinds: dict[str, KindSizes] = {}
    for entry in held:
        # Each line ends in a break except the block's last, so the headings
        # below come out one byte short of their own text, never the entries.
        size = sum(_size(line) + 1 for line in render_entry_lines(entry))
        band, unreviewed = AGE_BANDS.index("age_unknown"), False
        now = live.get(entry.entry_id)
        if now is not None and now["revision"] == entry.revision:
            band, unreviewed = _age_band(installed_at, now), now["reviewed_at"] is None
        total = kinds.get(entry.field) or KindSizes(0, 0, 0, [0] * (2 * len(AGE_BANDS)), [])
        total.bands[2 * band] += 1
        total.bands[2 * band + 1] += size
        if entry.entry_id in first_held:
            total.carried.append(len(orders) - bisect_left(orders, first_held[entry.entry_id]))
        kinds[entry.field] = total._replace(
            held=total.held + 1, bytes=total.bytes + size,
            never_reviewed=total.never_reviewed + unreviewed,
        )
    for total in kinds.values():
        total.carried.sort()
    whole = _size(render_continuity_entries(snapshot))
    return kinds, whole - sum(total.bytes for total in kinds.values())


def _age_band(installed_at: datetime, entry: sqlite3.Row) -> int:
    """Which of ``AGE_BANDS`` holds the time since the entry was last changed or reviewed."""
    touched = max(utc_storage_datetime(at) for at in (entry["updated_at"], entry["reviewed_at"]) if at)
    age = installed_at - touched
    return 0 if age < timedelta(days=14) else 1 if age < timedelta(days=30) else 2
