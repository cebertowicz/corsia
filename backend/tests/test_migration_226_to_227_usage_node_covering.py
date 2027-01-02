"""Schema 226 -> 227: the covering index the per-task usage read is planned against.

``api.measurement_model_cost.MODEL_GROUPS_SQL`` forces the index by name, so a database without it
refuses with ``no such index`` rather than reading slowly. This holds that every upgraded database
gets it, in the definition ``infra.usage_schema`` declares, and that a second run does nothing.
"""
from __future__ import annotations

import sqlite3

from infra.migration_226_to_227_usage_node_covering import CREATE_INDEX, INDEX, migrate_226_to_227
from infra.schema import SCHEMA_SQL


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA_SQL)
    return db


def test_an_upgraded_database_gains_the_index_in_the_declared_definition() -> None:
    db = _fresh()
    db.execute(f"DROP INDEX {INDEX}")
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (INDEX,)).fetchone() is None

    migrate_226_to_227(db)

    # SQLite stores the statement without ``IF NOT EXISTS``.
    stored = " ".join(db.execute("SELECT sql FROM sqlite_master WHERE name=?", (INDEX,)).fetchone()[0].split())
    declared = " ".join(CREATE_INDEX.replace("IF NOT EXISTS ", "").split())
    assert stored == declared


def test_a_second_run_changes_nothing() -> None:
    db = _fresh()
    migrate_226_to_227(db)
    before = list(db.iterdump())
    migrate_226_to_227(db)
    assert list(db.iterdump()) == before


def test_a_database_without_the_ledger_is_left_alone() -> None:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    migrate_226_to_227(db)
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (INDEX,)).fetchone() is None