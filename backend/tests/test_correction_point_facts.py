"""One triage and one outcome for each point of a correction (``core.correction_point_facts``)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT, record_terminal_outcome, record_triage
from core.correction_point_facts import point_key, record_point_fact
from infra.outcome_events import record_outcome_event, retract_outcome_event
from tests.test_correction_learning import NOW, SUBJECT, THREAD, _db


def _triage(db: sqlite3.Connection, **fields):
    return record_triage(
        db, thread_id=THREAD, subject_key=SUBJECT, proposed_serious=False,
        **{"tier": "note", "new_work": "no", "went_wrong": "It used an old figure.", **fields},
    )


def _outcome(db: sqlite3.Connection, **fields):
    return record_terminal_outcome(db, thread_id=THREAD, subject_key=SUBJECT, **{"outcome": "fixed", **fields})


CALLS = pytest.mark.parametrize(
    ("event", "call", "kind"), [(TRIAGE_EVENT, _triage, "triage"), (OUTCOME_EVENT, _outcome, "outcome")],
)


def _points(db: sqlite3.Connection, event: str) -> list[tuple[str, int | None]]:
    return [
        (row[0], json.loads(row[1]).get("point"))
        for row in db.execute(
            "SELECT dedupe_key,attributes FROM outcome_events WHERE event_name=? ORDER BY dedupe_key", (event,),
        )
    ]


@CALLS
def test_two_points_are_both_kept_and_a_second_fact_for_either_is_refused(event, call, kind) -> None:
    db = _db()
    assert call(db)["point"] == 1  # no point is point 1
    assert call(db, point=2)["point"] == 2

    assert _points(db, event) == [(f"{event}:{SUBJECT}", 1), (f"{event}:{SUBJECT}:point:2", 2)]
    for again in ({}, {"point": 1}, {"point": 2}):
        with pytest.raises(ValueError, match=f"point {again.get('point', 1)} of this correction already has its {kind}"):
            call(db, **again)
    assert len(_points(db, event)) == 2


@CALLS
def test_a_fact_from_before_points_is_point_one(event, call, kind) -> None:
    db = _db()
    older = {"tier": "note", "new_work": "no"} if event == TRIAGE_EVENT else {"outcome": "fixed"}
    record_outcome_event(
        db, dedupe_key=f"{event}:{SUBJECT}", event_name=event, source="agent", provenance="agent_recorded",
        ts=NOW, subject_key=SUBJECT, agent_thread_id=THREAD, attributes=older,
    )

    with pytest.raises(ValueError, match=f"point 1 of this correction already has its {kind}"):
        call(db)
    call(db, point=2)
    assert _points(db, event) == [(f"{event}:{SUBJECT}", None), (f"{event}:{SUBJECT}:point:2", 2)]


@CALLS
def test_a_withdrawn_point_neither_collides_with_another_nor_is_recorded_again(event, call, kind) -> None:
    db = _db()
    call(db, point=2)
    assert retract_outcome_event(db, point_key(event, SUBJECT, 2))

    assert call(db)["point"] == 1
    with pytest.raises(ValueError, match=f"point 2 of this correction already has its {kind}"):
        call(db, point=2)
    assert _points(db, event) == [(f"{event}:{SUBJECT}", 1), (f"{event}:{SUBJECT}:point:2", None)]


def test_an_insert_that_loses_to_another_writer_is_refused_not_reported_as_recorded() -> None:
    db = _db()
    _triage(db)
    with pytest.raises(ValueError, match="point 1 of this correction already has its triage"):
        record_point_fact(
            db, event_name=TRIAGE_EVENT, kind="triage", too_long="", thread_id=THREAD, subject_key=SUBJECT,
            point=1, ts=NOW, attributes={"tier": "note"},
        )


@CALLS
@pytest.mark.parametrize("point", [0, -1, "2", 1.0, True])
def test_a_point_that_is_not_a_number_from_one_is_refused(event, call, kind, point) -> None:
    db = _db()
    with pytest.raises(ValueError, match="point must be a whole number from 1"):
        call(db, point=point)
    assert _points(db, event) == []
