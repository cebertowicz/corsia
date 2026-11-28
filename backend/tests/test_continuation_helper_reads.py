"""Continuation reads run in a pool helper and return exactly what the server reads.

Each moved source is seeded due in an in-memory database through the same writes
its own tests use, copied to a file, and read twice: by the source in this process
and by the helper handler on its query-only connection. The two must be equal and
non-empty. The runner tests in ``test_continuation_helper_sweep.py`` cover the pool
process, fallback and races.
"""

from __future__ import annotations

import os
import re
import sqlite3

import pytest

from automation.continuation import helper, helper_child, runner
from automation.continuation.sources.activity_ranking import ActivityRankingSource
from automation.continuation.sources.later_review import LaterReviewSource
from automation.continuation.sources.owed_verdict import OwedVerdictSource
from automation.continuation.sources.silent_child import SilentChildSource


def to_file(memory: sqlite3.Connection, path) -> dict:
    """Copy a seeded database to ``path`` and return the reference the server sends."""
    memory.commit()
    target = sqlite3.connect(path)
    memory.backup(target)
    target.execute("PRAGMA journal_mode=WAL")
    target.close()
    from infra.config import STATE_ROOT, WORKSPACE

    stat = os.stat(path)
    return {"path": str(path), "dev": stat.st_dev, "ino": stat.st_ino,
            "workspace": str(WORKSPACE), "state_root": str(STATE_ROOT)}


@pytest.fixture
def helper_db(tmp_path, monkeypatch):
    """Hand out a file reference; the handler's DB_PATH and root changes are undone after."""
    import infra.config
    import infra.database

    roots = {name: os.environ.get(name) for name in ("CORSIA_WORKSPACE", "CORSIA_STATE_DIR")}
    monkeypatch.setattr(infra.config, "DB_PATH", infra.config.DB_PATH)
    monkeypatch.setattr(infra.database, "DB_PATH", infra.database.DB_PATH)
    yield lambda memory: to_file(memory, tmp_path / "helper.db")
    infra.database.close_thread_db()
    for name, value in roots.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _decode(requests):
    return [helper.TriggerRequest(**r) for r in requests]


# --- seeds -----------------------------------------------------------------


def _watchdog_and_liveness_db():
    from automation import plan_liveness
    from tests.test_continuation_watchdog import _active_node, _db

    db = _db()
    _active_node(db, budget=60)
    plan_liveness.on_turn_complete("owner", db=db)
    db.execute("UPDATE plan_liveness_wakes SET deadline='2000-01-01T00:00:00+00:00'")
    db.commit()
    return db, "2000-01-01T06:00:00+00:00"


def _watch_db():
    from tests.test_continuation_watch_expiry import _arm, _db, _plan

    db = _db()
    plan, node, _other = _plan(db)
    _arm(db, plan, node)
    db.commit()
    return db, "2000-01-01T06:00:00+00:00"


def _schedule_db():
    from tests.test_continuation_schedules import _clock, _db

    db = _db()
    _clock(db, "2026-01-01T09:00:00+00:00")
    db.commit()
    return db, "2026-01-01T09:00:00+00:00"


def _silent_db():
    from tests.child_parent_notice_helpers import begin_worker_turn, delegated, seeded_db

    db = seeded_db()
    delegated(db)
    begin_worker_turn(db)
    db.commit()
    return db, "2026-08-01T00:00:00+00:00"


def _owed_db():
    from tests.child_parent_notice_helpers import seeded_db
    from tests.test_plan_owed_verdict import NOW, _age_return, _harvested

    db = seeded_db()
    step, _plan, _node = _harvested(db)
    _age_return(db, step.id)
    db.commit()
    return db, NOW


def _later_db():
    from tests.plan_close_next_helpers import owner_plan
    from tests.test_plan_later_review import DUE, NOW, _arm, _below_cut
    from tests.test_plan_reconcile_release import seed_threads
    from infra.schema import SCHEMA_SQL

    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA_SQL)
    seed_threads(db)
    plan = owner_plan(db)
    _below_cut(db, plan.id, "Someday")
    _arm(db, plan.id, DUE)
    return db, NOW


def _activity_db():
    from infra.schema import SCHEMA_SQL
    from tests.test_activity_rank_flow import seed
    from tests.test_attention_queue import _seed

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA_SQL)
    _seed(db)
    seed(db)
    return db, "2026-01-01T00:00:00+00:00"


DUE_SEEDS = {
    "t0_liveness": _watchdog_and_liveness_db,
    "t1_watchdog": _watchdog_and_liveness_db,
    "t2_watch_expiry": _watch_db,
    "automation_clock": _schedule_db,
}

PREPARE_SEEDS = {
    "silent_child": (SilentChildSource, _silent_db),
    "owed_verdict": (OwedVerdictSource, _owed_db),
    "later_review": (LaterReviewSource, _later_db),
    "activity_ranking": (ActivityRankingSource, _activity_db),
}


def test_every_moved_kind_has_a_seed_and_belongs_to_the_runner():
    kinds = {source.kind for source in runner.default_sources()}
    assert helper.DUE_KINDS | helper.PREPARE_KINDS <= kinds
    assert set(DUE_SEEDS) == helper.DUE_KINDS and set(PREPARE_SEEDS) == helper.PREPARE_KINDS
    # Harvest and feedback batches write in their read and stay in the server.
    assert not {"delegation_harvest", "document_feedback_batch"} & (helper.DUE_KINDS | helper.PREPARE_KINDS)


@pytest.mark.parametrize("kind", sorted(DUE_SEEDS))
def test_helper_due_read_equals_the_servers(kind, helper_db):
    db, now = DUE_SEEDS[kind]()
    source = next(s for s in runner.default_sources() if s.kind == kind)
    expected = source.due(now, db=db)
    assert expected, f"{kind} seed is not due"
    result = helper_child.handle({"step": "due", "kinds": [kind], "now": now, "db": helper_db(db)})
    assert result["ok"] is True
    [entry] = result["results"]
    assert entry["kind"] == kind and "error" not in entry
    assert _decode(entry["requests"]) == expected


@pytest.mark.parametrize("kind", sorted(PREPARE_SEEDS))
def test_helper_prepare_read_equals_the_servers(kind, helper_db):
    source_class, seed = PREPARE_SEEDS[kind]
    db, now = seed()
    expected = source_class().prepare_read(now, db=db)
    assert expected and (kind != "activity_ranking" or expected[0]["due"]), f"{kind} seed is not due"
    result = helper_child.handle({"step": "prepare", "kind": kind, "now": now, "db": helper_db(db)})
    assert result == {"ok": True, "value": expected}


@pytest.mark.parametrize("kind", sorted(PREPARE_SEEDS))
def test_applying_the_helpers_read_writes_what_prepare_writes(kind, helper_db):
    """prepare == prepare_apply(prepare_read): the same wakes and the same rows."""
    source_class, seed = PREPARE_SEEDS[kind]
    whole, now = seed()
    split, _ = seed()
    read = helper_child.handle({"step": "prepare", "kind": kind, "now": now, "db": helper_db(split)})["value"]

    def rows(db):
        # Two seedings differ only in generated ids and wall-clock times.
        def same(value):
            value = re.sub(r"[0-9a-f]{32}", "ID", str(value))
            return re.sub(r"\d{4}-\d\d-\d\d[T ][\d:.]+(?:[+-]\d\d:\d\d|Z)?", "TIME", value)

        def table(sql):
            return sorted(tuple(same(v) for v in r) for r in db.execute(sql))

        return (
            table("SELECT id, thread_id, content FROM messages"),
            table("SELECT object_kind, object_id, change_kind, summary FROM context_change_journal"),
            table("SELECT * FROM activity_rank_nudges"),
        )

    before = rows(whole)
    assert source_class().prepare(now, db=whole) == source_class().prepare_apply(now, read, db=split)
    assert rows(whole) != before, f"{kind} seed wrote nothing"
    assert rows(whole) == rows(split)


def test_a_failing_source_returns_its_error_and_the_others_still_read(helper_db, monkeypatch):
    from automation.continuation.sources import watchdog

    db, now = _watchdog_and_liveness_db()

    def broken(*_args, **_kwargs):
        raise RuntimeError("watchdog read failed")

    monkeypatch.setattr(watchdog, "_active_rows", broken)
    result = helper_child.handle({
        "step": "due", "kinds": ["t1_watchdog", "t0_liveness"], "now": now, "db": helper_db(db),
    })
    first, second = result["results"]
    assert "watchdog read failed" in first["error"]
    assert second["kind"] == "t0_liveness" and second["requests"]


def test_a_read_path_that_writes_is_refused_and_writes_nothing(helper_db, monkeypatch):
    """The helper's connection is query-only: a read that tried to write refuses the call."""
    from automation.continuation.sources import schedules

    db, now = _schedule_db()
    ref = helper_db(db)
    real_due = schedules.schedules.due

    def writing_due(now, *, db):
        db.execute("UPDATE automation_schedules SET last_status='written'")
        return real_due(now, db=db)

    monkeypatch.setattr(schedules.schedules, "due", writing_due)
    result = helper_child.handle({"step": "due", "kinds": ["automation_clock"], "now": now, "db": ref})
    assert result["ok"] is False and "write" in result["error"]
    check = sqlite3.connect(ref["path"])
    assert check.execute("SELECT count(*) FROM automation_schedules WHERE last_status='written'").fetchone()[0] == 0


def test_a_different_database_file_is_refused(helper_db, tmp_path):
    db, now = _schedule_db()
    ref = helper_db(db)
    other = to_file(db, tmp_path / "other.db")
    for wrong in ({**ref, "ino": other["ino"]}, {**ref, "path": str(tmp_path / "missing.db")}):
        result = helper_child.handle({"step": "due", "kinds": ["automation_clock"], "now": now, "db": wrong})
        assert result["ok"] is False
