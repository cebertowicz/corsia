"""The Later pile: where each of the person's asks sits in Activity, Today or Later.

Rules are checked on a frozen clock; the writer and the Activity read are checked together on the
real store (raise tools -> ``ask_places`` -> ``GET /api/attention/queue?view=activity``), with no
mock of either side.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plans import ask_place, service
from plans import ask_place_rules as rules
from infra.schema import SCHEMA_SQL
from plans.boundary import PlanActor, mutate
from tests.test_ask_pile_journeys import _asked, _withdraw

AGENT = PlanActor("owner", "user", "project")


@pytest.fixture
def db():
    """The journeys seed, shareable with the test client's portal thread."""
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(SCHEMA_SQL)
    connection.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('project','Project','t','t')")
    connection.execute(
        """INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at)
           VALUES ('owner','user','project','Owner','test/model','t','t')"""
    )
    connection.commit()
    yield connection
    connection.close()
UTC = ZoneInfo("UTC")
LA = ZoneInfo("America/Los_Angeles")
TOKYO = ZoneInfo("Asia/Tokyo")


def D(day: int, month: int = 12, year: int = 2026) -> date:
    return date(year, month, day)


def at(day: int, hour: int = 12, month: int = 12, year: int = 2026) -> str:
    """An instant on that day in UTC (the zone the rule cases run in)."""
    return datetime(year, month, day, hour, tzinfo=timezone.utc).isoformat()


def walk(row: dict, days, **views) -> list[tuple[str, str | None, str | None]]:
    out = []
    for day in days:
        placed = rules.place_ask(row, day, UTC, **views)
        out.append((placed.place, placed.by, placed.reason))
    return out


# --- rules, frozen clock --------------------------------------------------------------------


def test_case_a_his_day_then_spent_then_the_asker_date_arrives():
    row = dict(asker_due="2026-12-25", asker_set_at=at(18), person_place="later",
               person_until="2026-12-19", person_set_at=at(18))
    places = [p for p, *_ in walk(row, [D(d) for d in range(18, 27)])]
    assert places == ["later", "today", "today", "today", "today", "today", "today", "today", "today"]
    assert rules.place_ask(row, D(25), UTC).reason == "due"
    assert rules.place_ask(row, D(26), UTC).overdue_days == 1


def test_case_b_a_pull_up_outlasts_his_spent_day_until_the_date():
    row = dict(asker_due="2026-12-28", asker_set_at=at(10), lead_place="today", lead_set_at=at(18),
               person_place="later", person_until="2026-12-21", person_set_at=at(19))
    assert walk(row, [D(19), D(20)]) == [("later", "person", "until")] * 2
    assert walk(row, [D(21)]) == [("today", "person", "back_today")]
    assert walk(row, [D(22), D(27)]) == [("today", "lead", "pulled_up")] * 2
    assert walk(row, [D(28)]) == [("today", "asker", "due")]


def test_case_c_an_agent_later_stops_counting_once_his_day_is_spent():
    row = dict(person_place="later", person_until="2026-12-20", person_set_at=at(18))
    agent = rules.AgentLater(agent="Builder")
    assert [p for p, *_ in walk(row, [D(18), D(19), D(20), D(21)], agent=agent)] == [
        "later", "later", "today", "today"]


def test_case_d_an_asker_date_newer_than_his_day_counts():
    row = dict(asker_due="2026-12-30", asker_set_at=at(21), person_place="later",
               person_until="2026-12-19", person_set_at=at(18))
    assert walk(row, [D(21), D(29)]) == [("later", "asker", "due")] * 2
    assert walk(row, [D(30)]) == [("today", "asker", "due")]


def test_case_e_a_lead_later_newer_than_his_day_counts_only_while_current():
    row = dict(asker_due="2026-12-31", asker_set_at=at(18), lead_place="later", lead_set_at=at(22),
               person_place="later", person_until="2026-12-19", person_set_at=at(18))
    current = rules.LeadView(current=True, marker_same=True)
    assert walk(row, [D(22), D(23)], lead=current) == [("later", "lead", "set_aside")] * 2
    stale = rules.LeadView(current=True, marker_same=False)
    assert walk(row, [D(22)], lead=stale) == [("today", None, None)]


def test_case_u_set_aside_on_the_due_day_holds_and_undo_restores_today():
    before = dict(asker_due="2026-12-20", asker_set_at=at(15), person_place="later", person_set_at=at(16))
    assert rules.place_ask(before, D(20), UTC).place == "today"
    after = dict(before, person_set_at=at(20, 10))
    assert rules.place_ask(after, D(20), UTC).place == "later"
    assert rules.place_ask(before, D(20), UTC).place == "today"


def test_case_p_a_pull_up_yields_to_a_newer_asker_date_only():
    row = dict(asker_due="2026-12-30", asker_set_at=at(18), lead_place="today", lead_set_at=at(20))
    assert rules.place_ask(row, D(21), UTC).by == "lead"
    redated = dict(row, asker_due="2027-01-15", asker_set_at=at(31))
    assert (rules.place_ask(redated, D(31), UTC).place, rules.place_ask(redated, D(31), UTC).by) == ("later", "asker")
    assert rules.place_ask(dict(row), D(22), UTC).by == "lead"  # a re-raise with no date keeps it
    again = dict(redated, lead_set_at=at(2, month=1, year=2027))
    assert rules.place_ask(again, D(2, 1, 2027), UTC).place == "today"


@pytest.mark.parametrize(("zone", "before", "after"), [
    ("America/Los_Angeles", "2026-12-20T07:59:00+00:00", "2026-12-20T08:01:00+00:00"),
    ("Asia/Tokyo", "2026-12-19T14:59:00+00:00", "2026-12-19T15:01:00+00:00"),
])
def test_the_day_turns_at_midnight_in_the_persons_zone(db, zone, before, after):
    db.execute("INSERT INTO person_settings (user_id,time_zone,updated_at) VALUES ('user',?,'t')", (zone,))
    row = dict(asker_due="2026-12-20", asker_set_at=at(10))
    today, tz, name = ask_place.person_today(db, "user", datetime.fromisoformat(before))
    assert (name, today, rules.place_ask(row, today, tz).place) == (zone, D(19), "later")
    today, tz, _ = ask_place.person_today(db, "user", datetime.fromisoformat(after))
    assert (today, rules.place_ask(row, today, tz).place) == (D(20), "today")
    assert rules.day_start("2026-12-20", ZoneInfo(zone)).isoformat() == (
        "2026-12-20T08:00:00+00:00" if zone == "America/Los_Angeles" else "2026-12-19T15:00:00+00:00")


def test_next_change_is_the_first_day_any_section_or_count_moves():
    rows = [dict(person_place="later", person_until="2026-12-23"), dict(asker_due="2026-12-21")]
    assert rules.next_change_day(rows, D(19)) == D(21)
    assert rules.next_change_day([dict(asker_due="2026-12-18")], D(19)) == D(20)  # overdue count moves on
    assert rules.next_change_day([], D(19)) is None


def test_later_lists_every_dated_row_by_date_then_the_rest_in_list_order():
    from plans.ask_place_read import _section_order

    def row(key, place, reason=None):
        return {"key": key, "place": place, "place_reason": reason}

    rows = [
        row("undated", "later", {"by": "person", "reason": "set_aside"}),
        row("today", "today"),
        row("his-day", "later", {"by": "person", "reason": "until", "date": "2026-12-28"}),
        row("agent", "later", {"by": "agent", "reason": "agent_later", "note": "Ecosystem"}),
        row("asker", "later", {"by": "asker", "reason": "due", "date": "2026-12-22"}),
    ]
    assert [r["key"] for r in sorted(rows, key=_section_order)] == ["today", "asker", "his-day", "undated", "agent"]


# --- the raise result's line (T2) -----------------------------------------------------------


@pytest.mark.parametrize(("row", "line"), [
    ({}, "The person sees it in Today."),
    (dict(asker_due="2026-12-20", asker_set_at=at(18)),
     "It waits in the person's Later until 2026-12-20, then moves to Today."),
    (dict(asker_due="2026-12-15", asker_set_at=at(18)), "2026-12-15 has passed, so it shows in Today as 4 days overdue."),
    (dict(asker_due="2026-12-30", asker_set_at=at(19), person_place="later", person_until="2026-12-22",
          person_set_at=at(18)),
     "The person put this in Later until 2026-12-22 themselves. It comes back to Today on that day, "
     "and your date shows on it."),
    (dict(asker_due="2026-12-30", asker_set_at=at(19, 13), person_place="later", person_until="2026-12-19",
          person_set_at=at(17)),
     "The person asked to see this today, so it stays in their Today until tomorrow. "
     "From 2026-12-20 it waits in their Later until 2026-12-30, then moves to Today."),
    (dict(asker_due="2026-12-20", asker_set_at=at(19, 13), person_place="later", person_until="2026-12-19",
          person_set_at=at(17)),
     "The person asked to see this today, so it stays in their Today; your date shows on it."),
    (dict(asker_due="2026-12-30", asker_set_at=at(19), person_place="today", person_set_at=at(18)),
     "The person put this in Today themselves; your date is kept and shows on it."),
])
def test_the_raise_line_says_where_the_rules_put_the_ask(row, line):
    assert rules.raise_line(row, D(19), UTC) == line


# --- writer and read, composed --------------------------------------------------------------


class _DbProxy:
    def __init__(self, connection):
        self._connection = connection

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def close(self):
        return None


async def _immediate(callable_):
    return callable_()


@pytest.fixture
def person(db):
    db.execute("INSERT INTO users (id, password_hash, created_at, password_changed_at) VALUES ('user','x','t','t')")
    db.execute("INSERT INTO person_settings (user_id,time_zone,updated_at) VALUES ('user','UTC','t')")
    db.commit()
    return "user"


def _client(db, monkeypatch, token_kind: str = "session") -> TestClient:
    from api import activity_places, attention as api_attention
    from infra import auth

    for module in (activity_places, api_attention):
        monkeypatch.setattr(module, "get_db", lambda: _DbProxy(db))
        monkeypatch.setattr(module, "run_in_db", _immediate)
    monkeypatch.setattr(api_attention, "run_read", _immediate)
    monkeypatch.setattr(ask_place, "notify", lambda *_a, **_k: None)
    app = FastAPI()
    app.include_router(api_attention.router)
    app.include_router(activity_places.router)
    app.dependency_overrides[auth.require_user] = lambda: {"id": "user", "token_kind": token_kind}
    app.dependency_overrides[api_attention.require_user] = lambda: {"id": "user", "token_kind": token_kind}
    return TestClient(app)


def _activity(client) -> dict:
    response = client.get("/api/attention/queue?view=activity")
    assert response.status_code == 200, response.text
    return response.json()


def _row(read: dict, key: str) -> dict:
    return next(item for item in read["items"] if item["key"] == key)


def _add_user_task(db, plan_id: str, **extra) -> dict:
    result = mutate(plan_id, "add", {
        "title": "Sign the form", "acceptance_criteria": "Signed", "size": "XS", "assignee": "user", "intent": "Open the account",
        "description": "Sign it at the bank. Already tried: asking for an e-signature.", **extra,
    }, actor=AGENT, provenance="test.later_pile", mutation_id=uuid.uuid4().hex, db=db)
    return result.result


def test_an_asker_date_puts_a_task_in_later_and_the_person_moves_it(db, person, monkeypatch):
    plan = service.ensure_plan("thread", "owner", db=db)
    result = _add_user_task(db, plan.id, due="2099-01-05")
    assert result["placement"] == "It waits in the person's Later until 2099-01-05, then moves to Today."
    key = f"task:{result['node']['id']}"
    client = _client(db, monkeypatch)

    read = _activity(client)
    row = _row(read, key)
    assert (row["place"], row["place_reason"]) == ("later", {"by": "asker", "reason": "due", "date": "2099-01-05"})
    assert (read["today_count"], read["later_count"], read["time_zone"]) == (0, 1, "UTC")
    assert read["next_change_at"] == "2099-01-05T00:00:00+00:00"
    assert "server_now" in read

    moved = client.post("/api/attention/places", json={"key": key, "place": "today"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["replaced"] == {"person_place": None, "person_until": None, "person_set_at": None}
    assert _row(_activity(client), key)["place"] == "today"
    assert _activity(client)["today_count"] == 1

    undone = client.post("/api/attention/places/restore", json={"key": key, "side": moved.json()["replaced"]})
    assert undone.status_code == 200, undone.text
    assert _row(_activity(client), key)["place"] == "later"

    service.transition_node(result["node"]["id"], "active", actor_id="owner", provenance="t", db=db)
    service.transition_node(result["node"]["id"], "closed", actor_id="owner", provenance="t", db=db)
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    [exit_event] = db.execute("SELECT attributes FROM outcome_events WHERE event_name='activity.ask.left'").fetchall()
    attributes = json.loads(exit_event[0])
    assert (attributes["asker_due"], attributes["how"], attributes["by"]) == ("2099-01-05", "withdrawn", "agent")
    assert client.post("/api/attention/places", json={"key": key, "place": "later"}).status_code == 409


def test_due_is_refused_where_it_puts_no_ask_on_the_person(db, person):
    plan = service.ensure_plan("thread", "owner", db=db)
    with pytest.raises(service.PlanInputError, match="applies only when you put an ask on the person"):
        mutate(plan.id, "add", {"title": "Build", "acceptance_criteria": "Built", "size": "S", "due": "2099-01-05"},
               actor=AGENT, provenance="test", mutation_id=uuid.uuid4().hex, db=db)
    with pytest.raises(service.PlanInputError, match="calendar day"):
        _add_user_task(db, plan.id, due="next friday")


def test_an_edit_that_names_only_the_date_moves_the_ask_not_the_task(db, person):
    plan = service.ensure_plan("thread", "owner", db=db)
    node = _add_user_task(db, plan.id)["node"]
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    revision = service._node_row(db, node["id"])["revision"]
    result = mutate(plan.id, "edit", {"node_id": node["id"], "expected_revision": revision, "due": "2099-02-01"},
                    actor=AGENT, provenance="test", mutation_id=uuid.uuid4().hex, db=db).result
    assert result["placement"].startswith("It waits in the person's Later until 2099-02-01")
    assert service._node_row(db, node["id"])["revision"] == revision
    cleared = mutate(plan.id, "edit", {"node_id": node["id"], "expected_revision": revision, "clear_due": True},
                     actor=AGENT, provenance="test", mutation_id=uuid.uuid4().hex, db=db).result
    assert cleared["placement"] == "The person sees it in Today."
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    placed = db.execute("SELECT COUNT(*) FROM outcome_events WHERE event_name='activity.ask.placed'").fetchone()[0]
    from plans.errors import RevisionConflict

    with pytest.raises(RevisionConflict):  # a stale revision refuses even with no node write
        mutate(plan.id, "edit", {"node_id": node["id"], "expected_revision": revision - 1, "due": "2099-03-01"},
               actor=AGENT, provenance="test", mutation_id=uuid.uuid4().hex, db=db)
    assert service._node_row(db, node["id"])["revision"] == revision
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM outcome_events WHERE event_name='activity.ask.placed'").fetchone()[0] == placed


def test_repeating_the_same_date_changes_nothing(db, person):
    plan = service.ensure_plan("thread", "owner", db=db)
    node = _add_user_task(db, plan.id, due="2020-01-05")["node"]
    key = f"task:{node['id']}"
    ask_place.person_move(db, "user", key, "later")  # he sets the overdue ask aside after its day
    placed = "SELECT COUNT(*) FROM outcome_events WHERE event_name='activity.ask.placed'"
    events_before = db.execute(placed).fetchone()[0]
    revision = service._node_row(db, node["id"])["revision"]
    result = mutate(plan.id, "edit", {"node_id": node["id"], "expected_revision": revision, "due": "2020-01-05"},
                    actor=AGENT, provenance="test", mutation_id=uuid.uuid4().hex, db=db).result
    assert result["placement"].startswith("The person set this aside in their Later themselves")
    assert db.execute(placed).fetchone()[0] == events_before


def test_a_document_ask_takes_its_date_from_block_node(db, person, monkeypatch):
    from tests.test_ask_pile_journeys import _document, _plan_op

    plan = service.ensure_plan("thread", "owner", db=db)
    node = service.add_node(plan.id, kind="task", title="Review", acceptance_criteria="Reviewed", db=db)
    artifact_id = _document(db, "proposal.md")
    result = _plan_op(db, plan.id, "block_node", {
        "node_id": node.id, "reason_key": "review", "reason": "Review it", "owner_kind": "user",
        "ask_artifact_id": artifact_id, "due": "2099-03-01",
    }).result
    assert result["placement"] == "It waits in the person's Later until 2099-03-01, then moves to Today."
    row = db.execute("SELECT * FROM ask_places WHERE ask_key=?", (f"review:{artifact_id}",)).fetchone()
    assert row["asker_due"] == "2099-03-01" and row["ask_instance"]


def test_the_person_alone_sets_the_zone(db, person, monkeypatch):
    client = _client(db, monkeypatch)
    pushed: list = []
    monkeypatch.setattr(ask_place, "notify", lambda *a, **_k: pushed.append(a))
    assert _activity(client)["time_zone"] == "UTC"
    response = client.put("/api/me/time-zone", json={"time_zone": "America/Los_Angeles"})
    assert response.status_code == 200, response.text
    assert pushed == []  # no re-read pushed to his other devices
    assert db.execute("SELECT time_zone FROM person_settings WHERE user_id='user'").fetchone()[0] == "America/Los_Angeles"
    assert _activity(client)["time_zone"] == "America/Los_Angeles"
    assert client.put("/api/me/time-zone", json={"time_zone": "Mars/Base"}).status_code == 422

    agent = _client(db, monkeypatch, token_kind="delegate")
    assert agent.put("/api/me/time-zone", json={"time_zone": "Asia/Tokyo"}).status_code == 403
    assert agent.post("/api/attention/places", json={"key": "task:x", "place": "later"}).status_code == 403


def _draft_decision(db, plan_id: str, source_id: str, **extra) -> dict:
    from plans import decisions

    return decisions.draft(
        plan_id, source_node_id=source_id, mutation_id=uuid.uuid4().hex, actor=AGENT, provenance="test", db=db,
        title="Which bank?", context="We need an account.", tradeoff="Fees against branches.",
        options=[{"id": "A", "label": "Local"}, {"id": "B", "label": "Online"}], recommendation="A",
        rationale="Branch nearby.", other_enabled=True, **extra,
    ).result


def test_a_decision_keeps_its_date_until_raised_and_a_draft_leaves_no_row(db, person):
    from plans import decisions

    plan = service.ensure_plan("thread", "owner", db=db)
    source = service.add_node(plan.id, kind="task", title="Choose", acceptance_criteria="Chosen", db=db)
    rows = "SELECT asker_due FROM ask_places WHERE ask_key=?"

    never = _draft_decision(db, plan.id, source.id, due="2099-04-01")  # drafted, then invalidated
    assert never["placement"].startswith("It waits in the person's Later until 2099-04-01")
    assert db.execute(rows, (f"decision:{never['decision']['id']}",)).fetchone() is None
    decisions.invalidate(never["decision"]["id"], expected_revision=never["decision"]["revision"],
                         mutation_id=uuid.uuid4().hex, actor=AGENT, provenance="test", db=db)
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0

    draft = _draft_decision(db, plan.id, source.id, due="2099-04-01")
    key = f"decision:{draft['decision']['id']}"
    reviewed = decisions.parent_review(draft["decision"]["id"], expected_revision=draft["decision"]["revision"],
                                       mutation_id=uuid.uuid4().hex, actor=AGENT, provenance="test", db=db).result
    assert db.execute(rows, (key,)).fetchone() is None
    raised = decisions.raise_to_user(draft["decision"]["id"], expected_revision=reviewed["decision"]["revision"],
                                     mutation_id=uuid.uuid4().hex, actor=AGENT, provenance="test", db=db).result
    assert raised["placement"].startswith("It waits in the person's Later until 2099-04-01")
    assert db.execute(rows, (key,)).fetchone()[0] == "2099-04-01"
    assert "ask_due_pending" not in json.loads(db.execute(
        "SELECT metadata FROM artifact_identities WHERE external_id=?", (draft["decision"]["id"],)).fetchone()[0])


# --- migration ------------------------------------------------------------------------------


def _old_deferrals(db) -> None:
    db.execute("CREATE TABLE plan_ask_deferrals (hold_id TEXT PRIMARY KEY REFERENCES plan_node_holds(id),"
               " deferred_at TEXT NOT NULL)")


def test_the_migration_copies_open_set_asides_and_drops_closed_ones(db, person):
    from infra import migration_ask_places as step

    _old_deferrals(db)
    plan_id, node_id, artifact_id, hold_id = _asked(db)
    _, closed_node, closed_artifact, closed_hold = _asked(db, "closed.md")
    db.execute("INSERT INTO plan_ask_deferrals VALUES (?, '2026-12-10T10:00:00+00:00')", (hold_id,))
    db.execute("INSERT INTO plan_ask_deferrals VALUES (?, '2026-12-11T10:00:00+00:00')", (closed_hold,))
    _withdraw(db, plan_id, closed_node, closed_hold)
    db.execute("DELETE FROM ask_places")

    counts = step.move_deferrals(db)
    assert counts == {"rows": 2, "expected": 1, "copied": 1, "skipped": 0, "closed_rows": 1, "dropped": 1}
    row = db.execute("SELECT * FROM ask_places").fetchone()
    assert (row["ask_key"], row["person_place"], row["person_until"], row["ask_instance"]) == (
        f"review:{artifact_id}", "later", None, hold_id)
    assert row["person_set_at"] == "2026-12-10T10:00:00+00:00"
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='plan_ask_deferrals'").fetchone() is None

    assert step.rebuild_deferrals(db) == 1
    assert db.execute("SELECT hold_id FROM plan_ask_deferrals").fetchone()[0] == hold_id


def test_a_mismatch_or_failure_keeps_the_old_table_and_never_raises(db, person, monkeypatch):
    from infra import migration_ask_places as step

    _old_deferrals(db)
    monkeypatch.setattr(step, "_copy", lambda conn: {"expected": 2, "copied": 1, "skipped": 0, "closed_rows": 0})
    assert "dropped" not in step.move_deferrals(db)
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='plan_ask_deferrals'").fetchone() is not None

    def boom(conn):
        conn.execute("INSERT INTO ask_places (user_id, ask_key, person_place) VALUES ('user','review:x','later')")
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr(step, "_copy", boom)
    assert step.move_deferrals(db)["failed"] == 1
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='plan_ask_deferrals'").fetchone() is not None


def test_zones_seed_from_the_machine_else_utc(db, person, caplog):
    from infra import migration_ask_places as step

    db.execute("DELETE FROM person_settings")
    assert step.seed_time_zones(db, machine_zone="") == 1
    assert db.execute("SELECT time_zone FROM person_settings").fetchone()[0] == "UTC"
    assert "could not be read" in caplog.text
    db.execute("DELETE FROM person_settings")
    step.seed_time_zones(db, machine_zone="Europe/Paris")
    assert db.execute("SELECT time_zone FROM person_settings").fetchone()[0] == "Europe/Paris"
