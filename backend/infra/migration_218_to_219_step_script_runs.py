"""Schema 218 to 219: queue runs that settle workflow steps."""

import sqlite3

from infra.continuation_schema import STEP_SCRIPT_RUNS_SQL


def migrate_218_to_219(conn: sqlite3.Connection) -> None:
    for statement in STEP_SCRIPT_RUNS_SQL.split(";"):
        if statement.strip():
            conn.execute(statement)
