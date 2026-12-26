"""The agent KPI HTTP read computes declared formulas from stored facts."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.measurement_agent_kpis import router
from infra.auth import require_user
from infra.database import get_db
from infra.measure_registry import WorkflowOwner
from tests.test_measurement_api import _seed_thread


@pytest.fixture
def client(isolated_db, monkeypatch, tmp_path):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 1, 20, tzinfo=timezone.utc))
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


def test_http_repository_resolution_without_mocking(isolated_db, monkeypatch):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 1, 20, tzinfo=timezone.utc))
    db = get_db()
    db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('p','P','t','t')")
    _seed_thread(db, "owner", project_id="p", agent=True)
    db.commit()
    db.close()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: {"id": "steve"}
    with TestClient(app) as http:
        assert read(http)["kpis"] == []


def definition(db, tmp_path: Path, kind, name, spec, owner='owner'):
    db.execute("""INSERT INTO measure_definitions(owner_thread_id,kind,name,version,spec_json,file_path,file_sha256,synced_at)
        VALUES (?,?,?,1,?,?, 'hash','2026-01-01')""", (owner, kind, name, json.dumps(spec), str(tmp_path / "measures.yaml")))


def fact(db, name, day, attrs, *, source="agent", agent="owner", project="p", subject=None):
    identity = f"{name}:{day}:{attrs}"
    db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
        subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (identity, identity, name, source, "observed" if source == "github" else "agent_recorded",
         f"2026-01-{day:02d}T12:00:00+00:00", "2026-01-20T00:00:00+00:00", subject, project, agent, json.dumps(attrs)))


def read(client, **params):
    query = {"project": "p", "agent": "owner", "timezone": "UTC", "grain": "weeks", **params}
    response = client.get("/agent-kpis", params=query)
    assert response.status_code == 200, response.text
    return response.json()


def item(result, name):
    return next(row for row in result["kpis"] if row["name"] == name)


def period(result, name, date="2026-01-05"):
    return next(row for row in item(result, name)["periods"] if row["period"] == date)


@pytest.mark.parametrize("formula,operand,extra,expected", [
    ("count", {"event": "demo.done"}, {}, 3),
    ("ratio", {"event": "demo.done", "where": {"kind": "yes"}}, {"den": {"event": "demo.done"}}, 2 / 3),
    ("percentile", {"event": "demo.done", "attr": "n", "p": 50}, {}, 2),
    ("share", {"event": "demo.done", "attr": "kind", "values": ["yes"]}, {}, 2 / 3),
])
def test_formulas_through_http(client, formula, operand, extra, expected):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "kpi", formula, {"title": formula, "formula": formula, "num": operand, "min_n": 1, **extra})
    for index, day in enumerate((5, 6, 7), 1):
        fact(db, "demo.done", day, {"n": index, "kind": "yes" if index < 3 else "no", "workflow_version": "abc"})
    db.commit()
    db.close()
    result = period(read(http), formula)
    assert result["value"] == expected
    assert result["label"] == "Self-reported"
    assert result["n"] == 3


def test_descendant_facts_respect_user_scope(client):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    _seed_thread(db, "worker", project_id="p", parent_id="owner")
    _seed_thread(db, "foreign", user_id="other", project_id="p", parent_id="owner")
    fact(db, "demo.done", 5, {"key": "allowed"}, agent="worker")
    fact(db, "demo.done", 6, {"key": "excluded"}, agent="foreign")
    db.commit()
    db.close()
    assert period(read(http), "items")["value"] == 1


def test_undeclared_events_stay_within_user(client):
    http, path = client
    db = get_db()
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "other.done"}, "min_n": 1})
    _seed_thread(db, "same-user", project_id="p", agent=True)
    _seed_thread(db, "foreign-user", user_id="other", project_id="p", agent=True)
    fact(db, "other.done", 5, {"key": "allowed"}, agent="same-user")
    fact(db, "other.done", 6, {"key": "excluded"}, agent="foreign-user")
    db.commit()
    db.close()
    assert period(read(http), "items")["value"] == 1


def test_late_label_anchors_to_run_and_version(client):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.run", {"attributes": {}})
    definition(db, path, "event", "demo.label", {"attributes": {}})
    spec = {"formula": "count", "num": {"event": "demo.label", "latest": ["run_id"],
            "match": [{"event": "demo.run", "on": "run_id", "mode": "exists", "anchor": True}]}, "min_n": 1}
    definition(db, path, "kpi", "labels", spec)
    fact(db, "demo.run", 6, {"run_id": "a", "workflow_version": "hash"})
    fact(db, "demo.label", 18, {"run_id": "a", "label": "new"})
    fact(db, "demo.label", 15, {"run_id": "a", "label": "old"})
    db.commit()
    db.close()
    result = read(http)
    assert period(result, "labels")["value"] == 1
    assert next(v for v in item(result, "labels")["versions"] if v["version"] == "hash")["label"] == "v1"
    assert next(v for v in period(result, "labels")["versions"] if v["version"] == "hash")["value"] == 1


def test_coverage_weakest_label_and_too_few(client):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.review", {"attributes": {}})
    definition(db, path, "event", "demo.label", {"attributes": {}})
    definition(db, path, "kpi", "labels", {"formula": "count", "num": {"event": "demo.label"},
        "coverage": {"of": {"event": "demo.review"}, "by": "run_id"}, "min_n": 2})
    fact(db, "demo.review", 6, {"run_id": "a", "workflow_version": "hash"})
    fact(db, "demo.label", 7, {"run_id": "a", "workflow_version": "hash"})
    db.commit()
    db.close()
    row = period(read(http), "labels")
    assert row["value"] is None and row["status"] == "too few"
    assert row["coverage"] == {"n": 1, "k": 1} and row["n"] == 1
    assert row["label"] == "Self-reported"


def test_synced_version_attribute_and_missing_metadata(client):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    fact(db, "demo.done", 6, {"revision": "rev1"})
    db.commit()
    db.close()
    missing = item(read(http), "items")
    assert "version_status" not in missing
    assert any(v["label"] == "Unversioned" for v in missing["versions"])
    db = get_db()
    db.execute("UPDATE measure_definitions SET version_attr='revision' WHERE file_path=?", (str(path / "measures.yaml"),))
    db.commit()
    db.close()
    assert any(v["version"] == "rev1" and v["label"] == "v1" for v in item(read(http), "items")["versions"])
    db = get_db()
    db.execute("UPDATE measure_definitions SET version_attr=NULL")
    db.commit()
    db.close()
    assert any(v["label"] == "Unversioned" for v in item(read(http), "items")["versions"])


def test_external_report_label_does_not_expose_thread_id():
    from core.agent_kpi_read import _label
    from core.agent_kpi_formula import _labels
    from core.agent_kpi_operands import Event

    row = {"provenance": "agent_recorded", "corroborated_by": None, "agent_thread_id": "internal-id"}
    label = _label(row, "owner", {"owner"})
    assert label == "Reported by another agent"
    event = Event('event', datetime(2026, 1, 1, tzinfo=timezone.utc), {}, None, None, label)
    assert _labels([event]) == (label, {label: 1})


def test_first_review_and_push_with_no_suite(client):
    http, path = client
    db = get_db()
    definition(db, path, "kpi", "first", {"formula": "count", "num": {"event": "github.review", "first": ["repo", "pr_number"]}, "min_n": 1})
    definition(db, path, "kpi", "triggered", {"formula": "count", "num": {"event": "github.push", "match": [{"event": "github.suite", "on": "head_sha", "mode": "exists"}]}, "min_n": 1})
    fact(db, "github.review", 7, {"repo": "org/repo", "pr_number": "1"}, source="github", agent=None, project=None)
    fact(db, "github.review", 5, {"repo": "org/repo", "pr_number": "1"}, source="github", agent=None, project=None)
    fact(db, "github.push", 5, {"repo": "org/repo", "head_sha": "a"}, source="github", agent=None, project=None)
    fact(db, "github.push", 6, {"repo": "org/repo", "head_sha": "b"}, source="github", agent=None, project=None)
    fact(db, "github.suite", 7, {"repo": "org/repo", "head_sha": "b"}, source="github", agent=None, project=None)
    db.commit()
    db.close()
    result = read(http)
    assert period(result, "first")["value"] == 1
    assert period(result, "triggered")["value"] == 1


# --- a `level` KPI through the read: the page's calendar, its own freshness, and withdrawals --------

SNAPSHOT_EVENT = {"attributes": {"output_day": "id", "revision": "count", "installed_total": "count",
                                 "active_1": "count", "state": {"enum": ["provisional", "closed", "withdrawn"]},
                                 "computed_at": "id"},
                  "dedupe": ["output_day", "revision"]}
SNAPSHOT_KPI = {"title": "Installed", "formula": "level", "min_n": 1,
                "num": {"event": "adoption.snapshot", "latest": ["output_day"], "order": "revision",
                        "where": {"state": ["provisional", "closed"]}, "sum": "installed_total",
                        "day": "output_day"}}
DOWNLOADS_EVENT = {"attributes": {"observation_id": "id", "asset_id": "id", "download_count": "count",
                                  "asset_kind": {"enum": ["installer", "updater"]}}, "dedupe": ["observation_id"]}
DOWNLOADS_KPI = {"title": "Downloads", "formula": "level", "min_n": 1,
                 "num": {"event": "adoption.release_downloads", "sum": "download_count", "per": ["asset_id"]}}


def stored(db, name, key, ts, attrs, *, agent="owner", project="p"):
    """One row with the dedupe key the admission path would have built for it."""
    db.execute("""INSERT INTO outcome_events(id,dedupe_key,event_name,source,provenance,ts,observed_ts,
        subject_key,project_id,agent_thread_id,attributes) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
               (key, key, name, "agent", "agent_recorded", ts, "2026-12-11T12:00:00+00:00", None, project, agent,
                json.dumps(attrs)))


def snapshot_day(db, day, revision, total, *, state="closed", ts=None):
    stored(db, "adoption.snapshot", f"adoption.snapshot:{day}|{revision}",
           ts or f"{day}T05:00:00+00:00",
           {"output_day": day, "revision": revision, "installed_total": total, "active_1": total + 1,
            "state": state, "computed_at": f"{day}T04:00:00Z"})


def declared(db, path, events, kpis):
    """Sync-equivalent declarations, then the registry rebuilt so admission sees them."""
    from infra.measure_registry import REGISTRY

    for name, spec in events.items():
        definition(db, path, "event", name, spec)
    for name, spec in kpis.items():
        definition(db, path, "kpi", name, spec)
    REGISTRY.reset()
    REGISTRY.rebuild(db)


@pytest.mark.parametrize("zone", ["America/Los_Angeles", "Pacific/Kiritimati", "Pacific/Pago_Pago"])
def test_a_snapshot_day_is_labelled_by_its_own_date_in_every_viewer_zone(client, monkeypatch, zone):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT}, {"installed": SNAPSHOT_KPI})
    snapshot_day(db, "2026-12-10", 1, 100)
    db.commit()
    db.close()
    assert period(read(http, timezone=zone, grain="days"), "installed", "2026-12-10")["value"] == 100


def test_a_snapshot_row_stamped_utc_midnight_lands_in_its_own_pacific_period(client, monkeypatch):
    """2026-12-10T00:00Z is Dec 9 16:00 in Los Angeles; its output_day, not its time, decides the period."""
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT}, {"installed": SNAPSHOT_KPI})
    snapshot_day(db, "2026-12-10", 1, 100, ts="2026-12-10T00:00:00+00:00")
    db.commit()
    db.close()
    result = read(http, timezone="America/Los_Angeles", grain="days")
    in_period = period(result, "installed", "2026-12-10")
    assert (in_period["value"], in_period["as_of"]) == (100, "2026-12-10T00:00:00+00:00")
    before = period(result, "installed", "2026-12-09")
    assert (before["value"], before["unknown"]) == (None, 0)


def test_a_dst_change_day_is_labelled_by_its_own_date(client, monkeypatch):
    """Los Angeles falls back on 2026-11-01: a 25-hour local day still takes the rows whose day names it."""
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 11, 2, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT}, {"installed": SNAPSHOT_KPI})
    snapshot_day(db, "2026-10-31", 1, 90, ts="2026-10-31T18:00:00+00:00")
    snapshot_day(db, "2026-11-01", 1, 100, ts="2026-10-31T23:00:00+00:00")  # still Oct 31 local time
    db.commit()
    db.close()
    result = read(http, timezone="America/Los_Angeles", grain="days")
    assert period(result, "installed", "2026-10-31")["value"] == 90
    assert period(result, "installed", "2026-11-01")["value"] == 100


def test_a_week_grain_gives_the_last_day_of_the_week(client, monkeypatch):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT}, {"installed": SNAPSHOT_KPI})
    snapshot_day(db, "2026-12-08", 1, 111)
    snapshot_day(db, "2026-12-10", 1, 130)
    db.commit()
    db.close()
    row = period(read(http, grain="weeks"), "installed", "2026-12-07")
    assert (row["value"], row["as_of"]) == (130, "2026-12-10T05:00:00+00:00")


def test_a_level_kpi_shows_as_of_and_the_conflicted_asset_in_the_body(client, monkeypatch):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.release_downloads": DOWNLOADS_EVENT}, {"downloads_total": DOWNLOADS_KPI})
    for key, attrs in (("adoption.release_downloads:o-1", {"observation_id": "o-1", "asset_id": "a",
                                                           "download_count": 10, "asset_kind": "installer"}),
                       ("adoption.release_downloads:o-2", {"observation_id": "o-2", "asset_id": "a",
                                                           "download_count": 12, "asset_kind": "installer"}),
                       ("adoption.release_downloads:o-3", {"observation_id": "o-3", "asset_id": "b",
                                                           "download_count": 5, "asset_kind": "updater"})):
        stored(db, "adoption.release_downloads", key, "2026-12-08T10:00:00+00:00", attrs)
    db.commit()
    db.close()
    row = period(read(http, grain="weeks"), "downloads_total", "2026-12-07")
    assert (row["value"], row["unknown"], row["partial"]) == (5, 1, True)
    assert row["conflicted"] == [["a"]] and row["as_of"] == "2026-12-08T10:00:00+00:00"


def test_replaying_the_same_observation_changes_nothing_in_a_level_read(client, monkeypatch):
    """The second delivery is refused by the dedupe key, so the sum holds."""
    from infra.measure_admission import admit

    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.release_downloads": DOWNLOADS_EVENT}, {"downloads_total": DOWNLOADS_KPI})
    line = {"observation_id": "o-1", "asset_id": "a", "download_count": 10, "asset_kind": "installer"}
    first = admit(db, owner_thread_id="owner", event_name="adoption.release_downloads", attributes=dict(line),
                  source="agent", provenance="agent_recorded", project_id="p", ts="2026-12-08T10:00:00+00:00")
    second = admit(db, owner_thread_id="owner", event_name="adoption.release_downloads", attributes=dict(line),
                   source="agent", provenance="agent_recorded", project_id="p", ts="2026-12-08T10:00:00+00:00")
    db.commit()
    db.close()
    assert (first.result.inserted, second.result.inserted) == (True, False)
    row = period(read(http, grain="weeks"), "downloads_total", "2026-12-07")
    assert (row["value"], row["n"], row["unknown"]) == (10, 1, 0)


def test_a_withdrawn_revision_through_the_read_gives_no_value_and_never_revives_the_lower_one(client, monkeypatch):
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT}, {"installed": SNAPSHOT_KPI})
    snapshot_day(db, "2026-12-10", 1, 100)
    snapshot_day(db, "2026-12-10", 2, 120, state="withdrawn", ts="2026-12-10T09:00:00+00:00")
    db.commit()
    db.close()
    row = period(read(http, timezone="UTC", grain="days"), "installed", "2026-12-10")
    assert (row["value"], row["n"], row["unknown"], row["partial"]) == (None, 1, 1, True)


def test_a_retracted_row_is_gone_from_the_level_read_as_from_every_other(client, monkeypatch):
    """Retraction is a real delete: the level read and a plain count both see only the live row."""
    from infra.outcome_events import retract_outcome_event

    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime(2026, 12, 11, 12, tzinfo=timezone.utc))
    http, path = client
    db = get_db()
    declared(db, path, {"adoption.snapshot": SNAPSHOT_EVENT},
             {"installed": SNAPSHOT_KPI,
              "days_reported": {"title": "Days", "formula": "count", "min_n": 1,
                                "num": {"event": "adoption.snapshot"}}})
    snapshot_day(db, "2026-12-10", 1, 100)
    snapshot_day(db, "2026-12-10", 2, 120, ts="2026-12-10T09:00:00+00:00")
    assert retract_outcome_event(db, "adoption.snapshot:2026-12-10|2")
    db.commit()
    db.close()
    result = read(http, timezone="UTC", grain="days")
    assert period(result, "installed", "2026-12-10")["value"] == 100
    assert period(result, "days_reported", "2026-12-10")["value"] == 1


def test_an_unfit_kpi_is_partial_only_in_the_unfinished_period(client, monkeypatch):
    # The route judges "unfinished" by the real clock, so the page's today is the real one here.
    monkeypatch.setattr("core.measurement_scope._now", lambda: datetime.now(timezone.utc))
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    # Two KPIs with one reason: an answer shared between them would carry the first one's flag to the second.
    for name in ("broken_a", "broken_b"):
        definition(db, path, "kpi", name, {"formula": "mystery", "num": {"event": "demo.done"}, "min_n": 1})
    fact(db, "demo.done", 5, {"workflow_version": "abc"})
    db.commit()
    db.close()
    result = read(http)
    for name in ("broken_a", "broken_b"):
        periods = item(result, name)["periods"]
        unfinished = [False] * (len(periods) - 1) + [True]
        assert len(periods) > 2
        assert {row["status"] for row in periods} == {"not tracked"}
        assert [row["partial"] for row in periods] == unfinished
        assert [[part["partial"] for part in row["versions"]] for row in periods] == [[flag] for flag in unfinished]


def test_a_stored_empty_den_reads_as_not_tracked_while_the_other_kpi_still_reads(client):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path, "kpi", "broken_den", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1, "den": None})
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    for day in (5, 6, 7):
        fact(db, "demo.done", day, {})
    db.commit()
    db.close()
    result = read(http)
    row = period(result, "broken_den")
    assert row["status"] == "not tracked"
    assert row["reason"] == ("den is empty or not a mapping; give it an event or a builtin, or remove it "
                             "in the measures file, then run measure_sync")
    assert period(result, "items")["value"] == 3


@pytest.mark.parametrize("spec", [
    {"formula": "count", "num": {"builtin": "runs"}, "min_n": 1},
    {"formula": "ratio", "num": {"event": "demo.done"}, "den": {"builtin": "runs"}, "min_n": 1},
    {"formula": "rate_per_run", "num": {"event": "demo.done"}, "min_n": 1},
])
def test_a_kpi_whose_workflow_is_gone_reads_as_not_tracked_while_the_other_kpi_still_reads(client, spec):
    http, path = client
    db = get_db()
    definition(db, path, "event", "demo.done", {"attributes": {}})
    definition(db, path / "gone", "kpi", "per_run", spec)  # no workflow of the agent holds this file any more
    definition(db, path, "kpi", "items", {"formula": "count", "num": {"event": "demo.done"}, "min_n": 1})
    for day in (5, 6, 7):
        fact(db, "demo.done", day, {})
    db.commit()
    db.close()
    result = read(http)
    row = period(result, "per_run")
    assert row["status"] == "not tracked"
    assert row["reason"] == ("the workflow whose runs it counts was moved, removed or is no longer yours. "
                             "To keep it, sync it from the folder of a workflow you own. To drop it, do that once, "
                             "then delete it in the measures file, then run measure_sync")
    assert period(result, "items")["value"] == 3
