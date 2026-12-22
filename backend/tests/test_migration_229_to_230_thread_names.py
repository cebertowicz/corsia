"""Schema 229 -> 230: stored session-named objects carry thread names on every database.

``infra.usage_schema`` declares ``idx_llm_usage_thread`` and ``infra.schema`` declares
``idx_artifact_reconcile_receipts_thread``, ``idx_active_turns_thread`` and, with
``infra.delivery_foundation_schema``, the three ``messages`` thread indexes; a database built
before 230 carries each of them under a ``session`` name. SQLite has no ``RENAME INDEX``, so the step
drops the old name and creates the new one. The ``corsia_agent_thread_id`` settings row likewise
stores its designation under ``session_id`` at 229 where a fresh install writes ``thread_id``, and
the step re-keys that one row. These cases hold that a fresh database declares each new index name
and not the old one, that an upgraded database ends with the fresh index's own stored text, that a
second run changes nothing, that a database without the table is left alone, that a canonical dev
schema taken through the ladder ends with the same indexes a fresh database has on the ledger and
on the receipts and messages tables, that the reads which force one of these indexes by name still
seek it after the upgrade, and that the designation row is re-keyed for the shapes the 229 writer
produced, left byte for byte for every other value, and readable by the decoder after the run.

The names and the stored shapes are written out here rather than imported from the step or the
writer: a test that reads them from the modules it tests follows those modules' mistakes instead
of failing on them.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from api.audit_tool_results import read_tool_results
from infra.audit_plan_activity import _activity_daily
from infra.corsia_agent import CorsiaAgentSettingError, get_corsia_agent
from infra.database_migrations import migrate_to_current
from infra.migration_229_to_230_thread_names import migrate_229_to_230
from infra.schema import SCHEMA_SQL, SCHEMA_VERSION
from jobs.machinery_cost import TOOL_ROWS_SQL
from tests.test_migration_224_to_225_declared_indexes import _canonical_78

THREAD = "idx_llm_usage_thread"
SESSION = "idx_llm_usage_session"
#: The old index as ``infra.usage_schema`` declared it at 229.
OLD_DECLARED = (
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_session\n"
    "        ON llm_usage(thread_id, created_at)"
)
RECEIPTS = "idx_artifact_reconcile_receipts_thread"
RECEIPTS_SESSION = "idx_artifact_reconcile_receipts_session"
#: The receipts index as ``infra.schema`` declared it at 229, ``DESC`` and all.
OLD_RECEIPTS_DECLARED = (
    "CREATE INDEX IF NOT EXISTS idx_artifact_reconcile_receipts_session\n"
    "        ON artifact_reconcile_receipts(thread_id, created_at DESC)"
)
RECEIPTS_TABLE = "artifact_reconcile_receipts"
ACTIVE_TURNS = "idx_active_turns_thread"
ACTIVE_TURNS_SESSION = "idx_active_turns_session"
#: The active-turns index as ``infra.schema`` declared it at 229, and as step 224 -> 225 creates it.
OLD_ACTIVE_TURNS_DECLARED = (
    "CREATE INDEX IF NOT EXISTS idx_active_turns_session ON active_turns(thread_id)"
)
#: The three ``messages`` indexes as 229 declared them: new name, old name, old declaration.
MESSAGES = (
    ("idx_messages_thread", "idx_messages_session",
     "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(thread_id, created_at)"),
    ("idx_messages_thread_seq", "idx_messages_session_seq",
     "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_seq\n        ON messages(thread_id, seq)"),
    ("idx_messages_id_thread", "idx_messages_id_session",
     "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_id_session\n        ON messages(id, thread_id)"),
)


def _fresh() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA_SQL)
    return db


def _index_sql(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
    return None if row is None else row[0]


def _ledger_indexes(db: sqlite3.Connection) -> set[str]:
    return {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='llm_usage'")
    }


def _indexes_on(db: sqlite3.Connection, table: str) -> set[str]:
    return {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?", (table,)
        )
    }


def _as_229(db: sqlite3.Connection, new: str, old: str, declared_old: str) -> str:
    """Put one of the indexes back on the name 229 carried, and return the fresh definition.

    The returned text is what the fresh declaration stores, which is what an upgraded database
    must end with.
    """
    declared = _index_sql(db, new)
    assert declared is not None
    db.execute(f"DROP INDEX {new}")
    db.execute(declared_old)
    assert _index_sql(db, old) is not None
    return declared


def test_llm_usage_a_fresh_database_has_the_thread_index_and_not_the_session_one() -> None:
    with closing(_fresh()) as db:
        assert _index_sql(db, THREAD) is not None
        assert _index_sql(db, SESSION) is None


def test_llm_usage_an_upgraded_database_gets_the_fresh_index_in_the_declared_definition() -> None:
    db = _fresh()
    declared = _index_sql(db, THREAD)
    assert declared is not None
    # The database as 229 left it: the same index under its old name.
    db.execute(f"DROP INDEX {THREAD}")
    db.execute(OLD_DECLARED)
    assert _index_sql(db, SESSION) is not None

    migrate_229_to_230(db)

    assert _index_sql(db, SESSION) is None
    # Raw strings, no normalizing: SQLite stores the statement as written, so this compares the
    # step's frozen copy with the declaration's own whitespace and line break.
    assert _index_sql(db, THREAD) == declared


def test_llm_usage_a_second_run_changes_nothing() -> None:
    db = _fresh()
    migrate_229_to_230(db)
    before = list(db.iterdump())
    migrate_229_to_230(db)
    assert list(db.iterdump()) == before


def test_llm_usage_a_database_without_the_ledger_is_left_alone() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        migrate_229_to_230(db)
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name IN (?, ?)", (THREAD, SESSION)).fetchone() is None


def test_llm_usage_a_canonical_database_upgraded_to_head_has_the_same_indexes_as_a_fresh_one() -> None:
    with closing(_canonical_78()) as db, closing(_fresh()) as fresh:
        migrate_to_current(db, SCHEMA_VERSION)
        assert _ledger_indexes(db) == _ledger_indexes(fresh)


def test_artifact_receipts_a_fresh_database_has_the_thread_index_and_not_the_session_one() -> None:
    with closing(_fresh()) as db:
        assert _index_sql(db, RECEIPTS) is not None
        assert _index_sql(db, RECEIPTS_SESSION) is None


def test_artifact_receipts_an_upgraded_database_gets_the_fresh_index_in_the_declared_definition() -> None:
    db = _fresh()
    declared = _as_229(db, RECEIPTS, RECEIPTS_SESSION, OLD_RECEIPTS_DECLARED)

    migrate_229_to_230(db)

    assert _index_sql(db, RECEIPTS_SESSION) is None
    # Raw strings, no normalizing: this compares the step's frozen copy with the declaration's own
    # whitespace, line break and DESC.
    assert _index_sql(db, RECEIPTS) == declared


def test_artifact_receipts_a_second_run_changes_nothing() -> None:
    db = _fresh()
    migrate_229_to_230(db)
    before = list(db.iterdump())
    migrate_229_to_230(db)
    assert list(db.iterdump()) == before


def test_artifact_receipts_a_database_without_the_table_is_left_alone() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        migrate_229_to_230(db)
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN (?, ?)", (RECEIPTS, RECEIPTS_SESSION)
        ).fetchone() is None


def test_artifact_receipts_a_canonical_database_upgraded_to_head_has_the_same_indexes_as_a_fresh_one() -> None:
    with closing(_canonical_78()) as db, closing(_fresh()) as fresh:
        migrate_to_current(db, SCHEMA_VERSION)
        assert _indexes_on(db, RECEIPTS_TABLE) == _indexes_on(fresh, RECEIPTS_TABLE)


def test_active_turns_a_fresh_database_has_the_thread_index_and_not_the_session_one() -> None:
    with closing(_fresh()) as db:
        assert _index_sql(db, ACTIVE_TURNS) is not None
        assert _index_sql(db, ACTIVE_TURNS_SESSION) is None


def test_active_turns_an_upgraded_database_gets_the_fresh_index_in_the_declared_definition() -> None:
    db = _fresh()
    declared = _as_229(db, ACTIVE_TURNS, ACTIVE_TURNS_SESSION, OLD_ACTIVE_TURNS_DECLARED)

    migrate_229_to_230(db)

    assert _index_sql(db, ACTIVE_TURNS_SESSION) is None
    assert _index_sql(db, ACTIVE_TURNS) == declared


def test_active_turns_a_second_run_changes_nothing() -> None:
    db = _fresh()
    migrate_229_to_230(db)
    before = list(db.iterdump())
    migrate_229_to_230(db)
    assert list(db.iterdump()) == before


def test_active_turns_a_database_without_the_table_is_left_alone() -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        migrate_229_to_230(db)
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN (?, ?)", (ACTIVE_TURNS, ACTIVE_TURNS_SESSION)
        ).fetchone() is None


def test_active_turns_the_plan_activity_read_seeks_the_thread_index_after_the_upgrade() -> None:
    db = _fresh()
    db.row_factory = sqlite3.Row
    _as_229(db, ACTIVE_TURNS, ACTIVE_TURNS_SESSION, OLD_ACTIVE_TURNS_DECLARED)

    migrate_229_to_230(db)

    bounds = ("2026-01-01", "2026-02-01", "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00")
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        _activity_daily(db, "u", bounds)
    finally:
        db.set_trace_callback(None)
    # The statement the read forces the index by name, taken from the module rather than copied
    # here, so a change to it cannot leave this case passing on stale text.
    forced = [sql for sql in statements if "active_turns a INDEXED BY" in sql]
    assert len(forced) == 1
    # The trace callback hands back the statement with its parameters substituted, so it takes none.
    plan = db.execute("EXPLAIN QUERY PLAN " + forced[0]).fetchall()
    detail = " ".join(str(row[3]) for row in plan)
    assert "USING INDEX idx_active_turns_thread" in detail


def _messages_at_229() -> tuple[sqlite3.Connection, dict[str, str]]:
    """A database with all three ``messages`` indexes under their 229 names, and two messages."""
    db = _fresh()
    declared = {new: _as_229(db, new, old, sql) for new, old, sql in MESSAGES}
    db.execute("INSERT INTO threads (id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES ('t-1','u','T','m',3,'2026-01-02T00:00:00','2026-01-02T00:00:00')")
    db.executemany(
        "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) "
        "VALUES (?,'t-1','tool','r','{\"tool_name\":\"read_file\"}','2026-01-02T00:00:01',?)",
        [("m-1", 1), ("m-2", 2)])
    return db, declared


def test_messages_a_fresh_database_has_the_thread_indexes_and_not_the_session_ones() -> None:
    with closing(_fresh()) as db:
        assert all(_index_sql(db, new) for new, _, _ in MESSAGES)
        assert [old for _, old, _ in MESSAGES if _index_sql(db, old)] == []


def test_messages_an_upgraded_database_gets_the_fresh_indexes_and_keeps_its_rows() -> None:
    db, declared = _messages_at_229()
    rows = db.execute("SELECT * FROM messages ORDER BY id").fetchall()

    migrate_229_to_230(db)

    assert [old for _, old, _ in MESSAGES if _index_sql(db, old)] == []
    # Raw strings, no normalizing: the frozen copies against the declarations' own whitespace.
    assert {new: _index_sql(db, new) for new, _, _ in MESSAGES} == declared
    assert db.execute("SELECT * FROM messages ORDER BY id").fetchall() == rows and len(rows) == 2
    with pytest.raises(sqlite3.IntegrityError, match="messages.thread_id, messages.seq"):
        db.execute("UPDATE messages SET seq=1 WHERE id='m-2'")


def test_messages_a_second_run_changes_nothing() -> None:
    db, _ = _messages_at_229()
    migrate_229_to_230(db)
    before = list(db.iterdump())
    migrate_229_to_230(db)
    assert list(db.iterdump()) == before


def test_messages_a_canonical_database_upgraded_to_head_has_the_same_indexes_as_a_fresh_one() -> None:
    with closing(_canonical_78()) as db, closing(_fresh()) as fresh:
        migrate_to_current(db, SCHEMA_VERSION)
        assert _indexes_on(db, "messages") == _indexes_on(fresh, "messages")


def test_messages_the_reads_that_force_an_index_refuse_the_old_name_and_seek_the_new_one() -> None:
    db, _ = _messages_at_229()
    db.row_factory = sqlite3.Row
    window = ("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00")
    tool_rows = ("t-1", "2026-01-01", "2026-02-01")
    with pytest.raises(sqlite3.OperationalError, match="no such index: idx_messages_thread"):
        read_tool_results(db, "u", *window, 10)
    with pytest.raises(sqlite3.OperationalError, match="no such index: idx_messages_thread"):
        db.execute(TOOL_ROWS_SQL, tool_rows)

    migrate_229_to_230(db)

    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        assert read_tool_results(db, "u", *window, 10)[0]["totals"]["calls"] == 2
        assert len(db.execute(TOOL_ROWS_SQL, tool_rows).fetchall()) == 2
    finally:
        db.set_trace_callback(None)
    # Taken from the reads as they ran, so a change to either cannot leave this on stale text.
    forced = [sql for sql in statements if "messages INDEXED BY" in sql]
    assert len(forced) == 2
    for sql in forced:
        detail = " ".join(str(row[3]) for row in db.execute("EXPLAIN QUERY PLAN " + sql))
        assert "USING INDEX idx_messages_thread (thread_id=?" in detail, detail


SETTING = "corsia_agent_thread_id"


def _designation_db(stored: str | None) -> sqlite3.Connection:
    """A fresh database as 229 left it, holding one designation row (or none).

    The row factory is the one ``infra.corsia_agent`` reads settings with.
    """
    db = _fresh()
    db.row_factory = sqlite3.Row
    if stored is not None:
        db.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?)",
            (SETTING, stored, "t"),
        )
    return db


def _stored_setting(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT value FROM settings WHERE key=?", (SETTING,)).fetchone()
    return None if row is None else row["value"]


def test_corsia_agent_a_designated_thread_is_rekeyed_and_readable() -> None:
    db = _designation_db(json.dumps({"session_id": "agent-1"}))
    with closing(db):
        migrate_229_to_230(db)
        assert _stored_setting(db) == json.dumps({"thread_id": "agent-1"})
        assert get_corsia_agent(db=db) == "agent-1"


def test_corsia_agent_a_cleared_row_is_rekeyed_and_reads_as_none() -> None:
    db = _designation_db(json.dumps({"session_id": None}))
    with closing(db):
        migrate_229_to_230(db)
        assert _stored_setting(db) == json.dumps({"thread_id": None})
        assert get_corsia_agent(db=db) is None


def test_corsia_agent_a_missing_row_stays_missing() -> None:
    db = _designation_db(None)
    with closing(db):
        migrate_229_to_230(db)
        assert _stored_setting(db) is None


@pytest.mark.parametrize(
    "stored",
    [
        pytest.param("not json", id="malformed-json"),
        pytest.param("[1]", id="non-object-json"),
        pytest.param(json.dumps({"session_id": 5}), id="non-string-id"),
        pytest.param(json.dumps({"session_id": "  "}), id="blank-id"),
        pytest.param(json.dumps({"session_id": "a", "x": 1}), id="extra-key"),
    ],
)
def test_corsia_agent_an_invalid_shape_is_left_byte_for_byte_and_still_raises(
    stored: str,
) -> None:
    db = _designation_db(stored)
    with closing(db):
        migrate_229_to_230(db)
        assert _stored_setting(db) == stored
        with pytest.raises(CorsiaAgentSettingError, match="CORSIA agent"):
            get_corsia_agent(db=db)


def test_corsia_agent_a_second_run_changes_nothing() -> None:
    db = _designation_db(json.dumps({"session_id": "agent-1"}))
    with closing(db):
        migrate_229_to_230(db)
        before = list(db.iterdump())
        migrate_229_to_230(db)
        assert list(db.iterdump()) == before
