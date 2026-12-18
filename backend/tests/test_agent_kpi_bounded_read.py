"""The agent KPI read bounds its fetch per name and keeps the readings that need older facts.

A name whose formula only reads rows inside the requested periods fetches from the earliest
period on; a name a ``level``, ``latest``/``first``, ``match`` formula or a version label
reads stays whole. These tests pin both halves: the bounded fetch (rows older than the
earliest period never reach the read, counted deterministically), and, for every reading
that must still see older facts, a test seeded through the real admission path that fails
the moment that name is wrongly bounded.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.measurement_agent_kpis import router
from core.agent_kpi_read import facts, history_events, lookback_names
from core.correction_learning import OUTCOME_EVENT as LEARNING_OUTCOME_EVENT
from infra.auth import require_user
from infra.database import get_db
from infra.measure_admission import admit
from infra.measure_registry import REGISTRY, WorkflowOwner
from infra.outcome_event_attributes import ATTRIBUTE_ALLOWLISTS, id_attr

NOW = datetime(2026, 1, 20, tzinfo=timezone.utc)
# At NOW the weeks grain's earliest period starts 2025-10-27, so anything before that is
# older than the page even reads. Admission's own clock is frozen to NOW too, so a
# pre-window row sits inside its keep window instead of being refused as too old.
PRE_WINDOW = "2025-06-01T05:00:00+00:00"
PRE_WINDOW_LATER = "2025-09-01T05:00:00+00:00"
IN_WINDOW = "2026-01-10T05:00:00+00:00"
EARLIEST = datetime(2025, 10, 27, tzinfo=timezone.utc)


def _seed_thread(db, thread_id: str, *, user_id: str = "steve", project_id: str | None = None,
                 agent: bool = False) -> None:
    db.execute(
        "INSERT INTO threads (id,user_id,title,project_id,parent_thread_id,agent_enabled,agent_status,agent_responsibility,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (thread_id, user_id, thread_id, project_id, None, int(agent), "active",
         "Owns measurement" if agent else None, "2026-09-01T00:00:00Z", "2026-09-01T00:00:00Z"),
    )


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


@pytest.fixture
def client(isolated_db, monkeypatch, tmp_path):
    import infra.measure_admission as admission

    monkeypatch.setattr("core.measurement_scope._now", lambda: NOW)
    monkeypatch.setattr(admission, "datetime", _FrozenDatetime)
    monkeypatch.setattr("api.measurement_agent_kpis._repositories", lambda db, project: {"org/repo"})
    monkeypatch.setattr("core.agent_kpi_read.thread_workflow_owners",
                        lambda owner, db: {"demo": WorkflowOwner(tmp_path, "owner")})
    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.commit()
    db.close()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: {"id": "steve"}
    with TestClient(app) as result:
        yield result, tmp_path


def declare(db, tmp_path, events: dict, kpis: dict) -> None:
    """Sync-equivalent declarations, then the registry rebuilt so admission sees them.

    Each event carries a generous ``keep_days`` so a pre-window row is inside admission's
    keep window; ``version_attr`` names the attribute a row's version is read from.
    """
    for name, (spec, version_attr) in events.items():
        spec = {**spec, "keep_days": 800}
        db.execute("""INSERT INTO measure_definitions(owner_thread_id,kind,name,version,spec_json,file_path,
            file_sha256,synced_at,version_attr) VALUES ('owner','event',?,1,?, '/w/measures.yaml','h','t',?)""",
                   (name, json.dumps(spec), version_attr))
    for name, spec in kpis.items():
        db.execute("""INSERT INTO measure_definitions(owner_thread_id,kind,name,version,spec_json,file_path,
            file_sha256,synced_at) VALUES ('owner','kpi',?,1,?, '/w/measures.yaml','h','t')""",
                   (name, json.dumps(spec)))
    REGISTRY.reset()
    REGISTRY.rebuild(db)


def record(db, name: str, ts: str, attrs: dict) -> None:
    result = admit(db, owner_thread_id="owner", event_name=name, attributes=attrs, source="agent",
                   provenance="agent_recorded", project_id="p", ts=ts)
    assert result.result is not None, result.refusal


def github_fact(db, name: str, ts: str, attrs: dict) -> None:
    """One platform fact the way github admission writes it: a platform event, scoped by repo.

    ``facts()`` scopes an undeclared ``github.*`` name by ``attrs["repo"]`` against the
    project's repository scope (never by ``project_id``), so the repo here must be one the
    read's scope returns; ``project_id`` stays null as a platform fact's is.
    """
    key = f"{name}:{ts}:{attrs.get('head_sha', attrs.get('pr', ''))}"
    db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
        subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
               (key, key, name, "github", "observed", ts, "2026-01-20T00:00:00+00:00",
                None, None, None, json.dumps(attrs)))


def read(client, **params):
    query = {"project": "p", "agent": "owner", "timezone": "UTC", "grain": "weeks", **params}
    response = client.get("/agent-kpis", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def item(result, name):
    return next(row for row in result["kpis"] if row["name"] == name)


def any_period(result, name):
    return item(result, name)["periods"]


class Recorder:
    """Delegates to a connection and records every statement's SQL and fetched row count."""

    def __init__(self, conn):
        self.conn = conn
        self.statements: list[tuple[str, int]] = []

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def execute(self, sql, *args, **kwargs):
        cursor = self.conn.execute(sql, *args, **kwargs)
        rows = cursor.fetchall()
        self.statements.append((" ".join(sql.split()), len(rows)))
        return _Replay(rows)


class _Replay:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


# --------------------------------------------------------------------- the mechanism

def test_lookback_names_classify_each_reading():
    kpis = [
        {"spec": {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1}},
        {"spec": {"formula": "count", "num": {"event": "demo.item", "latest": ["id"]}, "min_n": 1}},
        {"spec": {"formula": "count", "num": {"event": "demo.item", "first": ["id"]}, "min_n": 1}},
        {"spec": {"formula": "count", "num": {"event": "demo.done",
                                              "match": [{"event": "demo.partner", "on": "id", "mode": "exists"}]},
                  "min_n": 1}},
        {"spec": {"formula": "level", "num": {"event": "demo.balance", "sum": "usd", "per": ["id"]},
                  "min_n": 1}},
    ]
    # A match operand's own name joins with the whole history too, and so does every name
    # whose allowlist carries a version (today the learning outcome alone).
    assert lookback_names(kpis) == {"demo.done", "demo.item", "demo.partner", "demo.balance",
                                    LEARNING_OUTCOME_EVENT}


def test_every_versioned_allowlist_name_is_always_unbounded(monkeypatch):
    """The set is derived from the allowlist, not a name written here."""
    assert LEARNING_OUTCOME_EVENT in lookback_names([])
    assert "github.issue.closed" not in lookback_names([])
    allowlist = {**ATTRIBUTE_ALLOWLISTS["github.issue.closed"], "workflow_version": id_attr()}
    monkeypatch.setitem(ATTRIBUTE_ALLOWLISTS, "github.issue.closed", allowlist)
    assert "github.issue.closed" in lookback_names([])


def test_bounded_fetch_stops_at_the_earliest_period(isolated_db):
    db = get_db()
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    for name, ts in (("demo.done", "2025-06-01T12:00:00+00:00"), ("demo.done", "2026-01-06T12:00:00+00:00"),
                     ("demo.partner", "2025-06-01T12:00:00+00:00")):
        db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
            subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (f"{name}:{ts}", f"{name}:{ts}", name, "agent", "agent_recorded", ts,
                    "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    db.commit()
    db.close()

    conn = Recorder(get_db())
    events = facts(conn, "owner", "p", [], {"demo.done", "demo.partner"}, set(),
                   since=EARLIEST, unbounded={"demo.partner"})
    by_name = {}
    for event in events:
        by_name.setdefault(event.name, []).append(event.ts)
    assert by_name == {"demo.done": [datetime(2026, 1, 6, 12, tzinfo=timezone.utc)],
                       "demo.partner": [datetime(2025, 6, 1, 12, tzinfo=timezone.utc)]}
    bounded = [sql for sql, _ in conn.statements if "outcome_events" in sql and "ts>=" in sql]
    assert bounded, "a bounded name must read from the earliest period on"
    unbounded = [sql for sql, _ in conn.statements if "outcome_events" in sql and "ts>=" not in sql]
    assert len(unbounded) == 1, "only an unbounded name reads all time"


def test_bounded_read_fetches_each_name_once(isolated_db):
    db = get_db()
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    for day in ("02", "03", "04"):
        db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
            subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (f"demo.done:{day}", f"demo.done:{day}", "demo.done", "agent", "agent_recorded",
                    f"2026-01-{day}T12:00:00+00:00", "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    db.commit()
    db.close()

    conn = Recorder(get_db())
    events = facts(conn, "owner", "p", [], {"demo.done"}, set(), since=EARLIEST)
    assert len(events) == 3
    queries = [rows for sql, rows in conn.statements if "outcome_events" in sql]
    assert len(queries) == 1, "one index range per name, however many periods the page has"


def _fetched_rows(old_rows: int) -> tuple[int, int]:
    """Rows and statements one bounded read touches with ``old_rows`` rows before the earliest period."""
    db = get_db()
    for number in range(old_rows):
        key = f"demo.done:old:{number}"
        db.execute("""INSERT OR IGNORE INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
            subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (key, key, "demo.done", "agent", "agent_recorded",
                    f"2025-{1 + number % 9:02d}-{1 + number % 27:02d}T12:00:00+00:00",
                    "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    key = "demo.done:in-window"
    db.execute("""INSERT OR IGNORE INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
        subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
               (key, key, "demo.done", "agent", "agent_recorded", "2026-01-06T12:00:00+00:00",
                "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    db.commit()
    db.close()

    conn = Recorder(get_db())
    facts(conn, "owner", "p", [], {"demo.done"}, set(), since=EARLIEST)
    history_events(conn, "owner", "p", [], {"demo.done"}, set(), set())
    touched = [rows for sql, rows in conn.statements if "outcome_events" in sql]
    return sum(touched), len(touched)


def test_rows_read_stay_flat_as_the_store_grows(isolated_db):
    """A bounded read touches the same rows whether 5 or 500 rows sit before the earliest period.

    Counted, not timed: the in-window row plus one restored oldest row, in two statements.
    """
    db = get_db()
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    db.commit()
    db.close()

    small = _fetched_rows(5)
    large = _fetched_rows(500)
    assert small == large == (2, 2), "pre-window growth must not change the rows or statements a read touches"


def test_history_events_restore_the_oldest_sighting(isolated_db):
    db = get_db()
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    for ts in ("2025-06-01T12:00:00+00:00", "2025-09-01T12:00:00+00:00", "2026-01-06T12:00:00+00:00"):
        db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
            subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (f"demo.done:{ts}", f"demo.done:{ts}", "demo.done", "agent", "agent_recorded", ts,
                    "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
        subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
               ("demo.partner:old", "demo.partner:old", "demo.partner", "agent", "agent_recorded",
                "2025-06-01T12:00:00+00:00", "2026-01-20T00:00:00+00:00", None, "p", "owner", "{}"))
    db.commit()
    db.close()

    conn = Recorder(get_db())
    events = history_events(conn, "owner", "p", [], {"demo.done", "demo.partner"}, set(),
                            unbounded={"demo.partner"})
    assert [event.ts for event in events] == [datetime(2025, 6, 1, 12, tzinfo=timezone.utc)], \
        "one oldest row per bounded name, unbounded names skipped"


# --------------------------------------------------------------------- the readings that need older facts

def test_level_key_seen_before_the_period_reads_unknown(client):
    """A key observed before the earliest period and absent in it is unknown, never 0 or the older value."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.balance": ({"attributes": {"asset_id": "id", "amount": "count"}, "dedupe": ["asset_id"]}, None)},
            {"installed": {"formula": "level", "min_n": 1,
                           "num": {"event": "demo.balance", "sum": "amount", "per": ["asset_id"]}}})
    record(db, "demo.balance", PRE_WINDOW, {"asset_id": "a", "amount": 100})
    record(db, "demo.balance", IN_WINDOW, {"asset_id": "b", "amount": 50})
    db.commit()
    db.close()

    rows = any_period(read(http), "installed")
    assert any(r["value"] == 50 and r["unknown"] == 1 for r in rows), \
        "key 'a' was seen before the period and is not in it: unknown, not carried forward, not 0"


def test_first_pick_before_the_period_is_not_counted(client):
    """``first`` picks the oldest qualifying row across all history; a pre-window pick leaves nothing in the period."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.item": ({"attributes": {"id": "id", "state": {"enum": ["open", "closed"]}, "rev": "count"},
                            "dedupe": ["id", "rev"]}, None)},
            {"opened": {"formula": "count", "min_n": 1,
                        "num": {"event": "demo.item", "first": ["id"], "where": {"state": "open"}}}})
    record(db, "demo.item", PRE_WINDOW, {"id": "x", "state": "open", "rev": 1})
    record(db, "demo.item", IN_WINDOW, {"id": "x", "state": "open", "rev": 2})
    db.commit()
    db.close()

    rows = any_period(read(http), "opened")
    assert all(r["n"] == 0 for r in rows), \
        "the oldest qualifying row is pre-window, so no period counts it; bounding 'first' would wrongly count the in-window row"


def test_latest_pick_before_the_period_is_not_counted(client):
    """``latest`` with an ``order`` picks the top-ranked row across all history, wherever it sits."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.item": ({"attributes": {"id": "id", "state": {"enum": ["open", "closed"]}, "rev": "count"},
                            "dedupe": ["id", "rev"]}, None)},
            {"current": {"formula": "count", "min_n": 1,
                         "num": {"event": "demo.item", "latest": ["id"], "order": "rev",
                                 "where": {"state": "open"}}}})
    record(db, "demo.item", PRE_WINDOW, {"id": "x", "state": "open", "rev": 5})
    record(db, "demo.item", IN_WINDOW, {"id": "x", "state": "open", "rev": 2})
    db.commit()
    db.close()

    rows = any_period(read(http), "current")
    assert all(r["n"] == 0 for r in rows), \
        "the top-ranked row (rev 5) is pre-window, so no period counts it; bounding 'latest' would wrongly count the in-window row"


def test_match_partner_before_the_period_counts(client):
    """An ``exists`` match reads its partner anywhere in history, so a pre-window partner still counts the row."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.done": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None),
             "demo.partner": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None)},
            {"triggered": {"formula": "count", "min_n": 1,
                           "num": {"event": "demo.done",
                                   "match": [{"event": "demo.partner", "on": "id", "mode": "exists"}]}}})
    record(db, "demo.done", IN_WINDOW, {"id": "x"})
    record(db, "demo.partner", PRE_WINDOW, {"id": "x"})
    db.commit()
    db.close()

    rows = any_period(read(http), "triggered")
    assert any(r["value"] == 1 for r in rows), \
        "the partner exists in history before the period, so the in-window done row counts"


def test_exactly_one_partner_before_the_period_counts(client):
    """An ``exactly_one`` match counts a partner anywhere in history, including before the period."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.done": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None),
             "demo.partner": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None)},
            {"clean": {"formula": "count", "min_n": 1,
                       "num": {"event": "demo.done",
                               "match": [{"event": "demo.partner", "on": "id", "mode": "exactly_one"}]}}})
    record(db, "demo.done", IN_WINDOW, {"id": "x"})
    record(db, "demo.partner", PRE_WINDOW, {"id": "x"})
    db.commit()
    db.close()

    rows = any_period(read(http), "clean")
    assert any(r["value"] == 1 for r in rows), "exactly one partner, in history before the period"


def test_a_partner_before_the_period_defeats_an_absent_match(client):
    """An ``absent`` match fails when a partner exists anywhere, including before the period."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.done": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None),
             "demo.partner": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None)},
            {"untriggered": {"formula": "count", "min_n": 1,
                             "num": {"event": "demo.done",
                                     "match": [{"event": "demo.partner", "on": "id", "mode": "absent",
                                                "anchor": True}]}}})
    record(db, "demo.done", IN_WINDOW, {"id": "x"})
    record(db, "demo.partner", PRE_WINDOW, {"id": "x"})
    db.commit()
    db.close()

    rows = any_period(read(http), "untriggered")
    assert all(r["value"] != 1 for r in rows), \
        "a partner exists before the period, so 'absent' fails; bounding the partner would wrongly count the row"


def test_anchor_moves_a_row_to_a_partner_before_the_period(client):
    """``anchor`` moves the row to its newest partner's time, so a pre-window partner pulls it out of the period."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.done": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None),
             "demo.partner": ({"attributes": {"id": "id"}, "dedupe": ["id"]}, None)},
            {"anchored": {"formula": "count", "min_n": 1,
                          "num": {"event": "demo.done",
                                  "match": [{"event": "demo.partner", "on": "id", "mode": "exists",
                                             "anchor": True}]}}})
    record(db, "demo.done", IN_WINDOW, {"id": "x"})
    record(db, "demo.partner", PRE_WINDOW, {"id": "x"})
    db.commit()
    db.close()

    rows = any_period(read(http), "anchored")
    assert all(r["value"] != 1 for r in rows), \
        "the row is anchored to its pre-window partner and leaves the period; a read that ignored the partner's time would count it"


def test_an_undeclared_match_partner_is_read_whole(client):
    """The core fix: an undeclared (github) match partner stays unbounded, so a pre-window partner is read in full.

    Two pre-window partners make this observable through the read: ``exactly_one`` needs the
    true count, and a bounded read would restore only the oldest partner and wrongly satisfy it.
    """
    http, path = client
    db = get_db()
    # github names are referenced, never declared; the KPI is the only declaration.
    declare(db, path, {},
            {"clean": {"formula": "count", "min_n": 1,
                       "num": {"event": "github.pr.merged",
                               "match": [{"event": "github.check_run.completed", "on": "head_sha",
                                          "mode": "exactly_one"}]}}})
    github_fact(db, "github.pr.merged", IN_WINDOW,
                {"repo": "org/repo", "pr": "1", "head_sha": "abc"})
    github_fact(db, "github.check_run.completed", PRE_WINDOW,
                {"repo": "org/repo", "head_sha": "abc", "conclusion": "success"})
    github_fact(db, "github.check_run.completed", PRE_WINDOW_LATER,
                {"repo": "org/repo", "head_sha": "abc", "conclusion": "success"})
    db.commit()
    db.close()

    rows = any_period(read(http), "clean")
    assert all(r["value"] != 1 for r in rows), \
        "two partners exist before the period, so exactly_one fails; a bounded read would restore only the oldest and count the row"


def test_version_labels_read_full_history_for_a_declared_name(client):
    """A declared name's version labels — and the unversioned group — keep their first sighting from all history."""
    http, path = client
    db = get_db()
    declare(db, path,
            {"demo.versioned": ({"attributes": {"id": "id", "v": "id"}, "dedupe": ["id"]}, "v")},
            {"seen": {"formula": "count", "min_n": 1, "num": {"event": "demo.versioned"}}})
    record(db, "demo.versioned", PRE_WINDOW, {"id": "a", "v": "6f1a2b3c4d5e"})
    record(db, "demo.versioned", PRE_WINDOW_LATER, {"id": "b", "v": "9c8d7e6f5a4b"})
    record(db, "demo.versioned", IN_WINDOW, {"id": "c"})
    db.commit()
    db.close()

    versions = item(read(http), "seen")["versions"]
    by_version = {entry["version"]: entry["first_seen"] for entry in versions}
    assert by_version == {"6f1a2b3c4d5e": "2025-06-01T05:00:00+00:00",
                          "9c8d7e6f5a4b": "2025-09-01T05:00:00+00:00",
                          "": "2026-01-10T05:00:00+00:00"}, \
        "both pre-window versions and the unversioned group keep their full-history first sighting"
