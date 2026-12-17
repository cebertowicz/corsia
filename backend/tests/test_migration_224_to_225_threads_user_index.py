"""Schema 224 -> 225: an upgraded database carries ``idx_threads_user``, which only SCHEMA_SQL declared.

The database here is the frozen canonical dev schema 78 taken through the real migration ladder.
A database created before the index was declared has no copy of it, and no migration creates
it, so the fixture has the index removed first: the state an install in that position is in.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from api.audit_tool_results import read_tool_results
from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_224_to_225_threads_user_index import migrate_224_to_225
from infra.schema import SCHEMA_VERSION

_FIXTURE = Path(__file__).parent / "fixtures" / "canonical_dev78.sql"
_DIGEST = "2cf7e22968d668eed6de7232ccb63f9efb7a6e0c4e026d816780ec9d1634544c"
_INDEX = "idx_threads_user"
_WINDOW = ("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00")


def _canonical_78() -> sqlite3.Connection:
    source = _FIXTURE.read_bytes()
    assert hashlib.sha256(source).hexdigest() == _DIGEST
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == 78
    return db


def _index_sql(db: sqlite3.Connection, name: str = _INDEX) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
    return None if row is None else " ".join(row[0].split())


def _upgraded_without_the_index(target: int) -> sqlite3.Connection:
    db = _canonical_78()
    db.execute(f"DROP INDEX {_INDEX}")
    migrate_to_current(db, target)
    return db


def test_migration_is_wired_at_the_current_version() -> None:
    assert SCHEMA_VERSION == 225 and MIGRATIONS[224] is migrate_224_to_225


def test_database_without_the_index_refuses_tool_results_after_the_old_ladder() -> None:
    db = _upgraded_without_the_index(224)
    assert _index_sql(db) is None
    with pytest.raises(sqlite3.OperationalError, match="no such index: idx_threads_user"):
        read_tool_results(db, "u", *_WINDOW, 10)


def test_step_creates_exactly_the_declared_index_and_the_read_runs() -> None:
    db = _upgraded_without_the_index(SCHEMA_VERSION)
    with closing(sqlite3.connect(":memory:")) as fresh:
        initialize_schema(fresh)
        declared = _index_sql(fresh)
    assert declared and _index_sql(db) == declared
    db.execute("INSERT INTO threads (id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES ('t-1','u','T','m',2,'2026-01-02T00:00:00','2026-01-02T00:00:00')")
    db.execute("INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) VALUES "
               "('m-1','t-1','tool','r','{\"tool_name\":\"read_file\",\"tool_result_byte_count\":7}',"
               "'2026-01-02T00:00:01',1)")
    rows = read_tool_results(db, "u", *_WINDOW, 10)
    assert rows[0]["totals"]["calls"] == 1, rows


def test_running_it_twice_is_harmless_and_a_threadless_database_is_skipped() -> None:
    db = _upgraded_without_the_index(SCHEMA_VERSION)
    first = _index_sql(db)
    migrate_224_to_225(db)
    assert _index_sql(db) == first
    with closing(sqlite3.connect(":memory:")) as empty:
        migrate_224_to_225(empty)
        assert empty.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        empty.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
        migrate_224_to_225(empty)
        assert _index_sql(empty) is None


def _named_in_production() -> set[str]:
    root = Path(__file__).resolve().parents[1]
    pattern = re.compile(r"INDEXED BY (idx_[a-z_0-9]+)")
    names: set[str] = set()
    for path in root.rglob("*.py"):
        relative = path.relative_to(root).parts
        if relative[0] in {"tests", ".venv"} or path.name.startswith("migration_"):
            continue
        names.update(pattern.findall(path.read_text(encoding="utf-8")))
    return names


def test_every_index_a_read_forces_exists_after_the_ladder_from_the_oldest_canonical_schema() -> None:
    names = _named_in_production()
    assert _INDEX in names and "idx_messages_session" in names
    db = _canonical_78()
    migrate_to_current(db, SCHEMA_VERSION)
    assert sorted(name for name in names if _index_sql(db, name) is None) == []
