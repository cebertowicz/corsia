"""Corrections and outcomes period by period, from the install's first recorded day (``api.measurement_corrected_trend``)."""
from __future__ import annotations

from datetime import date

import pytest

from api.measurement_corrected_trend import correction_trend, period_list
from core.correction_points_private import LocalOnly
from core.corrections_recording import ClassifierVersion, version_attributes
from core.measurement_scope import resolve_grain, validate_scope
from core.thread_family import delete_thread_family, thread_family_ids
from infra.database import get_db, write_transaction
from registry import models as registry_models
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON
from tests.plan_writer_authorizer import raw_plan_seed

# ``measurement_clock`` makes today Tuesday 2026-09-29: the last completed week starts Monday 2026-09-21.
FIRST, LATER = "2026-09-09T09:00:00Z", "2026-09-22T09:00:00Z"


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch, measurement_clock):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_project(connection, "home")
    seed.add_project(connection, "away")
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "neighbour", project="away")
    try:
        yield connection
    finally:
        connection.close()


def _trend(db, *, project: str = "all", agent: str | None = None, grain: str = "weeks", zone: str = "UTC") -> dict:
    return correction_trend(db, PERSON, validate_scope(db, PERSON, project, agent), resolve_grain(grain, zone))


def _listed(db, start: str, *, grain: str = "weeks", zone: str = "UTC", **page) -> dict:
    return period_list(db, PERSON, validate_scope(db, PERSON, "all", None), date.fromisoformat(start), grain, zone,
                       **{"limit": 200, "offset": 0, "private": LocalOnly(db), **page})


def _outcome(db, name: str, owner: str, at: str) -> None:
    with raw_plan_seed(db):
        db.execute("INSERT OR IGNORE INTO plans (id,owner_kind,owner_id,created_at,updated_at) VALUES (?,'thread',?,?,?)",
                   (f"plan-{owner}", owner, at, at))
        db.execute("INSERT INTO plan_nodes (id,commitment_id,plan_id,order_key,kind,title,acceptance_criteria,state,created_at,updated_at) "
                   "VALUES (?,?,?,1,'task','Write the letter','It is written','accepted',?,?)", (name, name, f"plan-{owner}", at, at))
        db.execute("INSERT INTO plan_node_events (id,node_id,provenance,event,new_state,created_at) VALUES (?,?,'seed','node_accepted','accepted',?)",
                   (f"event-{name}", name, at))


def _judged(db, name: str, version: str, at: str, *, label: str = "not_correction") -> None:
    said = version_attributes(ClassifierVersion("corrections", version, "chat", 0.5, "policy"))
    seed.record_outcome_event(
        db, dedupe_key=f"judged:{name}:{version}", event_name="measurement.correction", source="corsia", provenance="agent_recorded",
        ts=at, subject_key=f"message:{name}", agent_thread_id="agent", attributes={"label": label, **said, "classified_at": at})


def test_it_starts_on_the_installs_first_day_whatever_is_chosen(db):
    seed.message(db, "first", "agent", FIRST)
    seed.message(db, "later", "neighbour", LATER)
    _outcome(db, "good-week", "neighbour", "2026-09-15T09:00:00Z")
    assert seed.counts(db, project="away")["since"].startswith("2026-09-22")

    chosen = _trend(db, project="away", agent="neighbour")
    assert chosen["since"] == "2026-09-09" == _trend(db)["since"] == _trend(db, project="home")["since"]
    # The week before the neighbour's own first correction is drawn, with the outcome it had.
    assert chosen["periods"] == [
        {"start": "2026-09-09", "end": "2026-09-13", "corrections": 0, "rows": 0, "outcomes": 0},
        {"start": "2026-09-14", "end": "2026-09-20", "corrections": 0, "rows": 0, "outcomes": 1},
        {"start": "2026-09-21", "end": "2026-09-27", "corrections": 1, "rows": 1, "outcomes": 0},
    ]


@pytest.mark.parametrize("kind", ["message", "chat_comment", "decision_answer"])
def test_deleting_the_first_chat_does_not_move_the_day(db, kind):
    getattr(seed, kind)(db, "first", "agent", FIRST)
    seed.message(db, "later", "neighbour", LATER)
    db.commit()
    with write_transaction(db, scope="test"):
        delete_thread_family(db, thread_family_ids(db, "agent"))
    assert seed.counts(db)["since"].startswith("2026-09-22")
    assert _trend(db)["since"] == "2026-09-09"


def test_losing_the_first_document_does_not_move_the_day(db, tmp_path):
    letter = seed.document(db, "neighbour", tmp_path / "letter.md")
    seed.doc_comment(db, "first", "agent", letter, FIRST)
    seed.message(db, "later", "neighbour", LATER)
    registry_models.retire(letter, tombstone=True, cause="file_gone", db=db)
    assert seed.counts(db)["since"].startswith("2026-09-22")
    assert _trend(db)["since"] == "2026-09-09"


def test_before_any_agent_was_asked_there_is_nothing(db):
    seed.message(db, "unasked", "agent", FIRST, asked=False)
    _judged(db, "unasked", "v1", FIRST)
    _judged(db, "unasked", "v2", LATER)
    assert _trend(db) == {"since": None, "periods": [], "pending": None, "breaks": []}


def test_a_first_week_still_running_is_pending(db):
    seed.message(db, "m1", "agent", "2026-09-28T09:00:00Z")
    weekly, daily = _trend(db), _trend(db, grain="days")
    assert (weekly["periods"], weekly["pending"]) == ([], {"start": "2026-09-28", "end": "2026-10-04"})
    assert daily["periods"] == [{"start": "2026-09-28", "end": "2026-09-28", "corrections": 1, "rows": 1, "outcomes": 0}]
    assert daily["pending"] is None


def test_a_correction_counts_once_and_its_rows_are_the_rows_its_period_opens(db):
    seed.message(db, "waiting", "agent", "2026-09-21T00:00:00Z")
    twice = seed.message(db, "twice", "agent", "2026-09-24T09:00:00Z")
    seed.sort(db, twice, 1)
    seed.sort(db, twice, 2, tier="note")
    seed.sort(db, seed.message(db, "aside", "neighbour", "2026-09-27T23:59:00Z"), tier="not_correction")
    seed.message(db, "today", "agent", "2026-09-29T09:00:00Z")

    (week,) = _trend(db)["periods"]
    assert (week["corrections"], week["rows"]) == (3, 4)
    listed = _listed(db, week["start"])
    assert [(item["subject_key"], item["point"], item["bucket"]) for item in listed["items"]] == [
        ("message:aside", 1, "set_aside"), ("message:twice", 1, "sorted"), ("message:twice", 2, "sorted"), ("message:waiting", None, "waiting")]
    assert listed["next_offset"] is None
    page = _listed(db, week["start"], limit=3)
    assert (len(page["items"]), page["next_offset"]) == (3, 3)
    assert len(_listed(db, week["start"], limit=3, offset=3)["items"]) == 1


def test_a_period_is_cut_on_the_viewers_days(db):
    seed.message(db, "first", "agent", FIRST)
    # Monday 02:00 in London's clock is still Sunday in Los Angeles.
    seed.message(db, "m1", "agent", "2026-09-21T02:00:00Z")
    _outcome(db, "o1", "agent", "2026-09-21T02:00:00Z")

    def held(zone: str) -> dict[str, tuple[int, int]]:
        return {period["start"]: (period["rows"], period["outcomes"]) for period in _trend(db, zone=zone)["periods"]}

    assert held("UTC") == {"2026-09-09": (1, 0), "2026-09-14": (0, 0), "2026-09-21": (1, 1)}
    assert held("America/Los_Angeles") == {"2026-09-09": (1, 0), "2026-09-14": (1, 1), "2026-09-21": (0, 0)}
    for zone in ("UTC", "America/Los_Angeles"):
        assert {start: len(_listed(db, start, zone=zone)["items"]) for start in held(zone)} == {
            start: rows for start, (rows, _outcomes) in held(zone).items()}


def test_the_first_period_holds_only_what_came_on_or_after_the_first_day(db):
    seed.message(db, "sent-before", "agent", "2026-09-08T23:50:00Z")
    db.execute("UPDATE context_change_journal SET created_at='2026-09-09T00:05:00Z'")
    _outcome(db, "day-before", "agent", "2026-09-08T12:00:00Z")
    _outcome(db, "on-the-day", "agent", "2026-09-09T12:00:00Z")

    trend = _trend(db)
    assert trend["since"] == "2026-09-09"
    assert trend["periods"][0] == {"start": "2026-09-09", "end": "2026-09-13", "corrections": 0, "rows": 0, "outcomes": 1}
    # It is counted, and in no period.
    assert seed.counts(db)["waiting"] == 1
    assert sum(period["corrections"] for period in trend["periods"]) == 0
    assert _listed(db, "2026-09-09")["items"] == []


def test_only_the_pages_own_range_is_drawn(db):
    seed.message(db, "first", "agent", "2026-01-05T09:00:00Z")
    weekly, daily = _trend(db), _trend(db, grain="days")
    assert (len(weekly["periods"]), weekly["periods"][0]["start"], weekly["periods"][-1]["end"]) == (12, "2026-07-06", "2026-09-27")
    assert (len(daily["periods"]), daily["periods"][0]["start"], daily["periods"][-1]["end"]) == (14, "2026-09-15", "2026-09-28")
    assert weekly["since"] == "2026-01-05"


def test_a_break_is_the_day_a_later_version_first_judged_anything(db):
    seed.message(db, "first", "agent", FIRST)
    _judged(db, "first", "v1", FIRST)
    assert _trend(db)["breaks"] == []
    for name, version, at in (("a", "v1", "2026-09-20T09:00:00Z"), ("b", "v2", "2026-09-23T02:00:00Z"), ("c", "v2", "2026-09-24T09:00:00Z")):
        _judged(db, name, version, at)
    assert _trend(db)["breaks"] == [{"on": "2026-09-23"}] == _trend(db, project="away", agent="neighbour")["breaks"]
    assert _trend(db, zone="America/Los_Angeles")["breaks"] == [{"on": "2026-09-22"}]
    # A correction recorded without a classifier is no version of one.
    seed.message(db, "by-hand", "agent", "2026-09-25T09:00:00Z")
    assert len(_trend(db)["breaks"]) == 1


@pytest.mark.parametrize("start", ["9999-12-31", "0001-01-01", "2026-09-30"])
@pytest.mark.parametrize("grain", ["days", "weeks"])
@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Honolulu"])
def test_a_period_nothing_can_be_in_is_empty(db, start, grain, zone):
    empty = {"items": [], "next_offset": None}
    assert _listed(db, start, grain=grain, zone=zone) == empty
    seed.message(db, "first", "agent", FIRST)
    assert _listed(db, start, grain=grain, zone=zone) == empty
