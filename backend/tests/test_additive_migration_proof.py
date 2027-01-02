"""Prove each declared additive migration cannot write existing rows in its fixture."""

import ast
import inspect
import sqlite3
import textwrap
from contextlib import closing

import pytest

from infra.database import initialize_schema
from infra.database_migrations import ADDITIVE_STEPS, MIGRATIONS, migrate_to_current
from infra.migration_ask_places import FROM_VERSION as ASK_PLACES_FROM_VERSION
from tests.plan_writer_authorizer import _original_connect


def _version_208() -> sqlite3.Connection:
    # Use the real 207 -> 208 ladder on an unguarded, disposable connection.
    # Reconstruct the immediately preceding schema from the current empty schema.
    db = _original_connect(":memory:")
    initialize_schema(db)
    db.execute("DROP TABLE saved_login_fill_audit")
    ddl = db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name='doc_comments'").fetchone()[0]
    indexes = [row[0] for row in db.execute(
        "SELECT sql FROM sqlite_schema WHERE type='index' AND tbl_name='doc_comments' "
        "AND name != 'idx_doc_comments_snapshot' AND sql IS NOT NULL"
    )]
    # SQLite cannot DROP this last column: the trailing line comments in the
    # existing DDL leave an incomplete statement. Recreate the empty table.
    previous_ddl = ddl.split("-- The document text these offsets count from", 1)[0].rstrip().removesuffix(",") + "\n)"
    db.execute("DROP TABLE doc_comments")
    db.execute(previous_ddl)
    for statement in indexes:
        db.execute(statement)
    db.execute("DROP TABLE doc_comment_snapshots")
    db.execute("PRAGMA user_version=207")
    db.commit()
    migrate_to_current(db, 208)
    return db


_FIXTURES = {208: _version_208}
# The guard and body-pin proof share this mapping so neither can drift.
_PINNED_BODIES = {
    238: '''
    def step(db):
        columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
        if {"id", "created_at", "thread_id", "active_turn_id", "role"} <= columns:
            db.execute(CREATE_INDEX)
    ''',
    236: '''
    def step(db):
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "continuity_entries" in tables:
            db.execute(CREATE_INDEX)
    ''',
    235: '''
    def step(conn):
        conn.execute(CREATE_TABLE)
        conn.execute(CREATE_INDEX)
    ''',
    237: '''
    def step(conn):
        conn.execute(CREATE_TABLE)
        conn.execute(CREATE_INDEX)
    ''',
    241: '''
    def step(conn):
        conn.execute(CREATE_TABLE)
        conn.execute(CREATE_NODE_INDEX)
        conn.execute(CREATE_COPY_INDEX)
        conn.execute(CREATE_AT_INDEX)
    ''',
    209: '''
    def step(conn):
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "plans" not in tables:
            return
        columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
        if "later_reviewed_at" not in columns:
            conn.execute("ALTER TABLE plans ADD COLUMN later_reviewed_at TEXT")
    ''',
    210: '''
    def step(conn):
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, sql in (("plan_nodes", USER_OPEN_TASK_INDEX_SQL), ("artifact_identities", ATTENTION_STATE_INDEX_SQL)):
            if table in tables:
                conn.execute(sql.strip().rstrip(";"))
    ''',
    211: '''
    def step(conn):
        conn.execute(ACTIVITY_DRAFT_ACK_SCHEMA_SQL)
    ''',
    212: '''
    def step(conn):
        columns = [row[1] for row in conn.execute("PRAGMA table_info(saved_login_fill_audit)")]
        if columns and "item" not in columns:
            conn.execute(ITEM_COLUMN_DDL)
    ''',
    213: '''
    def step(conn):
        columns = [row[1] for row in conn.execute("PRAGMA table_info(saved_login_fill_audit)")]
        if columns and "script_id" not in columns:
            conn.execute(SCRIPT_COLUMN_DDL)
    ''',
    214: '''
    def step(conn):
        columns = [row[1] for row in conn.execute("PRAGMA table_info(host_access_leases)")]
        if columns and "saved_items" not in columns:
            conn.execute(SAVED_ITEMS_COLUMN_DDL)
        if columns:
            conn.execute(SAVED_ITEMS_TRIGGER_DDL)
    ''',
    215: '''
    def step(conn):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifact_identities'").fetchone():
            conn.execute(EXTERNAL_ID_INDEX_SQL.strip().rstrip(';'))
    ''',
    216: '''
    def step(conn):
        conn.execute(CREDENTIAL_SCOPES_SQL)
        conn.execute(CREDENTIAL_ITEM_SITES_SQL)
        conn.execute(CREDENTIAL_SEQUENCE_SQL)
        conn.execute(CREDENTIAL_GENERATIONS_SQL)
        conn.execute(CREDENTIAL_REMOVALS_SQL)
        conn.execute(CREDENTIAL_THREAD_REMOVALS_SQL)
    ''',
    217: '''
    def step(conn):
        conn.execute(STEP_STANDARDS_RECEIPTS_SQL)
        conn.execute(STEP_STANDARDS_RECEIPTS_PATH_INDEX_SQL)
        conn.execute(STEP_STANDARDS_RECEIPTS_NODE_INDEX_SQL)
    ''',
    218: '''
    def step(conn):
        for statement in STEP_SCRIPT_RUNS_SQL.split(";"):
            if statement.strip():
                conn.execute(statement)
        if "version" not in {row[1] for row in conn.execute("PRAGMA table_info(held_replies)")}:
            conn.execute("ALTER TABLE held_replies ADD COLUMN version TEXT")
    ''',
    224: '''
    def step(conn):
        for table, columns, statement in _DECLARED_INDEXES:
            present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if columns <= present:
                conn.execute(statement)
    ''',
    225: '''
    def step(conn):
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if {"plans", "plan_nodes"} <= tables:
            conn.execute("DROP TRIGGER IF EXISTS bump_plan_revision_node_update")
            conn.execute(NODE_UPDATE_TRIGGER_226_SQL)
    ''',
    226: '''
    def step(db):
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "llm_usage" not in tables:
            return
        db.execute(CREATE_INDEX)
    ''',
    227: '''
    def step(db):
        columns = {row[1] for row in db.execute("PRAGMA table_info(artifact_registrations)")}
        if "origin_plan_node_id" not in columns:
            return
        db.execute(CREATE_INDEX)
    ''',
    229: '''
    def step(conn):
        rename_llm_usage_thread_index(conn)
        rename_artifact_receipts_thread_index(conn)
        rename_active_turns_thread_index(conn)
        rename_messages_thread_indexes(conn)
    ''',
    230: '''
    def step(db):
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "llm_usage" not in tables:
            return
        columns = {row[1] for row in db.execute("PRAGMA table_info(llm_usage)")}
        if "cache_creation_5m_tokens" not in columns:
            db.execute("ALTER TABLE llm_usage ADD COLUMN cache_creation_5m_tokens INTEGER")
        if "cache_creation_1h_tokens" not in columns:
            db.execute("ALTER TABLE llm_usage ADD COLUMN cache_creation_1h_tokens INTEGER")
    ''',
    231: '''
    def step(db):
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "dead_letter_events" in tables:
            db.execute(CREATE_INDEX)
''',
    234: '''
    def step(conn):
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("llm_usage_hourly", "llm_usage_node_groups"):
            if table not in tables:
                continue
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if "cache_creation_1h_tokens" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN cache_creation_1h_tokens INTEGER NOT NULL DEFAULT 0")
        if "llm_usage" in tables:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_cache_write_split_start ON llm_usage(created_at) "
                         "WHERE cache_creation_1h_tokens IS NOT NULL")
    ''',
    233: '''
    def step(conn):
        conn.execute("DROP INDEX IF EXISTS idx_learning_loop_triage_subject")
        conn.execute("DROP INDEX IF EXISTS idx_learning_loop_outcome_subject")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "context_change_journal" not in tables:
            return
        conn.execute(CREATE_NOTE_INDEX)
    ''',
    239: '''
    def step(conn):
        columns = {column[1] for column in conn.execute("PRAGMA table_info(doc_comments)")}
        if columns and "anchor_moves" not in columns:
            conn.execute("ALTER TABLE doc_comments ADD COLUMN anchor_moves INTEGER NOT NULL DEFAULT 0")
    ''',
    240: '''
    def step(conn):
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "activity_rank_nudges" not in tables:
            return
        present = {row[1] for row in conn.execute("PRAGMA table_info(activity_rank_nudges)")}
        for name, kind in COLUMNS:
            if name not in present:
                conn.execute(f"ALTER TABLE activity_rank_nudges ADD COLUMN {name} {kind}")
    ''',
}
#: The first from-version the additive mechanism can reach: the runner skips the
#: whole-database check only when *every* step in a migration's range is
#: additive, and 208 is the lowest step ever listed. Steps below it take the full
#: check whatever their author wrote. If the leading steps that leave MIGRATIONS
#: ever reach past it, raise it to the lowest one that survives.
_CLASSIFICATION_FLOOR = 208

#: Steps at or above the floor whose author chose the whole-database
#: foreign-key validation path. Every registered step at or above the floor
#: belongs in exactly one of the two sets: ``ADDITIVE_STEPS`` when this file can
#: prove it writes nothing existing, here when it cannot. Nothing reads this set
#: at runtime -- the runner still reads only ``ADDITIVE_STEPS`` -- so an
#: unclassified step is caught by the guard test below rather than by behaviour.
FULL_CHECK_STEPS: frozenset[int] = frozenset({219, 220, 221, 222, 223, ASK_PLACES_FROM_VERSION, 232})

_NAMED_READ_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list"}
_READ_PRAGMAS = _NAMED_READ_PRAGMAS | {"database_list", "table_list", "compile_options", "data_version", "page_count", "page_size", "freelist_count", "schema_version", "user_version"}
_ALLOWED = {
    sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION,
    # REINDEX rebuilds index b-trees from the table's rows; it changes neither
    # rows nor declared parent keys. The runner's changed-table integrity check
    # has the same coverage as the full-scan path.
    sqlite3.SQLITE_REINDEX,
}


def _allowed(action, first, second, _database, _source):
    if action in _ALLOWED:
        return True
    if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE}:
        return first in {"sqlite_master", "sqlite_schema"}
    if action == sqlite3.SQLITE_PRAGMA:
        return first in _READ_PRAGMAS and (second is None or first in _NAMED_READ_PRAGMAS)
    return False


def test_every_additive_step_has_a_registered_migration_and_proof():
    assert ADDITIVE_STEPS <= MIGRATIONS.keys()
    assert ADDITIVE_STEPS == _FIXTURES.keys() | _PINNED_BODIES.keys()


def test_every_step_at_or_above_the_floor_is_classified():
    """A new step's author has to say which validation path it takes.

    ``ADDITIVE_STEPS`` is opt-in, so a step nobody classified silently costs
    every install a whole-database ``foreign_key_check`` plus a backup read on
    the update that crosses it -- 298 s holding the write lock on a large dev
    database for step 211 (#3489, after the same thing at 209 on Nov 26).
    """
    unclassified = sorted(
        version
        for version in MIGRATIONS
        if version >= _CLASSIFICATION_FLOOR
        and version not in ADDITIVE_STEPS
        and version not in FULL_CHECK_STEPS
    )
    assert not unclassified, (
        f"step(s) {unclassified} are in neither ADDITIVE_STEPS nor "
        "FULL_CHECK_STEPS: a new step belongs in exactly one of them, and one "
        "declared additive needs its proof in this file"
    )


def test_the_two_step_classifications_do_not_overlap():
    assert not ADDITIVE_STEPS & FULL_CHECK_STEPS


def _assert_literal_execute_only(function):
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    assert len(tree.body) == 1 and isinstance(tree.body[0], ast.FunctionDef)
    definition = tree.body[0]
    positional = definition.args.posonlyargs + definition.args.args
    assert positional
    connection = positional[0].arg
    body = definition.body
    if ast.get_docstring(definition) is not None:
        body = body[1:]
    for statement in body:
        assert isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call)
        call = statement.value
        assert isinstance(call.func, ast.Attribute) and call.func.attr == "execute"
        assert isinstance(call.func.value, ast.Name) and call.func.value.id == connection
        assert len(call.args) == 1 and not call.keywords
        assert isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)


def test_declared_additive_steps_are_literal_execute_statements():
    for version in sorted(_FIXTURES):
        _assert_literal_execute_only(MIGRATIONS[version])


def test_literal_execute_proof_rejects_data_dependent_branch():
    def branching_step(conn):
        if conn.execute("SELECT 1").fetchone():
            conn.execute("UPDATE sample SET value = 1")

    with pytest.raises(AssertionError):
        _assert_literal_execute_only(branching_step)


def test_proof_rejects_executescript_implicit_commit():
    with closing(_original_connect(":memory:")) as db:
        db.execute("BEGIN IMMEDIATE")
        events = []
        db.set_authorizer(lambda *event: (events.append(event), sqlite3.SQLITE_OK)[1])
        db.executescript("CREATE TABLE sample (id INTEGER);")
        db.set_authorizer(None)
        assert any(event[0] == sqlite3.SQLITE_TRANSACTION for event in events)
        assert not all(_allowed(*event) for event in events)


def test_declared_additive_steps_only_issue_safe_actions():
    for version in sorted(_FIXTURES):
        with closing(_FIXTURES[version]()) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == version
            events = []
            db.execute("BEGIN IMMEDIATE")
            db.set_authorizer(lambda *event: (events.append(event), sqlite3.SQLITE_OK)[1])
            try:
                MIGRATIONS[version](db)
            finally:
                db.set_authorizer(None)
                db.rollback()
            assert events, f"step {version} produced no authorizer events"
            assert all(_allowed(*event) for event in events), [
                event for event in events if not _allowed(*event)
            ]


def _body_ast(source):
    definition = ast.parse(textwrap.dedent(source)).body[0]
    body = definition.body
    if ast.get_docstring(definition) is not None:
        body = body[1:]
    return ast.dump(ast.Module(body=body, type_ignores=[]), include_attributes=False)


def test_metadata_guarded_steps_have_only_the_reviewed_operations():
    # An authorizer sees only the executed branch and cannot inspect ADD COLUMN's
    # definition. Pin the whole executable body and the SQL constants it names.
    for version, expected in _PINNED_BODIES.items():
        assert _body_ast(inspect.getsource(MIGRATIONS[version])) == _body_ast(expected)
    from infra.artifact_identity_schema import EXTERNAL_ID_INDEX_SQL
    assert ' '.join(EXTERNAL_ID_INDEX_SQL.split()) == (
        'CREATE INDEX IF NOT EXISTS idx_artifact_identities_external_id '
        'ON artifact_identities(external_id);'
    )
    from infra.activity_draft_ack_schema import ACTIVITY_DRAFT_ACK_SCHEMA_SQL
    from infra.migration_212_to_213_saved_item_fill_audit import ITEM_COLUMN_DDL
    from infra.migration_213_to_214_script_item_audit import SCRIPT_COLUMN_DDL
    assert ITEM_COLUMN_DDL == "ALTER TABLE saved_login_fill_audit ADD COLUMN item TEXT"
    assert SCRIPT_COLUMN_DDL == "ALTER TABLE saved_login_fill_audit ADD COLUMN script_id TEXT"
    from infra.migration_214_to_215_host_command_items import SAVED_ITEMS_COLUMN_DDL, SAVED_ITEMS_TRIGGER_DDL
    assert SAVED_ITEMS_COLUMN_DDL == "ALTER TABLE host_access_leases ADD COLUMN saved_items TEXT"
    # A trigger writes no row; this one only refuses a change to the column.
    assert ' '.join(SAVED_ITEMS_TRIGGER_DDL.split()) == (
        "CREATE TRIGGER IF NOT EXISTS trg_host_access_lease_saved_items_immutable "
        "BEFORE UPDATE OF saved_items ON host_access_leases "
        "WHEN NOT (NEW.saved_items IS OLD.saved_items) "
        "BEGIN SELECT RAISE(ABORT, 'host-access lease application is immutable'); END"
    )
    # Step 225's frozen copy, byte for byte: SQLite stores the statement's text, and the
    # copy must not follow a later change to the live definition.
    from infra.migration_225_to_226_plan_revision_trigger import NODE_UPDATE_TRIGGER_226_SQL
    assert NODE_UPDATE_TRIGGER_226_SQL == (
        "\n"
        "    CREATE TRIGGER IF NOT EXISTS bump_plan_revision_node_update\n"
        "    AFTER UPDATE OF id, plan_id, parent_id, order_key, kind, title, description, "
        "intent, intent_node_id, workflow_ref, workflow_version, workflow_step, difficulty, "
        "size, acceptance_criteria, checkpoint_exception, state, assignee, spawn_kind, "
        "owner_thread_id, executor_thread_id, spawned_thread_id, follow_up_of, "
        "requirements_revision, commitment_id, watchdog_budget_seconds, revision, created_at, "
        "updated_at, archived_at, later ON plan_nodes\n"
        "    BEGIN\n"
        "        UPDATE plans SET revision=revision+1, updated_at=NEW.updated_at\n"
        "        WHERE id=NEW.plan_id;\n"
        "    END;\n"
    )
    from infra.migration_210_to_211_queue_read_indexes import (
        ATTENTION_STATE_INDEX_SQL, USER_OPEN_TASK_INDEX_SQL,
    )
    assert ' '.join(USER_OPEN_TASK_INDEX_SQL.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_plan_nodes_user_open ON plan_nodes(plan_id) "
        "WHERE assignee='user' AND kind='task' AND state IN ('pending','active') "
        "AND archived_at IS NULL;"
    )
    assert ' '.join(ATTENTION_STATE_INDEX_SQL.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_artifact_identities_attention_state "
        "ON artifact_identities(json_extract(metadata, '$.attention_state')) "
        "WHERE state='active' AND json_valid(metadata);"
    )
    assert ' '.join(ACTIVITY_DRAFT_ACK_SCHEMA_SQL.split()) == (
        "CREATE TABLE IF NOT EXISTS activity_draft_acknowledgements ( "
        "user_id TEXT NOT NULL, "
        "draft_id TEXT NOT NULL REFERENCES action_drafts(id) ON DELETE CASCADE, "
        "PRIMARY KEY (user_id, draft_id) );"
    )
    # Step 224 runs whichever statements its table gate lets through: pin all of them, with
    # their tables and column sets, so adding or changing one fails here.
    from infra.migration_224_to_225_declared_indexes import _DECLARED_INDEXES
    assert tuple((table, columns, ' '.join(statement.split())) for table, columns, statement in _DECLARED_INDEXES) == (
        ("messages", {"thread_id", "created_at"},
         "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(thread_id, created_at)"),
        ("messages", {"thread_id", "role", "metadata"},
         "CREATE INDEX IF NOT EXISTS idx_messages_turn_calls ON messages( thread_id, role, "
         "json_extract(metadata, '$.turn_id') ) WHERE role='assistant' AND json_valid(metadata)"),
        ("threads", {"user_id", "updated_at"},
         "CREATE INDEX IF NOT EXISTS idx_threads_user ON threads(user_id, updated_at DESC)"),
        ("active_turns", {"thread_id"},
         "CREATE INDEX IF NOT EXISTS idx_active_turns_session ON active_turns(thread_id)"),
    )
    from infra.migration_226_to_227_usage_node_covering import CREATE_INDEX
    assert ' '.join(CREATE_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_llm_usage_node_usage ON llm_usage(plan_node_id,model,"
        "context_manifest_id,prompt_tokens,completion_tokens,cache_creation_tokens,plan_id,thread_id) "
        "WHERE plan_node_id IS NOT NULL"
    )
    from infra.migration_236_to_237_waiting_lessons_index import CREATE_INDEX as WAITING_LESSONS_INDEX
    assert ' '.join(WAITING_LESSONS_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_continuity_entries_selected "
        "ON continuity_entries(thread_id, history_epoch, revision, placement_revision) "
        "WHERE state='active' AND placement_state='selected'"
    )
    from infra.migration_238_to_239_user_message_times import CREATE_INDEX as USER_MESSAGES_INDEX
    assert ' '.join(USER_MESSAGES_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_measurement_user_messages "
        "ON messages(id, created_at, thread_id, active_turn_id) WHERE role='user'"
    )
    from infra.migration_227_to_228_registration_origin_index import CREATE_INDEX as ORIGIN_NODE_INDEX
    assert ' '.join(ORIGIN_NODE_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_artifact_registrations_origin_node "
        "ON artifact_registrations(origin_plan_node_id) WHERE origin_plan_node_id IS NOT NULL"
    )
    # Step 229's frozen copy, with the declaration's own line break: the step must not follow a
    # later change to the live definition.
    from infra.migration_229_to_230_thread_names import CREATE_INDEX as USAGE_THREAD_CREATE_INDEX
    assert USAGE_THREAD_CREATE_INDEX == (
        "CREATE INDEX IF NOT EXISTS idx_llm_usage_thread\n"
        "        ON llm_usage(thread_id, created_at)"
    )
    from infra.migration_233_to_234_correction_points import CREATE_NOTE_INDEX
    assert ' '.join(CREATE_NOTE_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_context_changes_correction_note ON context_change_journal("
        "CASE WHEN json_valid(details_json) THEN json_extract(details_json,'$.correction_subject') END, "
        "created_at) WHERE CASE WHEN json_valid(details_json) THEN json_extract(details_json,'$.kind') "
        "END='correction_note'"
    )

    from infra.migration_231_to_232_parked_event_index import CREATE_INDEX as PARKED_EVENT_INDEX
    assert ' '.join(PARKED_EVENT_INDEX.split()) == (
        "CREATE INDEX IF NOT EXISTS idx_dead_letter_event "
        "ON dead_letter_events(internal_event, external_id)"
    )

    from infra.migration_240_to_241_activity_reviews import COLUMNS as REVIEW_COLUMNS
    assert REVIEW_COLUMNS == (
        ("today_empty", "INTEGER"), ("review_at", "TEXT"), ("review_lead", "TEXT"),
        ("review_seq", "INTEGER"), ("review_started_at", "TEXT"), ("review_basis", "TEXT"),
        ("review_pages", "TEXT"), ("reviewed_by", "TEXT"), ("arrivals_upto", "INTEGER"), ("arrivals_pages", "TEXT"),
    )


def test_metadata_guarded_steps_only_issue_safe_actions():
    with closing(_original_connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE plans (id TEXT);
            CREATE TABLE plan_nodes (plan_id TEXT, assignee TEXT, kind TEXT, state TEXT, archived_at TEXT);
            CREATE TABLE artifact_identities (metadata TEXT, state TEXT, external_id TEXT);
            CREATE TABLE action_drafts (id TEXT PRIMARY KEY);
            CREATE TABLE saved_login_fill_audit (login_id TEXT NOT NULL);
            CREATE TABLE host_access_leases (id TEXT PRIMARY KEY);
            CREATE TABLE held_replies (id TEXT PRIMARY KEY);
            CREATE TABLE threads (id TEXT PRIMARY KEY, user_id TEXT, updated_at TEXT);
            CREATE TABLE messages (id TEXT, thread_id TEXT, seq INTEGER, created_at TEXT, role TEXT,
                metadata TEXT, active_turn_id TEXT);
            CREATE TABLE active_turns (thread_id TEXT);
            CREATE TABLE artifact_reconcile_receipts (thread_id TEXT, created_at TEXT);
            CREATE TABLE llm_usage (plan_node_id TEXT, model TEXT, context_manifest_id TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER, cache_creation_tokens INTEGER,
                plan_id TEXT, thread_id TEXT, created_at TEXT);
            CREATE TABLE artifact_registrations (origin_plan_node_id TEXT);
            CREATE TABLE continuity_entries (thread_id TEXT, history_epoch INTEGER, revision INTEGER,
                placement_revision INTEGER, state TEXT, placement_state TEXT);
            -- An older trigger for step 225 to replace, so its drop really runs.
            CREATE TRIGGER bump_plan_revision_node_update AFTER UPDATE OF state ON plan_nodes
            BEGIN UPDATE plans SET id=id WHERE 0; END;
            -- The indexes step 229 renames, so each drop really runs.
            CREATE INDEX idx_llm_usage_session ON llm_usage(thread_id, created_at);
            CREATE INDEX idx_active_turns_session ON active_turns(thread_id);
            CREATE INDEX idx_messages_session ON messages(thread_id, created_at);
            CREATE UNIQUE INDEX idx_messages_session_seq ON messages(thread_id, seq);
            CREATE UNIQUE INDEX idx_messages_id_session ON messages(id, thread_id);
            CREATE INDEX idx_artifact_reconcile_receipts_session
                ON artifact_reconcile_receipts(thread_id, created_at DESC);
            CREATE TABLE context_change_journal (details_json TEXT, created_at TEXT);
            CREATE TABLE outcome_events (subject_key TEXT, event_name TEXT);
            -- The unique indexes step 233 drops.
            CREATE UNIQUE INDEX idx_learning_loop_triage_subject ON outcome_events(subject_key)
                WHERE event_name='learning_loop.correction_triage';
            CREATE UNIQUE INDEX idx_learning_loop_outcome_subject ON outcome_events(subject_key)
                WHERE event_name='learning_loop.correction_outcome';
        """)
        for version in _PINNED_BODIES:
            events = []
            db.set_authorizer(lambda *event: (events.append(event), sqlite3.SQLITE_OK)[1])
            try:
                MIGRATIONS[version](db)
            finally:
                db.set_authorizer(None)
            assert events
            if version == 225:
                assert (sqlite3.SQLITE_DROP_TRIGGER, 'bump_plan_revision_node_update', 'plan_nodes') in {
                    event[:3] for event in events
                }, events
            if version == 229:
                assert (sqlite3.SQLITE_DROP_INDEX, 'idx_llm_usage_session', 'llm_usage') in {
                    event[:3] for event in events
                }, events
            assert all(_allowed(*event) or (
                version == 209 and event[:3] == (sqlite3.SQLITE_ALTER_TABLE, 'main', 'plans')
            ) or (
                version in (212, 213) and event[:3] == (sqlite3.SQLITE_ALTER_TABLE, 'main', 'saved_login_fill_audit')
            ) or (
                version == 214 and event[:3] in {
                    (sqlite3.SQLITE_ALTER_TABLE, 'main', 'host_access_leases'),
                    (sqlite3.SQLITE_CREATE_TRIGGER, 'trg_host_access_lease_saved_items_immutable',
                     'host_access_leases'),
                }
            ) or (
                version == 218 and event[:3] == (sqlite3.SQLITE_ALTER_TABLE, 'main', 'held_replies')
            ) or (
                # Replacing a trigger writes no table row: the drop, its schema-row delete,
                # and the create only.
                version == 225 and (event[:3] in {
                    (sqlite3.SQLITE_DROP_TRIGGER, 'bump_plan_revision_node_update', 'plan_nodes'),
                    (sqlite3.SQLITE_CREATE_TRIGGER, 'bump_plan_revision_node_update', 'plan_nodes'),
                } or event[:2] == (sqlite3.SQLITE_DELETE, 'sqlite_master'))
            ) or (
                # Renaming an index writes no table row either: the same three, on the two
                # names of one index over the same columns.
                version == 229 and (event[:3] in {
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_llm_usage_session', 'llm_usage'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_llm_usage_thread', 'llm_usage'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_artifact_reconcile_receipts_session',
                     'artifact_reconcile_receipts'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_artifact_reconcile_receipts_thread',
                     'artifact_reconcile_receipts'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_active_turns_session', 'active_turns'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_active_turns_thread', 'active_turns'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_messages_session', 'messages'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_messages_thread', 'messages'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_messages_session_seq', 'messages'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_messages_thread_seq', 'messages'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_messages_id_session', 'messages'),
                    (sqlite3.SQLITE_CREATE_INDEX, 'idx_messages_id_thread', 'messages'),
                } or event[:2] == (sqlite3.SQLITE_DELETE, 'sqlite_master'))
            ) or (
                # Adding a nullable column rewrites no row: the ALTER on the
                # usage ledger is the whole of step 230.
                version == 230 and event[:3] == (sqlite3.SQLITE_ALTER_TABLE, 'main', 'llm_usage')
            ) or (
                # Dropping an index writes no table row: the two drops and their schema-row deletes.
                version == 233 and (event[:3] in {
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_learning_loop_triage_subject', 'outcome_events'),
                    (sqlite3.SQLITE_DROP_INDEX, 'idx_learning_loop_outcome_subject', 'outcome_events'),
                } or event[:2] == (sqlite3.SQLITE_DELETE, 'sqlite_master'))
            ) for event in events), events
