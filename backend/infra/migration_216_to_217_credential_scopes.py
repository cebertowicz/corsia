"""Schema 216 -> 217: persistent credential choices, initially empty."""
import sqlite3

CREDENTIAL_SCOPES_SQL = """
    CREATE TABLE IF NOT EXISTS credential_scopes (
        kind TEXT NOT NULL CHECK (kind IN ('login', 'item')),
        credential_id TEXT NOT NULL,
        selection TEXT NOT NULL,
        revision INTEGER NOT NULL,
        PRIMARY KEY (kind, credential_id)
    )
"""


CREDENTIAL_ITEM_SITES_SQL = """
    CREATE TABLE IF NOT EXISTS credential_item_sites (
        credential_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        site TEXT NOT NULL,
        PRIMARY KEY (credential_id, agent_id, site)
    )
"""


CREDENTIAL_SEQUENCE_SQL = """
    CREATE TABLE IF NOT EXISTS credential_sequence (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        value INTEGER NOT NULL
    )
"""

CREDENTIAL_GENERATIONS_SQL = """
    CREATE TABLE IF NOT EXISTS credential_generations (
        kind TEXT NOT NULL CHECK (kind IN ('login', 'item')),
        credential_id TEXT NOT NULL,
        generation INTEGER NOT NULL,
        PRIMARY KEY (kind, credential_id)
    )
"""

CREDENTIAL_REMOVALS_SQL = """
    CREATE TABLE IF NOT EXISTS credential_scope_removals (
        kind TEXT NOT NULL CHECK (kind IN ('login', 'item')),
        credential_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        PRIMARY KEY (kind, credential_id, agent_id)
    )
"""


CREDENTIAL_THREAD_REMOVALS_SQL = """
    CREATE TABLE IF NOT EXISTS credential_thread_removals (
        thread_id TEXT PRIMARY KEY,
        revision INTEGER NOT NULL
    )
"""


def migrate_216_to_217(conn: sqlite3.Connection) -> None:
    conn.execute(CREDENTIAL_SCOPES_SQL)
    conn.execute(CREDENTIAL_ITEM_SITES_SQL)
    conn.execute(CREDENTIAL_SEQUENCE_SQL)
    conn.execute(CREDENTIAL_GENERATIONS_SQL)
    conn.execute(CREDENTIAL_REMOVALS_SQL)
    conn.execute(CREDENTIAL_THREAD_REMOVALS_SQL)
