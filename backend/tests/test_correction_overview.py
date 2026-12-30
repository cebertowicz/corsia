"""The sorted points in groups, and that each group opens exactly the rows it counts (``core.correction_overview``)."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.correction_overview import correction_overview, group_list
from core.correction_points_private import LocalOnly
from core.measurement_scope import resolve_grain, validate_scope
from infra.database import get_db
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON

# ``measurement_clock`` makes today Tuesday 2026-09-29.
LONG_AGO, RECENT = "2026-07-01T09:00:00Z", "2026-09-20T09:00:00Z"


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch, measurement_clock):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_project(connection, "home")
    seed.add_project(connection, "sealed", local_only=True)
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "sealed-agent", project="sealed")
    for chat, project in (("chat", "home"), ("sealed-chat", "sealed"), ("sealed-chat-2", "sealed")):
        seed.add_thread(connection, chat, project=project)
        connection.execute("UPDATE threads SET agent_enabled=0,agent_status=NULL,agent_responsibility=NULL WHERE id=?", (chat,))
    try:
        yield connection
    finally:
        connection.close()


def _overview(db, *, project: str = "all", agent: str | None = None, grain: str = "weeks", zone: str = "UTC") -> dict:
    return correction_overview(db, PERSON, validate_scope(db, PERSON, project, agent), resolve_grain(grain, zone))


def _rows(db, breakdown: str, group: str, *, known: tuple[str, ...] = (), limit: int = 200, offset: int = 0) -> dict:
    return group_list(db, PERSON, validate_scope(db, PERSON, "all", None), breakdown, group, frozenset(known),
                      limit=limit, offset=offset, private=LocalOnly(db))


def _point(db, name: str, thread: str, at: str = RECENT, *, tier: str = "miss", cause: str | None = None, ending: str | None = None) -> str:
    subject = seed.message(db, name, thread, at)
    seed._record(db, seed.TRIAGE_EVENT, subject, 1, {
        "tier": tier, "point": 1, "went_wrong": seed.WRONG, "about": [], **({"cause": cause} if cause else {})})
    if ending:
        seed.close(db, subject, outcome=ending)
    return subject


def _tally(entries: list[dict]) -> dict[str, int]:
    return {entry["key"]: entry["count"] for entry in entries}


@pytest.fixture
def mixed(db):
    """One of everything: every part, a miss with no cause, a point with no ending, private rows and values from a later version."""
    _point(db, "m1", "agent", cause="rule_gap", ending="fixed")
    _point(db, "m2", "agent", tier="serious", cause="rule_gap")
    _point(db, "m3", "chat", ending="lesson")
    _point(db, "m4", "chat", tier="note", ending="fixed")
    _point(db, "m5", "agent", tier="instruction")
    _point(db, "m6", "sealed-agent", cause="wrong_rule", ending="workflow")
    _point(db, "m7", "sealed-chat", cause="process_gap", ending="dropped")
    _point(db, "m8", "sealed-chat-2", tier="note")
    _point(db, "m9", "agent", tier="not_correction")
    for name, field, value in (("m1", "cause", "later_cause"), ("m4", "outcome", "later_ending")):
        event = seed.TRIAGE_EVENT if field == "cause" else seed.OUTCOME_EVENT
        db.execute(f"UPDATE outcome_events SET attributes=json_set(attributes,'$.{field}',?) WHERE event_name=? AND subject_key=?",
                   (value, event, f"message:{name}"))
    return db


def test_a_local_only_chats_name_is_never_in_the_reply(db):
    _point(db, "m1", "sealed-chat", cause="wrong_rule", ending="fixed")
    _point(db, "m2", "sealed-chat-2", tier="note")
    _point(db, "m3", "sealed-agent")

    reply = _overview(db)
    assert "sealed-chat" not in json.dumps(reply)
    assert {entry["key"]: (entry["name"], entry["count"]) for entry in reply["groups"]["agent"]} == {
        "local_chats": (None, 2), "sealed-agent": ("sealed-agent title", 1)}


def test_a_chat_with_one_row_that_shows_its_name_keeps_its_own_entry(db, tmp_path):
    letter = seed.document(db, "chat", tmp_path / "projects" / "sealed" / "letter.md")
    seed.sort(db, seed.doc_comment(db, "d1", "chat", letter, RECENT))
    assert [entry["key"] for entry in _overview(db)["groups"]["agent"]] == ["local_chats"]

    _point(db, "m1", "chat")
    (entry,) = _overview(db)["groups"]["agent"]
    assert (entry["key"], entry["name"], entry["count"]) == ("chat", "chat title", 2)


def test_every_group_adds_up_and_a_private_point_is_in_no_cause_or_ending(mixed):
    reply = _overview(mixed)
    groups = reply["groups"]
    assert (groups["missed"], groups["detail"], groups["local"]) == (3, 2, 3)
    assert groups["missed"] + groups["detail"] + groups["local"] == reply["sorted_points"] == 8
    assert _tally(groups["cause"]) == {"later_cause": 1, "rule_gap": 1, "none": 1}
    assert _tally(groups["ended"]) == {"fixed": 1, "lesson": 1, "later_ending": 1, "none": 2}
    assert _tally(groups["agent"]) == {"agent": 3, "chat": 2, "sealed-agent": 1, "local_chats": 2}


def test_each_group_opens_as_many_rows_as_it_counts(mixed):
    groups = _overview(mixed)["groups"]
    opened = {
        (breakdown, entry["key"]): entry["count"] for breakdown in ("cause", "ended", "agent") for entry in groups[breakdown]
    } | {("cause", "miss"): groups["missed"], ("cause", "detail"): groups["detail"],
         ("cause", "local"): groups["local"], ("ended", "local"): groups["local"]}
    assert {asked: len(_rows(mixed, *asked)["items"]) for asked in opened} == opened


def test_values_the_screen_has_no_words_for_open_together(mixed):
    assert [item["subject_key"] for item in _rows(mixed, "cause", "other", known=("rule_gap", "none"))["items"]] == ["message:m1"]
    assert [item["subject_key"] for item in _rows(mixed, "ended", "other", known=("fixed", "lesson", "none"))["items"]] == ["message:m4"]
    assert _rows(mixed, "agent", "other", known=("agent",))["items"] == []


def test_a_groups_private_rows_withhold_what_the_list_withholds(mixed):
    text = json.dumps(_rows(mixed, "agent", "local_chats"))
    assert "title" not in text and seed.WRONG not in text and "process_gap" not in text
    assert all(item["private"] and item["agent_name"] is None for item in _rows(mixed, "agent", "local_chats")["items"])


def test_a_groups_pages_are_full_and_end(db):
    for number in range(5):
        _point(db, f"m{number}", "agent" if number % 2 else "sealed-agent", f"2026-09-2{number}T09:00:00Z")
        _point(db, f"n{number}", "agent", f"2026-09-1{number}T09:00:00Z")
    pages, offset = [], 0
    while offset is not None:
        page = _rows(db, "cause", "miss", limit=3, offset=offset)
        pages.append([item["subject_key"].removeprefix("message:") for item in page["items"]])
        offset = page["next_offset"]
    assert pages == [["m3", "m1", "n4"], ["n3", "n2", "n1"], ["n0"]]


def test_the_chosen_project_and_agent_narrow_every_count(mixed):
    assert _tally(_overview(mixed, project="home")["groups"]["agent"]) == {"agent": 3, "chat": 2}
    chosen = _overview(mixed, project="sealed", agent="sealed-agent")
    assert (chosen["sorted_points"], chosen["groups"]["local"], chosen["groups"]["cause"]) == (1, 1, [])


def _recent(db, **asked) -> dict:
    groups = _overview(db, **asked)["groups"]
    return {name: groups.get(f"{name}_recent") for name in ("missed", "detail", "local")}


def test_a_recent_count_stands_beside_every_count_and_adds_up_the_same_way(mixed):
    _point(mixed, "old-1", "agent", LONG_AGO, cause="rule_gap", ending="fixed")
    _point(mixed, "old-2", "sealed-chat", LONG_AGO)
    groups = _overview(mixed)["groups"]
    assert (groups["missed"], groups["missed_recent"], groups["local"], groups["local_recent"]) == (4, 3, 4, 3)
    for breakdown, whole in (("cause", ("missed",)), ("ended", ("missed", "detail")), ("agent", ("missed", "detail", "local"))):
        assert sum(entry["recent"] for entry in groups[breakdown]) == sum(groups[f"{part}_recent"] for part in whole)
        assert all(0 <= entry["recent"] <= entry["count"] for entry in groups[breakdown])


@pytest.mark.parametrize(("grain", "zone", "first"), [
    ("days", "UTC", "2026-09-23T00:00"), ("weeks", "UTC", "2026-09-02T00:00"),
    # The viewer's midnight, not the server's.
    ("days", "America/Los_Angeles", "2026-09-23T07:00"), ("weeks", "Asia/Tokyo", "2026-09-01T15:00"),
])
def test_recent_is_the_last_7_or_28_of_the_viewers_days(db, grain, zone, first):
    from datetime import datetime, timedelta

    edge = datetime.fromisoformat(first + "+00:00")
    _point(db, "old", "agent", LONG_AGO)
    _point(db, "just-before", "agent", (edge - timedelta(minutes=1)).isoformat())
    assert _recent(db, grain=grain, zone=zone)["missed"] == 0
    _point(db, "on-it", "agent", edge.isoformat())
    assert _recent(db, grain=grain, zone=zone)["missed"] == 1


def test_no_recent_count_is_sent_while_every_correction_is_recent(db):
    _point(db, "m1", "agent", RECENT)
    groups = _overview(db)["groups"]
    assert "recent" not in json.dumps(groups) and groups["missed"] == 1

    _point(db, "old", "chat", LONG_AGO)
    assert _recent(db)["missed"] == 1
    # The day that decides is the chosen agent's own.
    assert "recent" not in json.dumps(_overview(db, project="home", agent="agent")["groups"])


def test_nothing_recorded_yet_is_all_zero(db):
    reply = _overview(db)
    assert reply["since"] is None
    assert reply["groups"] == {"missed": 0, "detail": 0, "local": 0, "cause": [], "ended": [], "agent": []}


@pytest.mark.asyncio
async def test_a_point_sorted_while_the_reply_is_built_is_in_all_of_it_or_none(db, monkeypatch):
    from api.measurement_corrected_mistakes import _scoped
    from core import correction_overview as module

    _point(db, "m1", "agent", cause="rule_gap")
    db.commit()
    count = module.correction_counts

    def sorted_meanwhile(*args):
        counted = count(*args)

        def sort_another() -> None:
            other = get_db()
            _point(other, "m2", "agent", cause="rule_gap")
            other.commit()

        with ThreadPoolExecutor(1) as pool:
            pool.submit(sort_another).result()
        return counted

    monkeypatch.setattr(module, "correction_counts", sorted_meanwhile)
    reply = await _scoped(correction_overview, "all", "none", {"id": PERSON}, resolve_grain("weeks", "UTC"))
    groups = reply["groups"]
    assert groups["missed"] + groups["detail"] + groups["local"] == reply["sorted_points"] == 1
    monkeypatch.setattr(module, "correction_counts", count)
    assert _overview(db)["sorted_points"] == 2


def test_more_chats_take_no_more_reads(db):
    def reads() -> int:
        said: list[str] = []
        db.set_trace_callback(said.append)
        _overview(db)
        _rows(db, "agent", "agent")
        db.set_trace_callback(None)
        return len(said)

    _point(db, "m1", "agent")
    few = reads()
    for number in range(12):
        seed.add_thread(db, f"more-{number}", project="home")
        _point(db, f"n{number}", f"more-{number}")
    assert reads() == few
