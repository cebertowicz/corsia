"""What a restart holds, by part: rendered size per kind of thread, plus item life.

A restart is the first call after a checkpoint. The checkpoint it delivers is
rendered by ``core.checkpoint_render.render_installed_checkpoint`` from stored
columns only, so this read calls the product renderers on those columns and
measures what the agent would receive -- never a copy of a renderer's rules,
and never the stored column size where rendering shrinks it (saved entries
collapse to one index line outside five fields).

Per kind of thread over installed checkpoints whose ``started_at`` is in the
window:

* **summary** -- the narrative section as rendered (its header plus
  ``raw_result``),
* **saved_entries** -- ``render_continuity_entries`` of the frozen snapshot,
* **plan_status** / **files_list** -- ``render_plan_status_snapshot`` /
  ``render_artifact_snapshot``,
* **kept_messages** -- the ``stored_message_pressure`` measure
  (``infra.audit_reads``, whose statement lives in ``infra.audit_stored_messages``)
  per checkpoint's ``through_seq``: messages after the boundary and up to the
  checkpoint's install -- the tail the restart actually carried, characters and
  characters/4 tokens, never the spans later checkpoints cut.
* **instructions_tokens** and **tool_definition_tokens** -- token estimates
  not from the checkpoint (every call carries them), labelled
  ``not_from_checkpoint`` and ``estimate``. Instructions are the restart
  Turn's ``context_manifests.entries_json[].prompt_tokens`` sum; tool
  definitions are ``context_usage.tool_def_tokens`` on the first terminal
  message after the boundary, which for claude-code and codex counts only the
  CORSIA MCP tools, and native threads carry no receipt at all -- null with a
  reason, never 0.

A NULL snapshot column counts under ``not_captured`` per part, a capture that
failed or text off its contract under ``unreadable`` -- never as 0 bytes. A
part with no measured values reads ``null`` with its reason beside it (the
``null_reasons``/``unavailable``/``not_captured``/``unreadable`` counts, or
``checkpoints`` 0), never 0; a measured zero -- a checkpoint that kept nothing
past its boundary -- reads 0.
Saved entries' life: per kind, the count, median, p90 and max of how many of
the thread's own installed checkpoints each entry revision rode
(``checkpoint_entry_search`` first/last generation) -- distribution stats,
never buckets, so no cut point of theirs is stated anywhere -- and buckets of
each active entry's ``reviewed_at`` age, with ``never_reviewed`` its own
bucket. Both read the scope's whole history -- all time, not the window. No
entry text and no entry ids leave this read.

The whole report is more reading than one 1.5-second read can hold on a busy
machine, so :class:`RestartHolds` keeps its place between short reads. Rows
written while it runs can be missed; checkpoints started after it began are left
out, and ages are taken at its start.

Nothing here records, stores or indexes anything.
"""

from __future__ import annotations

import sqlite3
import time
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from typing import NamedTuple

from api.audit_agent_hours import THREAD_KIND_SQL
from api.audit_restart_attribution import _measure_instructions, _measure_tools
from api.audit_restart_parts import (
    _finish_acc, _fold, _life_stats, _measure, _measure_continuity, _measure_snapshot, _new_acc, _record_kept,
)
from core.checkpoint_render import CHECKPOINT_NARRATIVE_HEADER
from core.checkpoint_snapshot_render import render_artifact_snapshot, render_plan_status_snapshot
from infra.audit_checkpoint_health import first_order_in_window
from infra.audit_reads import TIMEOUT_SECONDS, AuditReadError
from infra.audit_stored_messages import STORED_MESSAGES_UNTIL_SQL
from infra.queries import thread_available_sql

#: How long one piece starts new work, well inside the read deadline that still cuts it.
#: Measured on a synthetic store of 3.6M messages under load: at 0.5 s the longest piece
#: took 1.15 s; at 1.0 s pieces passed 1.5 s.
PIECE_SECONDS = 0.5

_KIND_THREADS_SQL = (
    "SELECT t.id, " + THREAD_KIND_SQL + " AS kind FROM threads t "
    "WHERE t.user_id=? AND t.project_id=? AND " + thread_available_sql("t")
)

#: The window by order and date alone: a checkpoint's large texts are read later, one
#: checkpoint at a time. The ceiling is the newest order when the report began, so
#: checkpoints installed meanwhile cannot extend the scan.
_WINDOW_ORDERS_SQL = (
    "SELECT generation_order, thread_id, status='installed' "
    "AND julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) AS inside "
    "FROM checkpoints WHERE generation_order BETWEEN ? AND ? ORDER BY generation_order"
)
_CHECKPOINT_SQL = (
    "SELECT source_harness, through_seq, installed_at FROM checkpoints WHERE generation_order=?"
)
_CHECKPOINT_TEXTS_SQL = (
    "SELECT raw_result, continuity_snapshot_json, artifact_snapshot_json, plan_status_snapshot_json "
    "FROM checkpoints WHERE generation_order=?"
)

#: The thread's next installed checkpoint, which ends this one's life for the
#: restart attribution reads. One seek on checkpoints_listing, one row.
_NEXT_INSTALL_SQL = (
    "SELECT installed_at FROM checkpoints WHERE thread_id=? "
    "AND generation_order>? AND status='installed' ORDER BY generation_order LIMIT 1"
)

#: Survival counts the thread's own installed checkpoints: how many of the
#: checkpoints a thread installed carry each entry revision between its first
#: and last indexed generation_order. The orders are a global AUTOINCREMENT
#: across threads (checkpoints.generation_order), so their difference counts
#: every thread's checkpoints between the two; ``_read_lives`` counts inside
#: the thread instead, by bisection. Counting in SQL per entry costs entries times
#: checkpoints per life, which passes the deadline where a few threads hold most
#: of the history (#4470).
#: No ORDER BY on the orders, and the ceiling behind a unary +: with either, SQLite
#: walks checkpoints_listing and reads every wide row; without them the
#: checkpoints_current index answers alone.
#: Both statements read the thread's whole history -- all time, not the window.
_INSTALLED_ORDERS_SQL = (
    "SELECT generation_order FROM checkpoints WHERE thread_id=? AND status='installed' AND +generation_order<=?"
)
_ENTRY_SPANS_SQL = (
    "SELECT history_epoch, entry_id, revision, first_generation_order, last_generation_order "
    "FROM checkpoint_entry_search WHERE thread_id=? AND (history_epoch, entry_id, revision)>(?,?,?) "
    "AND first_generation_order<=? ORDER BY history_epoch, entry_id, revision"
)

_REVIEWED_SQL = (
    "SELECT "
    # Bucket cutoffs, what each band separates for the reader (EAS10): the
    # review-age bands are the repo's own time steps -- the audit reads' day
    # granularity, the 7-day staleness line audit_plan_activity already uses
    # for a plan's last activity, and the 30-day window analytics defaults to.
    # * never_reviewed: no checkpoint review has ever given a verdict; the
    #   rotating review queue's first offer.
    # * under_1d (<1): reviewed today -- fresh enough that the next review
    #   need not re-read it.
    # * 1_to_7d (<7): reviewed within the week -- inside the staleness line.
    # * 7_to_30d (<30): reviewed within the month but past the week.
    # * over_30d (30+): last reviewed beyond the month -- review debt.
    "CASE WHEN e.reviewed_at IS NULL THEN 'never_reviewed' "
    "WHEN julianday(?1)-julianday(e.reviewed_at)<1 THEN 'under_1d' "
    "WHEN julianday(?1)-julianday(e.reviewed_at)<7 THEN '1_to_7d' "
    "WHEN julianday(?1)-julianday(e.reviewed_at)<30 THEN '7_to_30d' "
    "ELSE 'over_30d' END AS bucket, count(*) AS n "
    "FROM continuity_entries e WHERE e.thread_id=?2 AND e.state='active' GROUP BY bucket"
)


class _Tail(NamedTuple):
    """The kept messages counted so far, and the last one counted."""

    seq: int
    messages: int = 0
    chars: int = 0
    bytes: int = 0


class RestartHolds:
    """One report, read a piece at a time.

    Each step either finishes or keeps its place, so a piece the deadline cuts loses at most
    the row it was on. ``progress`` moves whenever something was read for good: a caller that
    sees it stand still knows the piece got nowhere.
    """

    def __init__(self) -> None:
        self.now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        self.progress = 0
        self.rows: list[dict] | None = None
        #: The thread being read, and the kept messages of its checkpoint counted so far.
        self.reading: str | None = None
        self.tail: _Tail | None = None
        self._scope = self._window = ("", "")  # named by the first piece
        self._kinds: dict[str, str] = {}
        self._accs: dict[str, dict] = {}
        self._lives: dict[str, list[int]] = {}
        self._next_order = self._ceiling = 0
        self._fresh = _new_acc()
        self._orders: list[int] | None = None
        self._span = (-1, -1, -1)
        self._todo: deque[tuple[Callable[..., bool], tuple]] = deque([(self._list_threads, ())])

    @property
    def done(self) -> bool:
        return self.rows is not None

    def advance(self, db: sqlite3.Connection, user_id: str, project_id: str,
                since: str, until: str, _limit: int) -> list[dict]:
        """Read for about ``PIECE_SECONDS``: the report's rows once it is done, else none yet."""
        if self._scope == ("", ""):
            self._scope, self._window = (user_id, project_id), (since, until)
        elif self._scope != (user_id, project_id):
            raise AuditReadError("scope_denied", "This thread changed project while the report ran; call again.")
        stop = time.monotonic() + PIECE_SECONDS
        while self._todo:
            step, args = self._todo[0]
            if step(db, stop, *args):
                self._todo.popleft()
                self.progress += 1
            if time.monotonic() >= stop:
                break
        return self.rows or []

    def _list_threads(self, db: sqlite3.Connection, _stop: float) -> bool:
        self._kinds = {str(row["id"]): str(row["kind"]) for row in db.execute(_KIND_THREADS_SQL, self._scope)}
        self._accs = {kind: _new_acc() for kind in set(self._kinds.values())}
        self._ceiling = db.execute("SELECT coalesce(max(generation_order),0) FROM checkpoints").fetchone()[0]
        self._todo.extend([(self._find_window, ()), (self._scan_window, ())])
        return True

    def _find_window(self, db: sqlite3.Connection, _stop: float) -> bool:
        # The floor checkpoint_health uses: it stops the scan before the unindexed
        # started_at filter, which then decides.
        self._next_order = first_order_in_window(db, self._window[0])
        return True

    def _scan_window(self, db: sqlite3.Connection, stop: float) -> bool:
        for order, thread_id, inside in db.execute(
                _WINDOW_ORDERS_SQL, (*self._window, self._next_order, self._ceiling)):
            if inside and thread_id in self._kinds:
                self._todo.extend((step, (thread_id, order)) for step in (
                    self._read_texts, self._read_kept, self._read_instructions, self._read_tools, self._add_checkpoint))
            self._next_order = order + 1
            self.progress += 1
            if time.monotonic() >= stop:
                return False
        for thread_id in self._kinds:
            self._todo.extend([(self._read_lives, (thread_id,)), (self._read_ages, (thread_id,))])
        self._todo.append((self._finish, ()))
        return True

    # One checkpoint is measured apart and added only when all of it was read, so one deleted
    # halfway leaves nothing behind. Every step finds it gone and moves on.

    def _read_texts(self, db: sqlite3.Connection, _stop: float, thread_id: str, order: int) -> bool:
        cp = db.execute(_CHECKPOINT_TEXTS_SQL, (order,)).fetchone()
        self.reading, self.tail, self._fresh = thread_id, None, _new_acc()
        if cp is None:
            return True
        parts = self._fresh["parts"]
        if cp["raw_result"] is None:
            parts["summary"]["not_captured"] += 1
        else:
            _measure(parts["summary"], CHECKPOINT_NARRATIVE_HEADER + cp["raw_result"])
        _measure_continuity(parts["saved_entries"], cp["continuity_snapshot_json"])
        _measure_snapshot(parts["files_list"], cp["artifact_snapshot_json"], render_artifact_snapshot)
        _measure_snapshot(parts["plan_status"], cp["plan_status_snapshot_json"], render_plan_status_snapshot)
        return True

    def _read_kept(self, db: sqlite3.Connection, stop: float, thread_id: str, order: int) -> bool:
        """Count the carried tail in seq insertion order, up to the first message after the install."""
        cp = db.execute(_CHECKPOINT_SQL, (order,)).fetchone()
        if cp is None:
            return True
        part = self._fresh["parts"]["kept_messages"]
        if cp["installed_at"] is None:
            # install() stamps every installed row; a missing stamp is a defect
            # to count, never a tail to guess.
            part["boundary_unavailable"] = 1
            return True
        tail = self.tail or _Tail(cp["through_seq"] or 0)
        for row in db.execute(STORED_MESSAGES_UNTIL_SQL, (cp["installed_at"], thread_id, tail.seq)):
            if row["past"]:
                break
            tail = self.tail = _Tail(
                row["seq"], tail.messages + 1, tail.chars + row["chars"], tail.bytes + row["bytes"])
            self.progress += 1
            if time.monotonic() >= stop:
                return False
        _record_kept(part, tail.messages, tail.chars, tail.bytes)
        return True

    def _read_instructions(self, db: sqlite3.Connection, _stop: float, thread_id: str, order: int) -> bool:
        cp = db.execute(_CHECKPOINT_SQL, (order,)).fetchone()
        if cp is not None:
            _measure_instructions(self._fresh["parts"]["instructions_tokens"], db, thread_id,
                                  cp["installed_at"], self._next_install(db, thread_id, order))
        return True

    def _read_tools(self, db: sqlite3.Connection, _stop: float, thread_id: str, order: int) -> bool:
        cp = db.execute(_CHECKPOINT_SQL, (order,)).fetchone()
        if cp is not None:
            _measure_tools(self._fresh["parts"]["tool_definition_tokens"], db, str(cp["source_harness"]),
                           thread_id, cp["through_seq"], self._next_install(db, thread_id, order))
        return True

    @staticmethod
    def _next_install(db: sqlite3.Connection, thread_id: str, order: int) -> str | None:
        row = db.execute(_NEXT_INSTALL_SQL, (thread_id, order)).fetchone()
        return row["installed_at"] if row else None

    def _add_checkpoint(self, db: sqlite3.Connection, _stop: float, thread_id: str, order: int) -> bool:
        if db.execute(_CHECKPOINT_SQL, (order,)).fetchone() is not None:
            self._fresh["checkpoints"] = 1
            _fold(self._accs[self._kinds[thread_id]], self._fresh)
        return True

    def _read_lives(self, db: sqlite3.Connection, stop: float, thread_id: str) -> bool:
        """How many of the thread's installed checkpoints each entry revision rode."""
        lives = self._lives.setdefault(self._kinds[thread_id], [])
        for *key, first, last in db.execute(_ENTRY_SPANS_SQL, (thread_id, *self._span, self._ceiling)):
            if self._orders is None:  # read only for a thread that has entries
                self._orders = sorted(row[0] for row in db.execute(_INSTALLED_ORDERS_SQL, (thread_id, self._ceiling)))
            lives.append(bisect_right(self._orders, last) - bisect_left(self._orders, first))
            self._span = tuple(key)
            self.progress += 1
            if time.monotonic() >= stop:
                return False
        self._orders, self._span = None, (-1, -1, -1)
        return True

    def _read_ages(self, db: sqlite3.Connection, _stop: float, thread_id: str) -> bool:
        counted = db.execute(_REVIEWED_SQL, (self.now, thread_id)).fetchall()
        _fold(self._accs[self._kinds[thread_id]]["reviewed_at_age"], {row["bucket"]: row["n"] for row in counted})
        return True

    def _finish(self, db: sqlite3.Connection, _stop: float) -> bool:
        there = {str(row["id"]) for row in db.execute(_KIND_THREADS_SQL, self._scope)}
        gone = [kind for thread_id, kind in self._kinds.items() if thread_id not in there]
        rows = []
        for kind, acc in sorted(self._accs.items()):
            acc["entry_survival"] = _life_stats(self._lives.get(kind, []))
            if kind in gone:
                acc["threads_gone_while_reading"] = gone.count(kind)
            rows.append({"kind": kind, **_finish_acc(acc)})
        self.rows = rows
        return True


def read_restart_holds(db: sqlite3.Connection, user_id: str, project_id: str,
                       since: str, until: str, limit: int) -> list[dict]:
    """The whole report over one connection: one row per kind of thread.

    Kinds come from the one classifier every audit read uses
    (``THREAD_KIND_SQL``, the thread-kind arm of ``api.audit_kinds.KIND_CASE``;
    KIND_CASE itself classifies usage rows by source, and this read counts
    checkpoints, so it takes the same arm directly -- never a second kind
    list). The window floor and the deadline are the audit reads' own.
    ``api.audit_restart_report`` reads the same report across many connections.
    """
    deadline = time.monotonic() + TIMEOUT_SECONDS
    report = RestartHolds()
    while not report.done:
        if time.monotonic() >= deadline:
            raise AuditReadError("timeout", "Audit read timed out; narrow the window.")
        report.advance(db, user_id, project_id, since, until, limit)
    return report.rows or []
