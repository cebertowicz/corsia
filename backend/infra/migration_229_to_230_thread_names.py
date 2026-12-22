"""Schema 229 -> 230: stored session-named objects take thread names.

A CORSIA conversation is a thread: the tables and columns that hold one say so, and ``session``
is kept for a genuine provider, browser, sign-in or document session. A few stored object names
still say session where they mean thread. This step converts them, one function per table, so a
database upgraded today carries the names a fresh one declares. Seven such objects exist at 229:
the ``llm_usage`` index ``idx_llm_usage_session``, which keys on ``thread_id``; the
``artifact_reconcile_receipts`` index ``idx_artifact_reconcile_receipts_session``, which keys on
``thread_id`` and ``created_at``; the ``active_turns`` index ``idx_active_turns_session``, which
keys on ``thread_id``; the ``messages`` indexes ``idx_messages_session``,
``idx_messages_session_seq`` and ``idx_messages_id_session``, which key on ``thread_id``; and
the ``corsia_agent_thread_id`` settings row, whose stored JSON names the designated thread under
``session_id`` where a fresh install writes ``thread_id``.

SQLite has no ``RENAME INDEX``, so a rename drops the old name and creates the new one on the
same columns. That writes no table row, but building an index reads its whole table, so the time
this step takes grows with ``messages`` and ``llm_usage``. The settings conversion reads and
rewrites exactly that one row and no other.

Runs inside the runner's transaction; it never commits or rolls back.
"""

from __future__ import annotations

import json
import sqlite3

OLD_INDEX = "idx_llm_usage_session"
INDEX = "idx_llm_usage_thread"
#: The settings row whose stored JSON object this step re-keys. The key itself is not renamed;
#: only the JSON inside the value changes, from the ``session_id`` form to ``thread_id``.
#: The frozen literals are the shapes ``infra.corsia_agent`` wrote and reads at 229/230.
SETTINGS_KEY = "corsia_agent_thread_id"
OLD_JSON_KEY = "session_id"
NEW_JSON_KEY = "thread_id"
#: The statement ``infra.usage_schema`` declares, frozen here as literal text rather than imported:
#: a step must keep writing what it wrote the day it landed, whatever the live schema text becomes
#: later. The layout is the declaration's own, and
#: ``tests/test_migration_229_to_230_thread_names.py`` compares the stored text exactly.
CREATE_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {INDEX}\n"
    "        ON llm_usage(thread_id, created_at)"
)
#: ``infra.schema`` declares the two below too; frozen the same way, for the same reason.
OLD_RECEIPTS_INDEX = "idx_artifact_reconcile_receipts_session"
RECEIPTS_INDEX = "idx_artifact_reconcile_receipts_thread"
CREATE_RECEIPTS_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {RECEIPTS_INDEX}\n"
    "        ON artifact_reconcile_receipts(thread_id, created_at DESC)"
)
OLD_ACTIVE_TURNS_INDEX = "idx_active_turns_session"
ACTIVE_TURNS_INDEX = "idx_active_turns_thread"
CREATE_ACTIVE_TURNS_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {ACTIVE_TURNS_INDEX} ON active_turns(thread_id)"
)
#: The three ``messages`` indexes, as (old name, declaration under the new name).
#: ``infra.schema`` declares the first two and ``infra.delivery_foundation_schema`` the third.
#: SQLite stores the text after the name as written, trailing whitespace included, so the third
#: keeps its declaration's.
MESSAGES_INDEXES = (
    (
        "idx_messages_session",
        "CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id, created_at)",
    ),
    (
        "idx_messages_session_seq",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_thread_seq\n"
        "        ON messages(thread_id, seq)",
    ),
    (
        "idx_messages_id_session",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_id_thread\n"
        "        ON messages(id, thread_id)\n    ",
    ),
)


def rename_llm_usage_thread_index(conn: sqlite3.Connection) -> None:
    """The ``llm_usage`` thread index, under the name it carries from 230 on."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "llm_usage" not in tables:
        return
    conn.execute(f"DROP INDEX IF EXISTS {OLD_INDEX}")
    conn.execute(CREATE_INDEX)


def rename_artifact_receipts_thread_index(conn: sqlite3.Connection) -> None:
    """The ``artifact_reconcile_receipts`` thread index, under the name it carries from 230 on."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "artifact_reconcile_receipts" not in tables:
        return
    conn.execute(f"DROP INDEX IF EXISTS {OLD_RECEIPTS_INDEX}")
    conn.execute(CREATE_RECEIPTS_INDEX)


def rename_active_turns_thread_index(conn: sqlite3.Connection) -> None:
    """The ``active_turns`` thread index, under the name it carries from 230 on.

    ``infra.audit_plan_activity`` forces this index by name, so a database still on the old name
    refuses that read.
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "active_turns" not in tables:
        return
    conn.execute(f"DROP INDEX IF EXISTS {OLD_ACTIVE_TURNS_INDEX}")
    conn.execute(CREATE_ACTIVE_TURNS_INDEX)


def rename_messages_thread_indexes(conn: sqlite3.Connection) -> None:
    """The three ``messages`` thread indexes, under the names they carry from 230 on.

    ``api.audit_tool_results`` and ``jobs.machinery_cost`` force the first by name, so a database
    still on the old name refuses those reads. Each unique index is rebuilt over rows its old one
    already kept unique, so the rebuild cannot meet a duplicate.
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "messages" not in tables:
        return
    for old_name, create in MESSAGES_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {old_name}")
        conn.execute(create)


def convert_corsia_agent_thread_key(conn: sqlite3.Connection) -> None:
    """The CORSIA agent designation's stored JSON, under the key it carries from 230 on.

    This is the stored form a fresh install's writer produces, not an edit of the designation:
    the row keeps its key, its thread and its ``updated_at``. Only the one shape the writer used
    at 229 is rewritten -- a JSON object whose only key is ``session_id`` holding a non-blank
    string or null. Any other value (malformed JSON, not an object, other or extra keys, a
    non-string or blank id, or the new form already) is left byte for byte, so the decoder still
    raises on corrupt values instead of the migration laundering them. Idempotent: a converted
    row is in the new form and is left alone.
    """
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "settings" not in tables:
        return
    row = conn.execute(
        "SELECT value FROM settings WHERE key=?", (SETTINGS_KEY,)
    ).fetchone()
    if row is None:
        return
    try:
        value = json.loads(row[0])
    except (TypeError, ValueError):
        return
    if not isinstance(value, dict) or set(value) != {OLD_JSON_KEY}:
        return
    thread_id = value[OLD_JSON_KEY]
    if thread_id is not None and (not isinstance(thread_id, str) or not thread_id.strip()):
        return
    conn.execute(
        "UPDATE settings SET value=? WHERE key=?",
        (json.dumps({NEW_JSON_KEY: thread_id}), SETTINGS_KEY),
    )


def migrate_229_to_230(conn: sqlite3.Connection) -> None:
    rename_llm_usage_thread_index(conn)
    convert_corsia_agent_thread_key(conn)
    rename_artifact_receipts_thread_index(conn)
    rename_active_turns_thread_index(conn)
    rename_messages_thread_indexes(conn)
