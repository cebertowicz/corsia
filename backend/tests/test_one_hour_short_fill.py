"""The short fill runs from the one stored state it names, and equals a full rebuild.

The fixtures carry the previous build's trigger text byte for byte
(``one_hour_short_fill_fixtures``); ``ensure`` verifies the installed triggers'
digests against them, so these tests install the real pre-change state and check
the fill against a full rebuild of the same ledger.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing

import pytest

from core import node_usage_groups as groups
from one_hour_short_fill_fixtures import DEV_DEFINITION, DEV_TRIGGERS


def _digests(triggers) -> dict[str, str]:
    return {name: hashlib.sha256(sql.encode()).hexdigest() for name, sql in triggers.items()}


@pytest.fixture
def db(isolated_db):
    from infra.database import get_db

    connection = get_db()
    connection.execute(
        "INSERT INTO threads (id,user_id,title,agent_enabled,agent_status,created_at,updated_at) "
        "VALUES ('root','test-user','root',1,'active','t','t')")
    connection.commit()
    return connection


def _usage(db, usage_id: str, node: str, at: str, creation: int, five, one, *, bad_total: bool = False) -> None:
    total = 100 + creation + (1 if bad_total else 0)
    db.execute(
        "INSERT INTO llm_usage (id,thread_id,turn_id,model,prompt_tokens,completion_tokens,"
        "cache_creation_tokens,cache_read_tokens,total_tokens,cost_usd,source,created_at,"
        "plan_id,plan_node_id,plan_attempt_id,plan_commitment_id,plan_usage_role,"
        "cache_creation_5m_tokens,cache_creation_1h_tokens) "
        "VALUES (?, 'root','t','claude-code/claude-opus-5-5',100,0,?,0,?,0.01,"
        "'external_harness:claude-code',?,'plan',?,'attempt',?,'execution',?,?)",
        (usage_id, creation, total, at, node, node, five, one))


def _seed(db, *, triggers) -> None:
    """The state before the fill: the previous build's triggers and a complete old state."""
    for name in groups.TRIGGERS:
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    db.execute("DELETE FROM llm_usage_node_state")
    for sql in triggers.values():
        db.execute(sql)
    _usage(db, "u-1", "a", "2026-12-20T10:00:00Z", 1000, None, None)  # before the split was recorded
    _usage(db, "u-2", "a", "2026-12-24T10:00:00Z", 1000, 660, 340)   # a mixed write
    _usage(db, "u-3", "a", "2026-12-25T10:00:00Z", 500, None, None)   # no split recorded
    _usage(db, "u-4", "b", "2026-12-24T10:00:00Z", 800, 0, 800)       # an all-1-hour write
    _usage(db, "u-5", "b", "2026-12-24T11:00:00Z", 900, 900, 0, bad_total=True)  # refused by admission
    db.execute("INSERT INTO llm_usage_node_state(id,definition,rebuilt_below,complete) VALUES (1,?,'',1)",
               (DEV_DEFINITION,))
    db.commit()


def _stored(db) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "SELECT * FROM llm_usage_node_groups ORDER BY plan_node_id,group_key,admission,input_tier,idle_hours")]


def test_the_short_fill_equals_a_full_rebuild_row_for_row(db):
    _seed(db, triggers=DEV_TRIGGERS)
    assert groups.ensure(db) == {"rebuilt": False, "reason": "short_filled"}
    assert groups.ready(db)
    # The independent check: the stored groups equal the ledger under this build.
    assert groups.recount(db) == []
    # Row for row, every column, against a full rebuild of the same ledger.
    with closing(sqlite3.connect(":memory:")) as control:
        control.row_factory = sqlite3.Row
        from infra.schema import SCHEMA_SQL
        control.executescript(SCHEMA_SQL)
        for usage_id, node, at, creation, five, one, bad in (
                ("u-1", "a", "2026-12-20T10:00:00Z", 1000, None, None, False),
                ("u-2", "a", "2026-12-24T10:00:00Z", 1000, 660, 340, False),
                ("u-3", "a", "2026-12-25T10:00:00Z", 500, None, None, False),
                ("u-4", "b", "2026-12-24T10:00:00Z", 800, 0, 800, False),
                ("u-5", "b", "2026-12-24T11:00:00Z", 900, 900, 0, True)):
            _usage(control, usage_id, node, at, creation, five, one, bad_total=bad)
        control.commit()
        groups.ensure(control)
        assert _stored(control) == _stored(db)
    # The admitted 1-hour tokens per node: only the split rows since the recording date.
    sums = dict(db.execute(
        "SELECT plan_node_id,SUM(cache_creation_1h_tokens) FROM llm_usage_node_groups GROUP BY plan_node_id"))
    assert sums == {"a": 340, "b": 800}


@pytest.mark.parametrize("tamper", ["definition", "incomplete", "triggers"])
def test_any_other_state_takes_the_full_rebuild(db, tamper):
    _seed(db, triggers=DEV_TRIGGERS)
    if tamper == "definition":
        db.execute("UPDATE llm_usage_node_state SET definition='0000000000000000'")
    elif tamper == "incomplete":
        db.execute("UPDATE llm_usage_node_state SET complete=0")
    else:
        # One trigger already from this build: a partial adoption, not the old state.
        name = groups.TRIGGERS[0]
        db.execute(f"DROP TRIGGER {name}")
        db.execute(groups.trigger_sql()[name])
    db.commit()
    result = groups.ensure(db)
    assert result["rebuilt"] is True
    assert groups.ready(db)
    assert groups.recount(db) == []


def test_a_failure_during_the_fill_leaves_state_triggers_and_groups_unchanged(db):
    _seed(db, triggers=DEV_TRIGGERS)
    before = _stored(db)
    db.execute("CREATE TEMP TRIGGER fail_fill BEFORE UPDATE ON llm_usage_node_state "
               "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    db.commit()
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        groups.ensure(db)
    assert _stored(db) == before
    state = db.execute("SELECT definition,rebuilt_below,complete FROM llm_usage_node_state WHERE id=1").fetchone()
    assert (state[0], state[1], state[2]) == (DEV_DEFINITION, "", 1)
    assert _digests(groups._installed(db)) == groups._SHORT_FILL_TRIGGERS


def test_another_start_completing_fill_before_lock_is_current(db, monkeypatch):
    _seed(db, triggers=DEV_TRIGGERS)
    real_fill = groups._short_fill

    def concurrent_fill(connection):
        assert real_fill(connection)
        return real_fill(connection)

    monkeypatch.setattr(groups, "_short_fill", concurrent_fill)
    assert groups.ensure(db) == {"rebuilt": False, "reason": "current"}
    assert groups.recount(db) == []


def test_this_builds_definition_literal_is_not_stale():
    """The short fill declines, and the full rebuild runs, if this literal goes stale."""
    assert groups.definition() == groups._SHORT_FILL_TO, (
        "The usage groups' definition changed. Do not copy the new hash into _SHORT_FILL_TO: the short "
        "fill would mark groups built under the old classification as current. Delete the short fill "
        "and its tests; the full rebuild then covers every older install.")


def test_a_failed_step_leaves_the_dump_and_version_unchanged(monkeypatch):
    import infra.database_migrations as migrations
    from infra.database import initialize_schema
    from infra.schema import SCHEMA_VERSION

    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        # One version back: both summaries lack the column.
        db.execute("ALTER TABLE llm_usage_hourly DROP COLUMN cache_creation_1h_tokens")
        db.execute("ALTER TABLE llm_usage_node_groups DROP COLUMN cache_creation_1h_tokens")
        db.execute("PRAGMA user_version=231")
        db.commit()
        before = list(db.iterdump())
        real = migrations.MIGRATIONS[231]

        def failing(conn):
            real(conn)
            raise sqlite3.OperationalError("injected failure after the step's writes")

        monkeypatch.setitem(migrations.MIGRATIONS, 231, failing)
        with pytest.raises(migrations.MigrationError, match="rolled back"):
            migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == 231
