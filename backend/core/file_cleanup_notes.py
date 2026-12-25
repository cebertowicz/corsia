"""Settle a day's passive notes and update the problems the next holder should hear."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date
import json
from pathlib import Path

from loguru import logger

from core.file_cleanup_listed import withdraw_listings
from core.file_cleanup_names import CountedOnly, counted_only
from core.file_cleanup_state import LEAVING_WINDOW, failure_category, load_state, night_key, save_state
from core.file_cleanup_warned import Warnings, find_warnings
from infra.passive_changes import REOFFER_UNWRITTEN, append_thread_context_note
from prompts import file_cleanup_text as text

REPORT_KIND = "file_cleanup.report"
LEAVING_KIND = "file_cleanup.leaving"
#: In a leaving note's details: whether it covers another agent's entries, named or counted.
_COVERS_OTHERS = "covers_others"
_PROBLEMS = "problems"
#: ``wanted`` is what is held and still needed, ``stuck`` whatever else could not be removed.
_KINDS = ("failures", "wanted", "stuck", "undeclared")


def write_night_notes(db, night: str, result: dict, zone, unnamed: CountedOnly, warned: Warnings) -> None:
    """Write every note inside the caller's transaction that marks this night noted."""
    from infra.corsia_agent import get_corsia_agent

    state = load_state(db)
    _offer_warnings(db, warned.by_reader, night, zone, unnamed, warned)
    problems = _problems(state)
    _observe(problems, night, result)
    if agent := get_corsia_agent(db=db):
        _offer_report(db, agent, problems, night, result, unnamed, warned.unwarned)
    save_state(db, state)


def rewrite_unread_notes(db, reader: str | None = None) -> None:
    """Write again, by the rules as they are now, the cleanup notes not delivered yet: one agent's, or everyone's.

    Called inside the transaction that changes what an agent may be told. Each note keeps its reader
    and covers the same entries. Already materialized input is left alone.
    """
    from infra.corsia_agent import get_corsia_agent

    unread: dict[str, dict[str, set[str]]] = {}
    for told, kind, night in db.execute(
            """DELETE FROM context_change_journal WHERE seq IN (
                   SELECT j.seq FROM threads t JOIN context_change_journal j
                       ON j.object_kind='thread_context' AND j.object_id=t.id AND j.seq>t.last_context_change_seq
                   WHERE (?1 IS NULL OR t.id=?1)
                     AND CASE WHEN json_valid(j.details_json) THEN json_extract(j.details_json,'$.kind') END IN (?2,?3))
               RETURNING object_id,json_extract(details_json,'$.kind'),json_extract(details_json,'$.night')""",
            (reader, LEAVING_KIND, REPORT_KIND)).fetchall():
        unread.setdefault(night, {}).setdefault(kind, set()).add(told)
    if not unread:
        return
    state, agent = load_state(db), get_corsia_agent(db=db)
    problems = _problems(state)
    reports = {night for night, kinds in unread.items() if agent in kinds.get(REPORT_KIND, ())}
    for records in problems.values():
        for record in records.values():
            if record.get("note_night") in reports:
                _forget_note(record)
    for night, kinds in sorted(unread.items()):
        stored = db.execute("SELECT result_json FROM fact_extraction_runs WHERE run_date=?",
                            (night_key(date.fromisoformat(night)),)).fetchone()
        result = json.loads(stored[0])
        warned = find_warnings(db, result.get("leaving", {}), result.get("readers", {}))
        unnamed = counted_only(db, result, warned.by_reader)
        _offer_warnings(db, kinds.get(LEAVING_KIND, ()), night, None, unnamed, warned)
        if agent and night in reports:
            _offer_report(db, agent, problems, night, result, unnamed, warned.unwarned)
    save_state(db, state)


def _offer_warnings(db, readers: Iterable[str], night: str, zone, unnamed: CountedOnly, warned: Warnings) -> None:
    from infra.corsia_agent import corsia_agent_name, get_corsia_agent

    agent, name = get_corsia_agent(db=db), corsia_agent_name(db=db)
    for reader in sorted(readers):
        items = warned.by_reader[reader]
        hidden = unnamed.leaving.get(reader, {})
        unopened = text.ask_about_unopened(reader, _within_reach(db, reader, agent, hidden), name)
        append_thread_context_note(
            db, thread_id=reader,
            summary=text.leaving_note(night, items, zone, hidden, LEAVING_WINDOW.days, unopened),
            details={"kind": LEAVING_KIND, "night": night, REOFFER_UNWRITTEN: True,
                     _COVERS_OTHERS: any(item.agent is not None for item in items)},
        )


def remember_failure(db, night: str, reason: str) -> None:
    """Have the next note to the CORSIA agent tell of a night whose own notes could not be written."""
    state = load_state(db)
    _record_failure(_problems(state), night, reason)
    save_state(db, state)


def _problems(state: dict) -> dict:
    problems = state.setdefault(_PROBLEMS, {})
    for kind in _KINDS:
        problems.setdefault(kind, {})
    return problems


def _record_failure(problems: dict, night: str, reason: str) -> None:
    problems["failures"].setdefault(night, {}).update(last_verified=night, reason=reason)


def _within_reach(db, reader: str, agent: str | None, hidden: Mapping[str, str | None]) -> str | None:
    """The CORSIA agent, or None when a message to it from this reader would be refused or nobody can tell.

    Checked only for a note that would send the reader to it: one that counts files of a project it can name.
    """
    if agent is None or reader == agent or all(project is None for project in hidden.values()):
        return agent
    from tools.delegation_send_context import fetch_send_target, native_send_scope_error

    try:
        sender = dict(db.execute("SELECT * FROM threads WHERE id=?", (reader,)).fetchone())
        target = fetch_send_target(agent, sender["user_id"], sender["project_id"], db=db)
        # The workspace's authority is None while the CORSIA agent can't be sent anything, from any scope.
        if target is None or target["workspace_authority"]["authority_thread_id"] != agent:
            return None
        refused = native_send_scope_error(
            current=sender, target_payload=target, from_thread_id=reader, target_thread_id=agent,
            requested_scope_id=None, backend_bound=True)
    except Exception as error:
        logger.warning("file cleanup note contact: {}", failure_category(error))
        return None
    return None if refused else agent


def _observe(problems: dict, night: str, result: dict) -> None:
    stuck, wanted = set(result.get("stuck", [])), set(result.get("still_wanted", []))
    unread = set(result.get("unchecked_paths", []))
    for kind, seen in (("wanted", wanted), ("stuck", stuck - wanted)):
        for name in set(problems[kind]) - seen:
            path = Path(name)
            checked = result.get("checked_work_areas") and unread.isdisjoint(map(str, (path, *path.parents)))
            if checked or name in stuck:  # Settled, or now of the other kind and told of again as that.
                del problems[kind][name]
        _record_seen(problems[kind], seen, night)
    undeclared = result.get("undeclared")
    if undeclared is not None:
        for name in set(problems["undeclared"]) - set(undeclared):
            del problems["undeclared"][name]
        _record_seen(problems["undeclared"], undeclared, night)
    if result.get("failed_twice"):
        _record_failure(problems, night, result["failure"])


def _record_seen(records: dict, names, night: str) -> None:
    for name in names:
        records.setdefault(name, {})["last_verified"] = night


def _offer_report(db, agent: str, problems: dict, night: str, result: dict, unnamed: CountedOnly,
                  unwarned: int) -> None:
    _reconcile_delivery(db, agent, problems, night)
    stuck, wanted = set(result.get("stuck", [])), set(result.get("still_wanted", []))
    seen = {"wanted": wanted, "stuck": stuck - wanted, "undeclared": set(result.get("undeclared") or ())}
    hidden = {
        "wanted": {name: project for name, project in unnamed.stuck.items() if name in wanted},
        "stuck": {name: project for name, project in unnamed.stuck.items() if name not in wanted},
        "undeclared": unnamed.undeclared,
    }
    counted = dict.fromkeys(_KINDS, 0)
    untold: dict[str, dict[str, str | None]] = {kind: {} for kind in _KINDS}
    for kind, records in problems.items():
        for name, record in records.items():
            # A note written again must not tell of what only a later night found.
            if name > night if kind == "failures" else name not in seen[kind] or name in hidden[kind]:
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
    What a withdrawn leaving note listed was not warned of, so a later night lists it again.
    """
    if previous:
        withdrawn = db.execute(
            "DELETE FROM context_change_journal WHERE object_kind='thread_context' AND object_id=? "
            "AND (json_extract(details_json,'$.kind')=? "
            f"OR (json_extract(details_json,'$.kind')=? AND json_extract(details_json,'$.{_COVERS_OTHERS}'))) "
            "AND seq>(SELECT last_context_change_seq FROM threads WHERE id=?) "
            "RETURNING json_extract(details_json,'$.kind'),json_extract(details_json,'$.night')",
            (previous, REPORT_KIND, LEAVING_KIND, previous),
        ).fetchall()
        withdraw_listings(db, {night for kind, night in withdrawn if kind == LEAVING_KIND})
    state = load_state(db)
    problems = state.get(_PROBLEMS)
    if not problems:
        return
    for records in problems.values():
        for record in records.values():
            _forget_note(record)
    save_state(db, state)


def _forget_note(record: dict) -> None:
    """Have the next report name this again."""
    for field in ("told_to", "note_seq", "note_night"):
        record.pop(field, None)
