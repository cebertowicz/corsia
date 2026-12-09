"""Schema 218 to 219: queue runs that settle workflow steps, and keep a held send's version."""

import sqlite3

from infra.continuation_schema import STEP_SCRIPT_RUNS_SQL


def migrate_218_to_219(conn: sqlite3.Connection) -> None:
    for statement in STEP_SCRIPT_RUNS_SQL.split(";"):
        if statement.strip():
            conn.execute(statement)
    if "version" not in {row[1] for row in conn.execute("PRAGMA table_info(held_replies)")}:
        conn.execute("ALTER TABLE held_replies ADD COLUMN version TEXT")
