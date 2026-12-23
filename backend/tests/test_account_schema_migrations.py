"""The account schema migrations, replayed against canonical database shapes.

Pins: the v81/v82/v83 account migrations, the precursor and cleanup migrations and the
deployed-v80 upgrade, each compared to a frozen canonical fixture rather than a hand-written
expectation."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3

import pytest

from connections.harness_usage import stored_usage
from connections.vendor_accounts import get_account, record_auth_cleanup
from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current, MigrationError, MIGRATIONS
from infra.migration_166_to_167_uniform_signin import migrate_166_to_167
from infra.migration_78_to_79_stored_names import scan_stored_names
from infra.migration_79_to_80_bulletins import migrate_79_to_80
from infra.migration_80_to_81_vendor_accounts import migrate_80_to_81
from infra.migration_81_to_82_vendor_policy import migrate_81_to_82
from infra.schema import SCHEMA_VERSION
from stored_names_fixtures import (
    dead_letter,
    DEAD_LETTER_SEED,
    derived,
    HISTORY,
    installed_metadata,
    message,
    NEW,
    OLD,
    raw_metadata,
    restart_registration,
    RESTART_SEED,
    RESTART_TURN,
    THREAD_ID,
    usage_metadata,
)
from tests.v041_database import assert_upgrade_matches_fresh, database_shape, fresh_database, V041_VERSION, v041_database
from vendor_account_fixtures import accounts, claude, default_id, KEY  # noqa: F401


def _shape(db, table):
    columns = sorted(tuple(row)[1:] for row in db.execute(f"PRAGMA table_info({table})"))
    foreign_keys = sorted(tuple(row)[2:] for row in db.execute(f"PRAGMA foreign_key_list({table})"))
    indexes = sorted((row[1], row[2], row[3], row[4]) for row in db.execute(f"PRAGMA index_list({table})"))
    return columns, foreign_keys, indexes


_LADDER_END = 166  # the last step before 166 -> 167, which converts every ambient account to account-owned homes
_LEGACY_POLICY_TABLES = ("project_vendor_accounts", "thread_vendor_account_holds")
_CURRENT_POLICY_TABLES = ("provider_policies", "project_policy_overrides", "thread_vendor_account_holds")


def _legacy_78(path):
    """Seed only historical rows on the frozen canonical v78 schema."""
    with closing(sqlite3.connect(path)) as db:
        _precursor(db, 78)
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES ('proj','Project','t0','t0')")
        db.execute("INSERT INTO threads(id,user_id,model,created_at,updated_at) "
                   "VALUES ('legacy','test-user','codex/gpt-5.6-terra','t0','t0')")
        db.commit()


def _snapshot(db):
    return {
        "connections": db.execute("SELECT id,provider FROM connections ORDER BY id").fetchall(),
        "threads": db.execute("SELECT id,model FROM threads ORDER BY id").fetchall(),
        "projects": db.execute("SELECT id,name FROM projects ORDER BY id").fetchall(),
    }


# Genuine canonical79 plus the unchanged accepted 3f26c286 schema80/81 DDL.
# Composition applies deployed bulletin79→80 first, then that account DDL at81/82.
# This predecessor is not a fresh schema83 database relabelled as schema82.
def canonical82():
    source = (Path(__file__).parent / 'fixtures' / 'canonical_dev79.sql').read_bytes()
    assert hashlib.sha256(source).hexdigest() == '978b0c5d0856ba71219d19b273482c1b4a91363c378fc41a1326a0caabcd1615'
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript(source.decode())
    assert db.execute('PRAGMA user_version').fetchone()[0] == 79
    migrate_79_to_80(db)
    migrate_80_to_81(db)
    migrate_81_to_82(db)
    db.execute('PRAGMA user_version=82')
    db.commit()
    assert 'switch_on_limit' not in [row['name'] for row in db.execute('PRAGMA table_info(project_vendor_accounts)')]
    return db


def policy_shape(db):
    return [tuple(row) for row in db.execute('PRAGMA table_info(project_vendor_accounts)')]


def populated_policy(db):
    db.execute("INSERT INTO projects(id,name,path,created_at,updated_at) VALUES ('p','P','/synthetic','t','t')")
    db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) VALUES ('c','cli','codex','{}','t','t')")
    for identity in ('a', 'b'):
        db.execute("INSERT INTO vendor_accounts(id,connection_id,name,is_default,state,created_at,updated_at) "
                   "VALUES (?,'c',?,0,'signed_in','t','t')", (identity, identity))
    db.execute("INSERT INTO project_vendor_accounts(project_id,provider,allowlist_json,default_account_id,revision) "
               "VALUES ('p','codex','[\"b\",\"a\"]','a',7)")
    db.commit()
    return [tuple(row) for row in db.execute('SELECT * FROM project_vendor_accounts')]


def unrelated_rows(db):
    return {table: [tuple(row) for row in db.execute(f'SELECT * FROM {table}')]
            for table in ('projects', 'connections', 'vendor_accounts')}


_CANONICAL_DEV78_PATH = Path(__file__).parent / "fixtures" / "canonical_dev78.sql"


_DIGEST = "2cf7e22968d668eed6de7232ccb63f9efb7a6e0c4e026d816780ec9d1634544c"


_OLD_ACCOUNT = """
CREATE TABLE vendor_accounts (
 id TEXT PRIMARY KEY, connection_id TEXT NOT NULL REFERENCES connections(id),
 name TEXT NOT NULL CHECK(length(trim(name))>0), source_home TEXT, runtime_home TEXT,
 is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0,1)),
 state TEXT NOT NULL DEFAULT 'signed_out' CHECK(state IN ('legacy','signed_in','signed_out','removed')),
 revision INTEGER NOT NULL DEFAULT 0,
 identity_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(identity_json)),
 discovery_json TEXT CHECK(discovery_json IS NULL OR json_valid(discovery_json)),
 usage_json TEXT CHECK(usage_json IS NULL OR json_valid(usage_json)),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, removed_at TEXT,
 CHECK((source_home IS NULL AND runtime_home IS NULL) OR
 (source_home IS NOT NULL AND runtime_home IS NOT NULL AND source_home != runtime_home))
);
"""


_RECEIPT = {"status": "failed", "cause": "vendor_logout_failed", "at": "t1"}


def _baseline(db):
    source = _CANONICAL_DEV78_PATH.read_bytes()
    assert hashlib.sha256(source).hexdigest() == _DIGEST
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == 78
    assert db.execute("SELECT name FROM sqlite_master WHERE name='vendor_accounts'").fetchone() is None
    assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'outcome_event%'")} == {
        "outcome_events", "outcome_event_counters"}
    assert len(db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'idx_measurement_%'").fetchall()) == 4


def _checks(sql):
    result = []
    for match in re.finditer(r"CHECK\s*\(", sql, re.I):
        start, depth, end = match.end(), 1, match.end()
        while depth:
            depth += (sql[end] == "(") - (sql[end] == ")")
            end += 1
        result.append(re.sub(r"\s+", "", sql[start:end - 1]).lower())
    return sorted(result)


def _synthetic_preexisting(db):
    _baseline(db)
    db.executescript(_OLD_ACCOUNT)
    db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) "
               "VALUES ('c','cli','codex','{}','t0','t0')")
    for index, state in enumerate(("legacy", "signed_in", "signed_out", "removed")):
        identity = {"email": f"synthetic-{index}", "hint": "keep", "auth_cleanup": _RECEIPT}
        db.execute("INSERT INTO vendor_accounts(id,connection_id,name,is_default,state,revision,identity_json,"
                   "discovery_json,usage_json,created_at,updated_at,removed_at) VALUES (?,'c',?,?,?,?,?,'{}',?,'t0','t0',?)",
                   (str(index), state, int(index == 0), state, 4, json.dumps(identity),
                    json.dumps({"version": 3, "facts": {"plan": state}, "windows": {}}), "t0" if state == "removed" else None))
    db.commit()


_FIXTURES = Path(__file__).parent / "fixtures"


_DEPLOYED80 = ("canonical_dev80_459.sql", "86ec9526498f9587aa183f2117008d08cb10541a0ccf359d9ce5d4734945daa7")


_CANONICAL79 = ("canonical_dev79.sql", "978b0c5d0856ba71219d19b273482c1b4a91363c378fc41a1326a0caabcd1615")


_BULLETIN_TABLES = {"system_bulletins", "system_bulletin_identity"}


_ACCOUNT_TABLE_SET = {"vendor_accounts", "thread_vendor_accounts", "project_vendor_accounts",
                   "thread_vendor_account_holds"}


_USAGE = {"version": 1, "facts": {"plan": "p"}}


_LEDGER = [
    ("b-pending", "system_change", "pending", None, None, None, None, None, "t1"),
    ("b-delivered", "live", "delivered", None, "delivery-1", "t2", None, None, "t2"),
    ("b-acted", "system_change", "acted", "applied", "delivery-2", "t3", "t4", None, "t4"),
    ("b-withdrawn", "live", "withdrawn", "superseded", "delivery-3", "t5", None, "t6", "t6"),
]


def _load(db: sqlite3.Connection, fixture: tuple[str, str], version: int) -> None:
    name, digest = fixture
    source = (_FIXTURES / name).read_bytes()
    assert hashlib.sha256(source).hexdigest() == digest
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == version


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def _no_future_artifacts(db: sqlite3.Connection) -> None:
    assert not _tables(db) & _ACCOUNT_TABLE_SET
    assert "vendor_account_id" not in _columns(db, "llm_usage")
    assert "vendor_account_id" not in _columns(db, "active_turns")


def _deployed80(db: sqlite3.Connection) -> None:
    """Genuine schema80 with a populated ledger, connections, a bound thread and old spend."""
    _load(db, _DEPLOYED80, 80)
    assert _BULLETIN_TABLES <= _tables(db)
    _no_future_artifacts(db)
    db.execute("INSERT INTO system_bulletin_identity(id,version,digest,files_json,reconciled_at) "
               "VALUES (1,'v1','d1','[\"a.md\"]','t0')")
    db.executemany("INSERT INTO system_bulletins(id,source,state,disposition,delivery_id,delivered_at,"
                   "acted_at,withdrawn_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", _LEDGER)
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES ('system_bulletins_enabled','true','t0')")
    db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) "
               "VALUES ('c-codex','cli','codex',?,'t0','t0')",
               (json.dumps({"binary": "/bin/synthetic", "usage": _USAGE}),))
    db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) "
               "VALUES ('c-gh','api','github','{\"owner\": \"synthetic\"}','t0','t0')")
    db.execute("INSERT INTO models(id,provider,provider_model_id,litellm_model,display_name,harness,"
               "created_at,updated_at) VALUES ('m','codex','gpt','codex/gpt','GPT','codex','t0','t0')")
    db.execute("INSERT INTO threads(id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES ('t','u','T','m',1,'t0','t0')")
    db.execute("INSERT INTO llm_usage(id,thread_id,turn_id,model,created_at) "
               "VALUES ('spend','t',NULL,'codex/gpt','t0')")


def _ledger(db: sqlite3.Connection) -> list[tuple]:
    return list(db.execute("SELECT id,source,state,disposition,delivery_id,delivered_at,acted_at,"
                           "withdrawn_at,updated_at FROM system_bulletins ORDER BY id"))


def _ddl(db: sqlite3.Connection, names: set[str]) -> dict[str, str]:
    return {name: sql for name, sql in db.execute("SELECT name,sql FROM sqlite_master") if name in names}


_FROZEN = {
    78: ("canonical_dev78.sql", "2cf7e22968d668eed6de7232ccb63f9efb7a6e0c4e026d816780ec9d1634544c"),
    79: ("canonical_dev79.sql", "978b0c5d0856ba71219d19b273482c1b4a91363c378fc41a1326a0caabcd1615"),
}


_ACCOUNT_TABLE_ORDER = ("vendor_accounts", "thread_vendor_accounts", "project_vendor_accounts",
                   "thread_vendor_account_holds")


def _precursor(db: sqlite3.Connection, version: int) -> None:
    name, digest = _FROZEN[version]
    source = (_FIXTURES / name).read_bytes()
    assert hashlib.sha256(source).hexdigest() == digest
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == version
    assert not _tables(db) & set(_ACCOUNT_TABLE_ORDER)
    db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) "
               "VALUES ('c','cli','codex',?,'t0','t0')",
               (json.dumps({"binary": "/bin/synthetic", "usage": _USAGE}),))
    db.execute("INSERT INTO threads (id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES (?,'u','T',NULL,9,'t0','t0')", (THREAD_ID,))
    db.execute("INSERT INTO llm_usage(id,thread_id,turn_id,model,created_at) "
               "VALUES ('u',?,NULL,'native/synthetic','t0')", (THREAD_ID,))


def _former_names(db: sqlite3.Connection) -> None:
    """Rows every stored-names owner converts, beside rows that only mention the name."""
    message(db, "m-installed", installed_metadata(OLD), seq=1)
    message(db, "m-usage", usage_metadata(OLD), seq=2)
    message(db, "m-raw", raw_metadata(OLD), seq=3)
    for message_id, metadata in HISTORY.items():
        message(db, message_id, metadata)
    dead_letter(db, derived(OLD, DEAD_LETTER_SEED, "delivery-old"), "delivery-old")
    restart_registration(db, derived(OLD, RESTART_SEED, f"external:{THREAD_ID}:{RESTART_TURN}"),
                         RESTART_TURN, "pending")


def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _object_sql(sql) -> str:
    """The text of a trigger, view or index, normalized for a fresh-vs-upgraded compare.

    Only whitespace and ``IF NOT EXISTS`` are normalized away: a fresh install and an
    upgrade step write the same object with and without it. Everything else is compared
    as written, so a stale body or a missing clause fails.
    """
    text = " ".join(sql.split())
    return " ".join(text.replace("IF NOT EXISTS", " ").split())


def _whole_database_shape(db: sqlite3.Connection) -> dict:
    result: dict[object, object] = {}
    for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        columns = sorted(tuple(row)[1:] for row in db.execute(f'PRAGMA table_info("{name}")'))
        fks = sorted(tuple(row)[2:] for row in db.execute(f'PRAGMA foreign_key_list("{name}")'))
        indexes = sorted(tuple(row)[1:] for row in db.execute(f'PRAGMA index_list("{name}")'))
        result[name] = columns, fks, indexes, _checks(sql)
    # Triggers, views and the SQL of every explicit index: a table's columns, keys and
    # index list say nothing about them, so an upgrade that leaves a stale trigger body
    # or drops a view would otherwise pass. Tuple keys cannot collide with a table name,
    # and an index built by a UNIQUE or PRIMARY KEY has no SQL of its own to compare.
    for name, tbl_name, sql in db.execute("SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger'"):
        result["trigger", name] = tbl_name, _object_sql(sql)
    for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='view'"):
        result["view", name] = _object_sql(sql)
    for name, tbl_name, sql in db.execute(
            "SELECT name,tbl_name,sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"):
        result["index", name] = tbl_name, _object_sql(sql)
    return result


def _metadata(db: sqlite3.Connection) -> dict[str, str | None]:
    return dict(db.execute("SELECT id, metadata FROM messages"))


def _converted_source(db: sqlite3.Connection) -> None:
    # 166 -> 167 leaves no account signed in, which is what makes the source need sign-in;
    # the connection row itself is left as it was.
    status, config = db.execute("SELECT status,config FROM connections").fetchone()
    assert (status, json.loads(config)) == ("available", {"binary": "/bin/synthetic"})
    assert db.execute("SELECT COUNT(*) FROM vendor_accounts WHERE state='signed_in'").fetchone() == (0,)


def _accounts_adopted(db: sqlite3.Connection) -> None:
    # The uniform sign-in upgrade (166 -> 167) clears an adopted row's usage with its comparison and discovery.
    assert db.execute("SELECT usage_json FROM vendor_accounts").fetchone() == (None,)
    assert db.execute("SELECT auth_cleanup_json FROM vendor_accounts").fetchall() == [(None,)]
    _converted_source(db)
    assert db.execute("SELECT vendor_account_id FROM llm_usage WHERE id='u'").fetchone() == (None,)
    for table in _CURRENT_POLICY_TABLES:
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


_ACCOUNT_TABLES = ("vendor_accounts", "thread_vendor_accounts", "vendor_account_billing_revisions",
                   "vendor_account_billing_facts", *_CURRENT_POLICY_TABLES)


_STORED_USAGE = {
    "version": 1,
    "windows": {"claude-code:five_hour:account": {"used_percent": 38, "observed_at": "2026-09-30T00:00:00Z"}},
    "facts": {"subscription_type": "max"},
    "vendor_verdicts": {"null": {"state": "limited", "observed_at": "2026-09-30T00:00:00Z"},
                        "opus": {"state": "allowed", "observed_at": "2026-09-30T01:00:00Z"}},
    "last_check": {"outcome": "unknown", "error": "test timeout"},
}


def _own_account(db, identity, connection="c-codex", state="signed_in", **columns):
    """An account on its own homes, the kind the sign-in step leaves alone."""
    row = {"id": identity, "connection_id": connection, "name": identity, "state": state,
           "source_home": f"/synthetic/{identity}/source", "runtime_home": f"/synthetic/{identity}/runtime",
           "created_at": "t", "updated_at": "t", **columns}
    db.execute(f"INSERT INTO vendor_accounts({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))


def _project_policy(db):
    """A project with its own order, one account turned off and rollover on."""
    for identity in ("a", "b", "denied"):
        _own_account(db, identity)
    db.execute("INSERT INTO provider_policies(project_id,provider_key,rollover,order_json,disabled_json,revision) "
               "VALUES ('project-1','codex',1,'[\"b\", \"a\"]','[\"denied\"]',7)")
    db.execute("INSERT INTO project_policy_overrides(project_id,revision) VALUES ('project-1',7)")
    db.commit()


def _policies(db):
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")] for table in _CURRENT_POLICY_TABLES}


def _bulletins(db):
    db.execute("INSERT INTO system_bulletin_identity(id,version,digest,files_json,reconciled_at) "
               "VALUES (1,'v1','d1','[\"a.md\"]','t0')")
    db.executemany("INSERT INTO system_bulletins(id,source,state,disposition,delivery_id,delivered_at,"
                   "acted_at,withdrawn_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)", _LEDGER)
    db.commit()


def _named_thread(db):
    db.execute("INSERT INTO threads (id,user_id,title,model,next_message_seq,created_at,updated_at) "
               "VALUES (?,'u','T',NULL,9,'t0','t0')", (THREAD_ID,))


def test_an_upgrade_signs_out_ambient_accounts_once_and_keeps_usage_on_owned_ones():
    with closing(v041_database()) as db:
        db.execute("UPDATE vendor_accounts SET usage_json=? WHERE id='account-codex'", (json.dumps(_STORED_USAGE),))
        _own_account(db, "owned", "c-claude-code", usage_json=json.dumps(_STORED_USAGE))
        db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) "
                   "VALUES ('c-gh','cli','github',?,'t0','t0')", (json.dumps({"usage": _STORED_USAGE}),))
        db.commit()
        model = db.execute("SELECT model FROM threads WHERE id='thread-1'").fetchone()[0]

        result = migrate_to_current(db, SCHEMA_VERSION)

        assert (result.migrated, result.from_version, result.to_version) == (True, V041_VERSION, SCHEMA_VERSION)
        rows = {row[0]: tuple(row)[1:] for row in db.execute(
            "SELECT id,state,source_home,runtime_home,usage_json FROM vendor_accounts")}
        # A thread runs on this one, so it moves to homes of its own and waits for sign-in.
        state, source, runtime, usage = rows["account-codex"]
        assert (state, usage) == ("signed_out", None) and source and runtime and source != runtime
        # Nothing used this one.
        assert rows["account-claude-code"] == ("removed", None, None, None)
        assert rows["owned"][0] == "signed_in" and json.loads(rows["owned"][3]) == _STORED_USAGE
        assert stored_usage(provider="claude-code", db=db, account_id="owned") == {**_STORED_USAGE, "version": 3}
        assert json.loads(db.execute("SELECT config FROM connections WHERE id='c-gh'").fetchone()[0]) == {
            "usage": _STORED_USAGE}
        assert db.execute("SELECT model FROM threads WHERE id='thread-1'").fetchone()[0] == model
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO vendor_accounts(id,connection_id,name,is_default,state,created_at,updated_at) "
                       "VALUES ('duplicate','c-codex','Default',1,'legacy','t0','t0')")
        db.rollback()
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
        assert {row[0]: tuple(row)[1:] for row in db.execute(
            "SELECT id,state,source_home,runtime_home,usage_json FROM vendor_accounts")} == rows
    assert_upgrade_matches_fresh(*_ACCOUNT_TABLES)


def test_empty_fresh_schema_does_not_invent_vendor_connections():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT COUNT(*) FROM vendor_accounts").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM connections").fetchone()[0] == 0


def test_an_upgrade_keeps_connections_threads_projects_and_policies():
    with closing(v041_database()) as db:
        db.row_factory = None
        before, policies = _snapshot(db), _policies(db)
        assert all(before.values()) and policies["provider_policies"]
        for _ in range(2):
            migrate_to_current(db, SCHEMA_VERSION)
            assert _snapshot(db) == before
            assert _policies(db) == policies
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_schema_step_runs_inside_its_callers_transaction_without_committing():
    with closing(v041_database(version=173)) as db:
        assert "held_replies" not in _tables(db)
        db.execute("BEGIN")
        MIGRATIONS[173](db)
        assert "held_replies" in _tables(db)
        assert db.in_transaction
        db.execute("ROLLBACK")
        assert "held_replies" not in _tables(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 173


def test_empty_fresh_schema_has_no_policy_or_hold_rows():
    with closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(db)
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        for table in _CURRENT_POLICY_TABLES:
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_an_upgrade_keeps_a_projects_account_policy_and_matches_a_fresh_install():
    with closing(v041_database()) as db, closing(fresh_database()) as fresh:
        _project_policy(db)
        policies = _policies(db)

        result = migrate_to_current(db, SCHEMA_VERSION)

        assert (result.migrated, result.from_version, result.to_version) == (True, V041_VERSION, SCHEMA_VERSION)
        assert _policies(db) == policies
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert database_shape(db) == database_shape(fresh)
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated


def test_an_upgraded_policy_still_picks_the_turns_account_and_denies_the_one_turned_off():
    from connections.account_policy import AccountAdmissionError, select_account, turn_account
    from connections.provider_policy import effective_policy

    with closing(v041_database()) as db:
        _project_policy(db)
        db.execute("INSERT INTO threads(id,user_id,project_id,model,created_at,updated_at) "
                   "SELECT 'turn','u','project-1',id,'t','t' FROM models WHERE harness='codex' LIMIT 1")
        db.execute("INSERT INTO thread_vendor_accounts(thread_id,provider,account_id) VALUES ('turn','codex','a')")
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)

        policy = effective_policy("project-1", "codex", db=db)
        assert (policy["rollover"], policy["disabled"]) == (True, ["denied"])
        assert turn_account("codex", thread_id="turn", db=db) == ("a", None)
        # The thread that ran on the ambient account keeps it, signed out until a person signs in.
        assert turn_account("codex", thread_id="thread-1", db=db) == ("account-codex", "account_signed_out")
        with pytest.raises(AccountAdmissionError, match="account_project_denied"):
            select_account("turn", "codex", account_id="denied", db=db)


def test_88_to_89_migrates_two_provider_rows_to_one_project_override():
    with canonical82() as db:
        populated_policy(db)
        db.execute("INSERT INTO connections(id,type,provider,config,created_at,updated_at) VALUES ('cc','cli','claude-code','{}','t','t')")
        db.execute("INSERT INTO vendor_accounts(id,connection_id,name,is_default,state,created_at,updated_at) "
                   "VALUES ('claude','cc','Claude',1,'signed_in','t','t')")
        MIGRATIONS[82](db); db.execute('PRAGMA user_version=83')
        MIGRATIONS[83](db); db.execute('PRAGMA user_version=84'); db.commit()
        migrate_to_current(db, 88)
        db.execute("INSERT INTO project_vendor_accounts(project_id,provider,allowlist_json,default_account_id,revision,switch_on_limit) "
                   "VALUES ('p','claude-code','[\"claude\"]','claude',9,1)")
        db.commit()

        migrate_to_current(db, SCHEMA_VERSION)

        assert [tuple(row) for row in db.execute('SELECT project_id,revision FROM project_policy_overrides')] == [('p', 9)]
        assert [tuple(row) for row in db.execute(
            'SELECT project_id,provider_key,revision FROM provider_policies ORDER BY provider_key'
        )] == [('p', 'claude-code', 9), ('p', 'codex', 7)]


def test_88_to_89_migrates_with_a_plain_tuple_connection():
    with canonical82() as db:
        populated_policy(db)
        MIGRATIONS[82](db); db.execute('PRAGMA user_version=83')
        MIGRATIONS[83](db); db.execute('PRAGMA user_version=84'); db.commit()
        migrate_to_current(db, 88)
        db.row_factory = None

        migrate_to_current(db, SCHEMA_VERSION)

        assert db.row_factory is None
        assert db.execute('SELECT project_id,revision FROM project_policy_overrides').fetchall() == [('p', 7)]


def test_a_step_that_skips_its_table_fails_the_comparison_with_a_fresh_install(monkeypatch):
    monkeypatch.setitem(MIGRATIONS, 217, lambda connection: None)
    with pytest.raises(AssertionError):
        assert_upgrade_matches_fresh()
    with pytest.raises(AssertionError, match="a named table is missing"):
        assert_upgrade_matches_fresh("step_standards_receipts")


def test_a_failure_after_a_step_drops_a_table_brings_the_table_and_its_rows_back(monkeypatch):
    drop = MIGRATIONS[175]

    def fail_after_drop(connection):
        drop(connection)
        assert "plan_node_intent_words" not in _tables(connection)
        raise RuntimeError("synthetic failure after the drop")

    with closing(v041_database()) as db:
        words = [tuple(row) for row in db.execute("SELECT * FROM plan_node_intent_words")]
        assert words
        monkeypatch.setitem(MIGRATIONS, 175, fail_after_drop)
        with pytest.raises(MigrationError, match="synthetic failure after the drop"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert db.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION
        assert [tuple(row) for row in db.execute("SELECT * FROM plan_node_intent_words")] == words


def test_a_failed_account_step_leaves_accounts_policy_and_version_as_they_were(monkeypatch):
    def fail(connection):
        migrate_166_to_167(connection)
        assert connection.execute("SELECT state FROM vendor_accounts WHERE id='account-codex'").fetchone()[0] == "signed_out"
        raise RuntimeError("synthetic migration refusal")

    monkeypatch.setitem(MIGRATIONS, 166, fail)
    with closing(v041_database()) as db:
        _project_policy(db)
        before = list(db.iterdump())
        with pytest.raises(MigrationError, match="synthetic migration refusal"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION


def test_rollover_policy_is_strict_and_preserves_unrelated_choices(accounts):
    from connections.provider_policy import effective_policy, set_policy
    from connections.vendor_accounts import AccountError

    db, _, first, _ = accounts
    assert effective_policy('destination-project', 'codex', db=db)['rollover'] is False
    enabled = set_policy('destination-project', 'codex', rollover=True, disabled=[first['id']],
                         expected_revision=0, db=db)
    assert enabled['rollover'] is True and enabled['disabled'] == [first['id']]
    unchanged = set_policy('destination-project', 'codex', rollover=True, disabled=[first['id']],
                           expected_revision=1, db=db)
    assert unchanged['rollover'] is True and unchanged['disabled'] == [first['id']]
    for invalid in (0, 1, 'true'):
        with pytest.raises(AccountError, match='boolean'):
            set_policy('destination-project', 'codex', rollover=invalid, disabled=[first['id']],
                       expected_revision=2, db=db)
    disabled = set_policy('destination-project', 'codex', rollover=False, disabled=[first['id']],
                          expected_revision=2, db=db)
    assert disabled['rollover'] is False and disabled['disabled'] == [first['id']]


def test_startup_upgrades_a_v041_database_to_the_shape_of_a_fresh_one(tmp_path):
    path = tmp_path / "v041.db"
    v041_database(path).close()
    with closing(sqlite3.connect(path)) as db, closing(fresh_database()) as fresh:
        assert initialize_schema(db) is False
        assert database_shape(db) == database_shape(fresh)
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT id FROM threads WHERE id='thread-1'").fetchone() == ("thread-1",)
        once = list(db.iterdump())
        assert initialize_schema(db) is False
        assert list(db.iterdump()) == once
    assert list(tmp_path.glob("*.bak*"))  # startup's own runner made the backup


def test_synthetic_canonical78_preexisting_accounts_convert_all_states_once(tmp_path):
    with closing(sqlite3.connect(tmp_path / "conversion.db")) as db:
        _synthetic_preexisting(db)
        db.row_factory = sqlite3.Row
        before = [tuple(row) for row in db.execute("SELECT id,state,revision,usage_json,discovery_json,created_at,updated_at,removed_at FROM vendor_accounts ORDER BY id")]
        assert migrate_to_current(db, 82).from_version == 78
        assert [tuple(row) for row in db.execute("SELECT id,state,revision,usage_json,discovery_json,created_at,updated_at,removed_at FROM vendor_accounts ORDER BY id")] == before
        for index in range(4):
            account = get_account(str(index), db=db)
            assert account["identity"] == {"email": f"synthetic-{index}", "hint": "keep"}
            assert account["auth_cleanup"] == _RECEIPT
        once = list(db.iterdump())
        migrate_80_to_81(db)
        db.commit()
        assert list(db.iterdump()) == once
        assert not migrate_to_current(db, 82).migrated


@pytest.mark.parametrize("old", [_RECEIPT, None, "absent"])
def test_retry_preserves_canonical_receipt_for_equal_null_or_absent_old_key(tmp_path, old):
    with closing(sqlite3.connect(tmp_path / "retry.db")) as db:
        _synthetic_preexisting(db)
        migrate_80_to_81(db)
        identity = {"email": "keep"}
        if old != "absent":
            identity["auth_cleanup"] = old
        canonical = json.dumps(_RECEIPT, indent=2)
        db.execute("UPDATE vendor_accounts SET identity_json=?,auth_cleanup_json=? WHERE id='0'", (json.dumps(identity), canonical))
        migrate_80_to_81(db)
        assert db.execute("SELECT identity_json,auth_cleanup_json FROM vendor_accounts WHERE id='0'").fetchone() == (json.dumps({"email": "keep"}), canonical)


@pytest.mark.parametrize("identity", [["not", "an", "object"], "text"])
def test_an_account_the_upgrade_cannot_read_leaves_the_database_unchanged(tmp_path, identity):
    with closing(v041_database(tmp_path / "bad.db")) as db:
        db.execute("UPDATE vendor_accounts SET identity_json=? WHERE id='account-codex'", (json.dumps(identity),))
        db.commit()
        before = list(db.iterdump())
        with pytest.raises(MigrationError, match="rolled back, database unchanged"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION


def test_a_later_step_failure_undoes_the_sign_out_and_a_retry_keeps_both_backups(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from infra import database_migrations

    with closing(v041_database(tmp_path / "rollback.db")) as db:
        before = list(db.iterdump())

        def fail(connection):
            assert connection.execute(
                "SELECT state FROM vendor_accounts WHERE id='account-codex'").fetchone()[0] == "signed_out"
            raise ValueError("synthetic_after_sign_out")

        with monkeypatch.context() as patched:
            patched.setitem(MIGRATIONS, 167, fail)
            with pytest.raises(MigrationError, match="synthetic_after_sign_out"):
                migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        # A retry gets a distinct backup timestamp; never overwrite the failed run's backup.
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=10)

        class RetryClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return retry_at

        monkeypatch.setattr(database_migrations, "datetime", RetryClock)
        assert migrate_to_current(db, SCHEMA_VERSION).to_version == SCHEMA_VERSION
        assert len(list(tmp_path.glob("*.bak"))) == 2


def test_column_writer_and_public_projection_keep_cleanup_outside_identity():
    from api.vendor_accounts import _safe
    from connections.vendor_accounts import AccountError

    with closing(v041_database()) as db:
        _own_account(db, "gone", state="removed", removed_at="t", revision=4, auth_cleanup_json=json.dumps(_RECEIPT),
                     identity_json=json.dumps({"email": "synthetic", "hint": "keep"}),
                     usage_json=json.dumps(_STORED_USAGE))
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        before = get_account("gone", db=db)
        assert before["auth_cleanup"] == _RECEIPT
        raw_usage = db.execute("SELECT usage_json FROM vendor_accounts WHERE id='gone'").fetchone()[0]
        record_auth_cleanup("gone", {"status": "done", "cause": None, "at": "t2"}, db=db)
        after = get_account("gone", db=db)
        assert after["state"] == before["state"] == "removed"
        assert after["revision"] == before["revision"] == 4
        assert after["identity"] == before["identity"] == {"email": "synthetic", "hint": "keep"}
        assert db.execute("SELECT usage_json FROM vendor_accounts WHERE id='gone'").fetchone()[0] == raw_usage
        assert set(_safe(after)["identity"]) == {"email"}
        assert "auth_cleanup" not in _safe(after)
        with pytest.raises(AccountError, match="account_auth_cleanup_invalid"):
            record_auth_cleanup("gone", {"status": "failed", "cause": "vendor output", "at": "t3"}, db=db)
        record_auth_cleanup("gone", None, db=db)
        assert get_account("gone", db=db)["auth_cleanup"] is None


def test_an_upgrade_runs_once_keeps_the_bulletin_ledger_and_leaves_one_private_backup(tmp_path) -> None:
    with closing(v041_database(tmp_path / "v041.db")) as db:
        db.row_factory = None
        _bulletins(db)
        ledger, ddl = _ledger(db), _ddl(db, _BULLETIN_TABLES)
        identity = db.execute("SELECT * FROM system_bulletin_identity").fetchall()
        settings = db.execute("SELECT * FROM settings ORDER BY key").fetchall()
        configs = db.execute("SELECT id,config FROM connections ORDER BY id").fetchall()
        usage = db.execute("SELECT id,model,vendor_account_id FROM llm_usage").fetchall()
        assert ledger and settings and configs and usage

        result = migrate_to_current(db, SCHEMA_VERSION)

        assert (result.migrated, result.from_version, result.to_version) == (True, V041_VERSION, SCHEMA_VERSION)
        assert (_ledger(db), _ddl(db, _BULLETIN_TABLES)) == (ledger, ddl)
        assert db.execute("SELECT * FROM system_bulletin_identity").fetchall() == identity
        # A step may add a setting of its own; the stored ones stay as they were.
        assert set(settings) <= set(db.execute("SELECT * FROM settings").fetchall())
        assert db.execute("SELECT id,config FROM connections ORDER BY id").fetchall() == configs
        assert db.execute("SELECT id,model,vendor_account_id FROM llm_usage").fetchall() == usage
        assert db.execute("SELECT thread_id,provider,account_id FROM thread_vendor_accounts").fetchall() == [
            ("thread-1", "codex", "account-codex")]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with closing(fresh_database()) as fresh:
            assert database_shape(db) == database_shape(fresh)
        once = list(db.iterdump())
        again = migrate_to_current(db, SCHEMA_VERSION)
        assert (again.migrated, again.from_version, again.to_version) == (False, SCHEMA_VERSION, SCHEMA_VERSION)
        assert list(db.iterdump()) == once
    backups = list(tmp_path.glob(f"v041.db.pre-migration-v{V041_VERSION}-*.bak"))
    assert len(backups) == 1 and backups[0] == result.backup_path
    assert backups[0].stat().st_mode & 0o777 == 0o600, "the copy holds everything the database does"
    with closing(sqlite3.connect(backups[0])) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION
        assert _ledger(backup) == ledger
        assert "held_replies" not in _tables(backup)


@pytest.mark.parametrize("failing", [166, 167, 168])
def test_a_failure_after_each_early_step_leaves_a_v041_database_unchanged(tmp_path, monkeypatch, failing) -> None:
    with closing(v041_database(tmp_path / "rollback.db")) as db:
        _bulletins(db)
        before = list(db.iterdump())
        step = MIGRATIONS[failing]
        seen = []

        def after(connection):
            step(connection)
            seen.append(failing)
            raise ValueError("synthetic_after_step_failure")

        monkeypatch.setitem(MIGRATIONS, failing, after)
        with pytest.raises(MigrationError, match="synthetic_after_step_failure"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert seen == [failing]
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION
        assert not db.in_transaction


def test_an_open_transaction_or_newer_schema_refuses_before_any_effect(tmp_path) -> None:
    with closing(v041_database(tmp_path / "refuse.db")) as db:
        before = list(db.iterdump())
        db.execute("UPDATE settings SET updated_at='t9' WHERE key='timezone'")
        assert db.in_transaction
        with pytest.raises(MigrationError, match="clean startup connection"):
            migrate_to_current(db, SCHEMA_VERSION)
        db.rollback()
        assert list(db.iterdump()) == before
        with pytest.raises(MigrationError, match="newer than this build"):
            migrate_to_current(db, V041_VERSION - 1)
        assert list(db.iterdump()) == before
    assert not list(tmp_path.glob("*.bak"))


def test_a_failed_then_retried_upgrade_keeps_the_ordered_policy(tmp_path, monkeypatch) -> None:
    with closing(v041_database(tmp_path / "prefix.db")) as db:
        _project_policy(db)
        policies = _policies(db)
        before = list(db.iterdump())

        def fail(connection):
            raise ValueError("synthetic_sign_in_failure")

        with monkeypatch.context() as patched:
            patched.setitem(MIGRATIONS, 166, fail)
            with pytest.raises(MigrationError, match="synthetic_sign_in_failure"):
                migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        # The failed attempt kept its backup; a retry in the same second refuses to overwrite it.
        failed_backups = list(tmp_path.glob(f"prefix.db.pre-migration-v{V041_VERSION}-*.bak"))
        assert len(failed_backups) == 1
        failed_backups[0].unlink()

        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        assert _policies(db) == policies
        assert json.loads(db.execute(
            "SELECT order_json FROM provider_policies WHERE project_id='project-1'").fetchone()[0]) == ["b", "a"]
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE provider_policies SET rollover=2")


def test_the_sign_in_step_starts_from_v041_and_its_changes_roll_back_with_its_caller() -> None:
    assert MIGRATIONS[V041_VERSION] is migrate_166_to_167
    with closing(v041_database()) as db:
        before = list(db.iterdump())
        db.execute("BEGIN")
        migrate_166_to_167(db)
        assert db.execute("SELECT COUNT(*) FROM vendor_accounts WHERE state='signed_in'").fetchone()[0] == 0
        assert db.in_transaction
        db.execute("ROLLBACK")
        assert list(db.iterdump()) == before


def test_the_ladder_has_every_step_up_to_current_each_under_its_own_number() -> None:
    assert SCHEMA_VERSION == 230
    steps = range(V041_VERSION, SCHEMA_VERSION)
    assert [version for version in sorted(MIGRATIONS) if version >= V041_VERSION] == list(steps)
    # A step's name says which version it starts from. One was named for what it does instead.
    names = {version: f"migrate_{version}_to_{version + 1}" for version in steps} | {228: "migrate_ask_places"}
    assert {version: MIGRATIONS[version].__name__ for version in steps} == names


@pytest.mark.parametrize("version", [V041_VERSION, 200, SCHEMA_VERSION - 1])
def test_startup_from_an_early_middle_or_last_version_reaches_the_fresh_shape_once(tmp_path, version) -> None:
    path = tmp_path / "earlier.db"
    v041_database(path, version=version).close()
    for backup in tmp_path.glob("*.bak"):
        backup.unlink()
    with closing(sqlite3.connect(path)) as db, closing(fresh_database()) as fresh:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert initialize_schema(db) is False
        assert database_shape(db) == database_shape(fresh)
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        once = list(db.iterdump())
        assert initialize_schema(db) is False
        assert not migrate_to_current(db, SCHEMA_VERSION).migrated
        assert list(db.iterdump()) == once
    assert list(tmp_path.glob(f"*.pre-migration-v{version}-*.bak"))


@pytest.mark.parametrize("version", [V041_VERSION, 200])
@pytest.mark.parametrize("failing", [200, SCHEMA_VERSION - 1])
def test_a_step_that_fails_before_doing_anything_leaves_the_starting_version(
        tmp_path, monkeypatch, version, failing) -> None:
    with closing(v041_database(tmp_path / "rollback.db", version=version)) as db:
        for backup in tmp_path.glob("*.bak"):
            backup.unlink()
        before = list(db.iterdump())

        def fail(connection):
            raise ValueError("synthetic_step_failure")

        monkeypatch.setitem(MIGRATIONS, failing, fail)
        with pytest.raises(MigrationError, match="synthetic_step_failure"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == version


def test_rows_under_todays_names_come_through_an_upgrade_as_stored() -> None:
    delivery = derived(NEW, DEAD_LETTER_SEED, "delivery-old")
    restart = derived(NEW, RESTART_SEED, f"external:{THREAD_ID}:{RESTART_TURN}")
    with closing(v041_database()) as db:
        _named_thread(db)
        message(db, "m-installed", installed_metadata(NEW), seq=1)
        message(db, "m-usage", usage_metadata(NEW), seq=2)
        message(db, "m-raw", raw_metadata(NEW), seq=3)
        dead_letter(db, delivery, "delivery-old")
        restart_registration(db, restart, RESTART_TURN, "pending")
        db.commit()
        before = _metadata(db)

        migrate_to_current(db, SCHEMA_VERSION)

        assert _metadata(db) == before
        assert db.execute("SELECT COUNT(*) FROM dead_letter_events WHERE id=?", (delivery,)).fetchone()[0] == 1
        assert db.execute("SELECT status FROM restart_wake_registrations WHERE id=?", (restart,)).fetchone()[0] == "pending"


def test_a_refused_former_name_row_stops_before_any_account_table_exists(tmp_path) -> None:
    path = tmp_path / "refused.db"
    with closing(sqlite3.connect(path)) as db:
        _precursor(db, 78)
        _former_names(db)
        message(db, "bad", json.dumps({"other_owner": [{"origin_section": OLD}]}))
        db.commit()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with closing(sqlite3.connect(path)) as db:
        with pytest.raises(MigrationError, match="rolled back, database unchanged"):
            migrate_to_current(db, SCHEMA_VERSION)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 78
        assert not _tables(db) & set(_ACCOUNT_TABLE_ORDER)
        assert "usage" in json.loads(db.execute("SELECT config FROM connections").fetchone()[0])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("failing", [80, 81])
def test_a_failing_account_step_also_undoes_the_former_name_conversion(tmp_path, monkeypatch, failing) -> None:
    with closing(sqlite3.connect(tmp_path / "undo.db")) as db:
        _precursor(db, 78)
        _former_names(db)
        db.commit()
        before = list(db.iterdump())

        def fail(connection):
            # The conversion has already run inside this same transaction.
            assert dict(connection.execute("SELECT id, metadata FROM messages"))["m-installed"] == installed_metadata(NEW)
            raise ValueError("synthetic_account_step_failure")

        with monkeypatch.context() as patched:
            patched.setitem(MIGRATIONS, failing, fail)
            with pytest.raises(MigrationError, match="synthetic_account_step_failure"):
                migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert _metadata(db)["m-installed"] == installed_metadata(OLD)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 78
        assert not _tables(db) & set(_ACCOUNT_TABLE_ORDER)


def test_an_upgrade_keeps_a_row_that_names_the_former_product_exactly_as_stored() -> None:
    """The former name inside what a person or tool wrote is content, not a name to convert."""
    with closing(v041_database()) as db:
        _named_thread(db)
        for message_id, metadata in HISTORY.items():
            message(db, message_id, metadata)
        db.commit()
        migrate_to_current(db, SCHEMA_VERSION)
        stored = _metadata(db)
        assert {message_id: stored[message_id] for message_id in HISTORY} == HISTORY
