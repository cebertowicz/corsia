"""A queued run is held by the pause of the plan that owns its step.

Real plans and real pauses through the plans package's own calls; nothing that
answers the pause or the node's owner is faked. Settlement is recorded, not run.
"""

import sqlite3

import pytest

import plans.public
from automation import public, step_script_runs
from automation import script_schedules as store
from infra.database import write_transaction
from infra.schema import SCHEMA_SQL

NOW = "2026-01-01T12:00:00+00:00"
USER = plans.public.PlanActor(None, "user", None, kind="user")


def _plan_row(db, thread_id):
    return db.execute(
        "SELECT id, revision FROM plans WHERE owner_kind='thread' AND owner_id=?",
        (thread_id,),
    ).fetchone()


def _change_plan(db, thread_id, operation):
    plan = _plan_row(db, thread_id)
    plans.public.mutate(
        plan["id"], operation, {"expected_revision": plan["revision"]},
        actor=USER, provenance="test.owner_pause",
        mutation_id=f"{operation}-{thread_id}-{plan['revision']}", db=db,
    )


@pytest.fixture
def two_plans(tmp_path, monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA_SQL)
    for thread in ("lead", "author"):
        db.execute(
            "INSERT INTO threads (id,user_id,created_at,updated_at) VALUES (?,?,'t','t')",
            (thread, "user"),
        )
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: "lead")
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: "lead")
    monkeypatch.setattr(public, "_wake_sweep", lambda items: None)
    calls = []
    monkeypatch.setattr(
        plans.public, "settle_step_from_script", lambda conn, **kw: calls.append(kw), raising=False)
    path = tmp_path / "run.py"
    path.write_text("pass")
    schedule = store.create_script(
        "lead", "__workspace__", script_path=path, script_sha256=store.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name="review")
    plans.public.ensure_plan("thread", "lead", db=db)
    plans.public.ensure_plan("thread", "author", db=db)
    node = plans.public.add_node(
        _plan_row(db, "author")["id"], kind="task", title="Reviewed step",
        acceptance_criteria="The step settled", provenance="test", db=db)
    with write_transaction(db, scope="test") as conn:
        run_id = public.start_step_script(
            conn, settle_name="review", project_id=None,
            node_id=node.id, attempt_id="attempt", stdin=b"input")
    yield db, schedule, run_id, calls
    db.close()


def _state(db):
    row = db.execute("SELECT state FROM step_script_runs").fetchone()
    return None if row is None else row[0]


def test_lead_paused_author_active_claims(two_plans):
    db, _, _, _ = two_plans
    _change_plan(db, "lead", "pause")
    assert len(step_script_runs.claim(NOW, 1, set(), db)) == 1
    assert _state(db) == "running"


def test_author_paused_holds_run(two_plans):
    db, _, _, _ = two_plans
    _change_plan(db, "author", "pause")
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert _state(db) == "queued"


def test_resume_author_releases_run(two_plans):
    db, _, _, _ = two_plans
    _change_plan(db, "author", "pause")
    assert not step_script_runs.claim(NOW, 1, set(), db)
    _change_plan(db, "author", "resume")
    assert step_script_runs.claim(NOW, 1, set(), db)
    assert _state(db) == "running"


def test_both_paused_holds_run(two_plans):
    db, _, _, _ = two_plans
    _change_plan(db, "author", "pause")
    _change_plan(db, "lead", "pause")
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert _state(db) == "queued"


def test_unknown_node_is_not_held(two_plans):
    db, _, _, _ = two_plans
    db.execute("UPDATE step_script_runs SET node_id = 'nowhere'")
    _change_plan(db, "lead", "pause")
    assert step_script_runs.claim(NOW, 1, set(), db)
    assert _state(db) == "running"


def test_inactive_schedule_refuses_while_author_active(two_plans):
    db, schedule, _, calls = two_plans
    db.execute(
        "UPDATE automation_schedules SET state = 'cancelled' WHERE id = ?", (schedule.id,))
    assert not step_script_runs.claim(NOW, 1, set(), db)
    assert _state(db) is None
    assert calls[0]["cause"].startswith("script_refused:")
