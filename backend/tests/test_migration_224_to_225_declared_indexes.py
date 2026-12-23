"""Schema 224 -> 225: an upgraded database carries the four indexes only ``SCHEMA_SQL`` declared.

The database here is the frozen canonical dev schema 78 taken through the real migration ladder.
No migration creates these four, so a database that lacks one has no path to it; the fixture
has them removed first to stand for such an install (why a real one lacked ``idx_threads_user``
is not established). The two active-turn partial indexes ``SCHEMA_SQL`` also declares are created
by steps 9 -> 10 and 13 -> 14, so they are not part of this step and not removed here.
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
from infra.migration_224_to_225_declared_indexes import migrate_224_to_225
from infra.schema import SCHEMA_VERSION
from tests.v041_database import v041_database

_FIXTURE = Path(__file__).parent / "fixtures" / "canonical_dev78.sql"
_DIGEST = "2cf7e22968d668eed6de7232ccb63f9efb7a6e0c4e026d816780ec9d1634544c"
_THREADS = "idx_threads_user"
_MESSAGES = "idx_messages_thread"
_ACTIVE_TURNS = "idx_active_turns_thread"
_FOUR = (_MESSAGES, "idx_messages_turn_calls", _THREADS, _ACTIVE_TURNS)
#: The names the frozen canonical fixture carries, and step 224 -> 225 creates, for the indexes
#: step 229 -> 230 renames: a database holds the old names until the ladder reaches 230.
_FROM_FIXTURE = {_MESSAGES: "idx_messages_session", _ACTIVE_TURNS: "idx_active_turns_session"}
_WINDOW = ("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00")


def _canonical_78() -> sqlite3.Connection:
    source = _FIXTURE.read_bytes()
    assert hashlib.sha256(source).hexdigest() == _DIGEST
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == 78
    return db


def _index_sql(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
    return None if row is None else row[0]


def _upgraded_without(names: tuple[str, ...], target: int) -> sqlite3.Connection:
    db = v041_database()
    for name in names:
        db.execute(f"DROP INDEX {_FROM_V041.get(name, name)}")
    db.commit()
    migrate_to_current(db, target)
    return db


def _seed_one_tool_result(db: sqlite3.Connection) -> None:
    db.execute("INSERT INTO threads (id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES ('t-1','u','T','m',2,'2026-01-02T00:00:00','2026-01-02T00:00:00')")
    db.execute("INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) VALUES "
               "('m-1','t-1','tool','r','{\"tool_name\":\"read_file\",\"tool_result_byte_count\":7}',"
               "'2026-01-02T00:00:01',1)")


def _fresh_definitions() -> dict[str, str | None]:
    with closing(sqlite3.connect(":memory:")) as fresh:
        initialize_schema(fresh)
        return {name: _index_sql(fresh, name) for name in _FOUR}


_FROM_V041 = {_MESSAGES: "idx_messages_session", _ACTIVE_TURNS: "idx_active_turns_session"}


def test_migration_is_wired_at_the_current_version() -> None:
    assert SCHEMA_VERSION == 230 and MIGRATIONS[224] is migrate_224_to_225


def test_database_without_the_threads_index_refuses_tool_results_before_the_step() -> None:
    db = _upgraded_without(_FOUR, 224)
    assert [name for name in _FOUR if _index_sql(db, name)] == []
    with pytest.raises(sqlite3.OperationalError, match="no such index: idx_threads_user"):
        read_tool_results(db, "u", *_WINDOW, 10)


def test_step_restores_all_four_with_the_declared_definitions_and_the_read_runs() -> None:
    declared = _fresh_definitions()
    assert all(declared.values())
    db = _upgraded_without(_FOUR, SCHEMA_VERSION)
    assert {name: _index_sql(db, name) for name in _FOUR} == declared
    _seed_one_tool_result(db)
    assert read_tool_results(db, "u", *_WINDOW, 10)[0]["totals"]["calls"] == 1


def test_database_missing_only_the_messages_index_refuses_until_the_ladder_restores_it() -> None:
    db = _upgraded_without((_MESSAGES,), 224)
    assert _index_sql(db, _THREADS)
    with pytest.raises(sqlite3.OperationalError, match="no such index: idx_messages_thread"):
        read_tool_results(db, "u", *_WINDOW, 10)
    migrate_224_to_225(db)
    assert _index_sql(db, _FROM_V041[_MESSAGES]) == (
        "CREATE INDEX idx_messages_session ON messages(thread_id, created_at)")
    migrate_to_current(db, SCHEMA_VERSION)
    assert _index_sql(db, _FROM_V041[_MESSAGES]) is None
    assert _index_sql(db, _MESSAGES) == _fresh_definitions()[_MESSAGES]
    _seed_one_tool_result(db)
    assert read_tool_results(db, "u", *_WINDOW, 10)[0]["totals"]["calls"] == 1


def test_running_it_twice_is_harmless_and_a_table_lacking_the_columns_is_skipped() -> None:
    db = _upgraded_without(_FOUR, SCHEMA_VERSION)
    first = {name: _index_sql(db, name) for name in _FOUR}
    migrate_224_to_225(db)
    assert {name: _index_sql(db, name) for name in _FOUR} == first
    with closing(sqlite3.connect(":memory:")) as partial:
        migrate_224_to_225(partial)
        partial.execute("CREATE TABLE threads (id TEXT PRIMARY KEY)")
        partial.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, thread_id TEXT)")
        partial.execute("CREATE TABLE active_turns (turn_order INTEGER PRIMARY KEY)")
        migrate_224_to_225(partial)
        assert partial.execute("SELECT count(*) FROM sqlite_master WHERE type='index' "
                               "AND name NOT LIKE 'sqlite_%'").fetchone()[0] == 0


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


def test_every_index_a_read_forces_exists_after_the_oldest_accepted_upgrade() -> None:
    names = _named_in_production()
    assert set(_FOUR) <= names
    db = v041_database(version=SCHEMA_VERSION)
    assert sorted(name for name in names if _index_sql(db, name) is None) == []
