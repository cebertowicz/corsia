"""Settle a day's passive notes and update the problems the next holder should hear."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import json
from pathlib import Path
from typing import NamedTuple

from core.file_cleanup_names import CountedOnly
from core.file_cleanup_state import load_state, save_state
from core.file_cleanup_warned import Warnings
from infra.passive_changes import REOFFER_UNWRITTEN, append_thread_context_note
from prompts import file_cleanup_text as text

REPORT_KIND = "file_cleanup.report"
LEAVING_KIND = "file_cleanup.leaving"
#: In a leaving note's details: whether it covers another agent's entries.
_COVERS_OTHERS = "covers_others"
_PROBLEMS = "problems"
_KINDS = ("failures", "stuck", "undeclared")


class LeavingNote(NamedTuple):
    text: str
    covers_others: bool


def leaving_notes(night: str, warned: Warnings, zone) -> dict[str, LeavingNote]:
    """Each warned agent's note. Thousands of entries take a while to word, so do it before the write opens."""
    return {reader: LeavingNote(text.leaving_note(night, items, zone), any(item.agent is not None for item in items))
            for reader, items in sorted(warned.by_reader.items())}


def write_night_notes(
        db, night: str, result: dict, leaving: Mapping[str, LeavingNote], unnamed: CountedOnly, unwarned: int) -> None:
    """Write every note inside the caller's transaction that marks this night noted."""
    from infra.corsia_agent import get_corsia_agent

    state = load_state(db)
    agent = get_corsia_agent(db=db)
    for reader, note in leaving.items():
        append_thread_context_note(
            db, thread_id=reader, summary=note.text,
            details={"kind": LEAVING_KIND, "night": night, REOFFER_UNWRITTEN: True, _COVERS_OTHERS: note.covers_others},
        )
    problems = state.setdefault(_PROBLEMS, {kind: {} for kind in _KINDS})
    _observe(problems, night, result)
    if agent:
        _offer_report(db, agent, problems, night, result, unnamed, unwarned)
    save_state(db, state)


def _observe(problems: dict, night: str, result: dict) -> None:
    stuck = set(result.get("stuck", []))
    unread = set(result.get("unchecked_paths", []))
    if result.get("checked_work_areas"):
        for name in set(problems["stuck"]) - stuck:
            path = Path(name)
            ancestors = (str(parent) for parent in path.parents)
            if name not in unread and unread.isdisjoint(ancestors):
                del problems["stuck"][name]
    _record_seen(problems["stuck"], stuck, night)
    undeclared = result.get("undeclared")
    if undeclared is not None:
        for name in set(problems["undeclared"]) - set(undeclared):
            del problems["undeclared"][name]
        _record_seen(problems["undeclared"], undeclared, night)
    if result.get("failed_twice"):
        problem = problems["failures"].setdefault(night, {})
        problem.update(last_verified=night, reason=result["failure"])


def _record_seen(records: dict, names, night: str) -> None:
    for name in names:
        records.setdefault(name, {})["last_verified"] = night


def _offer_report(db, agent: str, problems: dict, night: str, result: dict, unnamed: CountedOnly,
                  unwarned: int) -> None:
    _reconcile_delivery(db, agent, problems, night)
    hidden = {"stuck": unnamed.stuck, "undeclared": unnamed.undeclared}
    counted = dict.fromkeys(_KINDS, 0)
    untold: dict[str, dict[str, str | None]] = {kind: {} for kind in _KINDS}
    for kind, records in problems.items():
        for name, record in records.items():
            if kind != "failures" and (record["last_verified"] != night or name in hidden[kind]):
                continue
            if record.get("told_to") == agent:
                counted[kind] += 1
            else:
                untold[kind][name] = record.get("reason")
    unchecked = {
        "unread": len(result.get("unchecked_paths", [])),
        "unwarned": unwarned,
        "cleanup": result.get("cleanup_unchecked"),
        "workspace": result.get("workspace_unchecked"),
    }
    withheld = {kind: Counter(projects.values()) for kind, projects in hidden.items()}
    summary, named = text.corsia_note(night, untold, counted, unchecked, withheld)
    if summary is None:
        return
    seq = append_thread_context_note(
        db, thread_id=agent, summary=summary,
        details={"kind": REPORT_KIND, "night": night, REOFFER_UNWRITTEN: True},
    )
    for kind, name in named:
        problems[kind][name].update(told_to=agent, note_night=night, note_seq=seq)


def _reconcile_delivery(db, agent: str, problems: dict, night: str) -> None:
    cursor = db.execute("SELECT last_context_change_seq FROM threads WHERE id=?", (agent,)).fetchone()
    if cursor is None:
        return
    passed = [
        (kind, name, record) for kind, records in problems.items() for name, record in records.items()
        if record.get("told_to") == agent and "note_seq" in record and record["note_seq"] <= cursor[0]
    ]
    if not passed:
        return
    offered, delivered = _report_delivery(
        db, agent, cursor[0], min(record["note_seq"] for _, _, record in passed),
        {record["note_night"] for _, _, record in passed},
    )
    for kind, name, record in passed:
        note_night = record["note_night"]
        if note_night in offered and note_night not in delivered:
            continue
        record.pop("note_seq")
        record.pop("note_night")
        if note_night not in delivered:
            record.pop("told_to")
        elif kind == "failures" and name != night:
            del problems[kind][name]


def _report_delivery(db, agent: str, cursor: int, first_seq: int, nights: set[str]) -> tuple[set[str], set[str]]:
    """A reoffer has a new journal seq but keeps the recipient, kind and night."""
    dates = json.dumps(sorted(nights))
    offered = {row[0] for row in db.execute(
        """SELECT json_extract(details_json,'$.night') FROM context_change_journal
           WHERE object_kind='thread_context' AND object_id=? AND seq>?
             AND json_extract(details_json,'$.kind')=?
             AND json_extract(details_json,'$.night') IN (SELECT value FROM json_each(?))""",
        (agent, cursor, REPORT_KIND, dates),
    )}
    delivered = set()
    for note_night, status in db.execute(
        """SELECT DISTINCT json_extract(e.value,'$.details.night'),m.delivery_state FROM messages m,
               json_each(m.metadata,'$.context_events') e
           WHERE m.thread_id=? AND m.role='system' AND m.input_order IS NOT NULL
             AND json_extract(m.metadata,'$.event_type')='context.digest'
             AND json_extract(m.metadata,'$.journal_through_seq')>=?
             AND json_extract(e.value,'$.details.kind')=?
             AND json_extract(e.value,'$.details.night') IN (SELECT value FROM json_each(?))
             AND (m.delivery_state NOT IN ('failed','cancelled')
                  OR m.write_outcome IS NOT 'proved_no_write')""",
        (agent, first_seq, REPORT_KIND, dates),
    ):
        if status == "queued":
            offered.add(note_night)
        else:
            delivered.add(note_night)
    return offered, delivered


def withdraw_corsia_notes(db, previous: str | None) -> None:
    """Called in the role change transaction. Already materialized input is left alone.

    A leaving note about the previous holder's own files alone stays: they are still its own.
    """
    if previous:
        db.execute(
            "DELETE FROM context_change_journal WHERE object_kind='thread_context' AND object_id=? "
            "AND (json_extract(details_json,'$.kind')=? "
            f"OR (json_extract(details_json,'$.kind')=? AND json_extract(details_json,'$.{_COVERS_OTHERS}'))) "
            "AND seq>(SELECT last_context_change_seq FROM threads WHERE id=?)",
            (previous, REPORT_KIND, LEAVING_KIND, previous),
        )
    state = load_state(db)
    problems = state.get(_PROBLEMS)
    if not problems:
        return
    for records in problems.values():
        for record in records.values():
            record.pop("told_to", None)
            record.pop("note_seq", None)
            record.pop("note_night", None)
    save_state(db, state)
