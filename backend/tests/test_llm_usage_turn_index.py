"""The turn index is identical on fresh and migrated ledgers."""

import logging
import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_193_to_194_llm_usage_turn_index import migrate_193_to_194
from infra.turn_usage_receipts import PLAN_FIELDS, attribute_unbound_turn_usage


QUERY = "SELECT 1 FROM llm_usage WHERE turn_id=? AND source=? AND id<>? LIMIT 1"


def test_migration_matches_fresh_schema_and_preserves_queries(caplog):
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='idx_llm_usage_turn'").fetchone()[0]
        db.execute("DROP INDEX idx_llm_usage_turn")
        db.executemany(
            "INSERT INTO llm_usage(id,thread_id,turn_id,model,source,created_at) VALUES (?,?,?,?,?,?)",
            [("a", "thread", "turn", "model", "call", "now"),
             ("b", "thread", None, "model", "call", "now")],
        )
        probes = [("turn", "call", "other"), ("turn", "call", "a"), ("none", "call", "other")]
        before = [db.execute(QUERY, probe).fetchone() for probe in probes]
        with caplog.at_level(logging.INFO, logger="infra.database_migrations"):
            migrate_193_to_194(db)
        assert "indexed_rows=1 build_ms=" in caplog.text
        assert db.execute("SELECT sql FROM sqlite_master WHERE name='idx_llm_usage_turn'").fetchone()[0] == sql
        assert [db.execute(QUERY, probe).fetchone() for probe in probes] == before
        plan = db.execute("EXPLAIN QUERY PLAN " + QUERY, probes[0]).fetchall()
        assert any("SEARCH llm_usage USING INDEX idx_llm_usage_turn" in row[-1] for row in plan)
        migrate_193_to_194(db)


def test_runner_upgrades_193_once():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        db.execute("DROP INDEX idx_llm_usage_turn")
        db.execute("PRAGMA user_version=193")
        db.commit()
        assert MIGRATIONS[193] is migrate_193_to_194
        assert migrate_to_current(db, 194).migrated
        assert db.execute("PRAGMA user_version").fetchone()[0] == 194
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='idx_llm_usage_turn'").fetchone()
        assert not migrate_to_current(db, 194).migrated


def test_migration_skips_missing_table_and_does_not_commit():
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_193_to_194(db)
        db.execute("CREATE TABLE llm_usage(id TEXT, turn_id TEXT)")
        db.execute("BEGIN")
        migrate_193_to_194(db)
        db.rollback()
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='idx_llm_usage_turn'").fetchone() is None


BINDING = dict(zip(PLAN_FIELDS, ("plan", "node", "attempt", "commitment", "execution"), strict=True))


def _attribution_steps(earlier_calls: int) -> int:
    """SQLite steps to attribute one Turn's two calls in a thread with ``earlier_calls`` behind them."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        calls: list[tuple[str, str, str | None]] = [(f"old-{n}", "thread", f"old-{n}") for n in range(earlier_calls)]
        calls += [("a", "thread", "turn"), ("b", "thread", "turn"), ("c", "other", "turn"), ("d", "thread", None)]
        db.executemany(
            "INSERT INTO llm_usage(id,thread_id,turn_id,model,source,created_at) VALUES (?,?,?,'model','call','now')",
            calls,
        )
        steps = 0

        def count() -> int:
            nonlocal steps
            steps += 1
            return 0

        db.set_progress_handler(count, 1)
        attribute_unbound_turn_usage(db, thread_id="thread", turn_id="turn", binding=BINDING)
        db.set_progress_handler(None, 0)
        bound = db.execute("SELECT id,plan_node_id FROM llm_usage WHERE plan_id IS NOT NULL ORDER BY id").fetchall()
        assert [tuple(row) for row in bound] == [("a", "node"), ("b", "node")]
        return steps


def test_attributing_a_turn_reads_that_turns_calls_not_the_threads_history():
    """It runs under the write lock whenever a task is selected mid-Turn."""
    assert _attribution_steps(3_000) <= _attribution_steps(30) + 20
