"""Schema 221 -> 222: sites for which a person declined future login offers."""
import sqlite3


NEVER_SITES_SQL = """
    CREATE TABLE IF NOT EXISTS saved_login_never_sites (
        person_id TEXT NOT NULL,
        site TEXT NOT NULL,
        PRIMARY KEY (person_id, site)
    )
"""


def migrate_221_to_222(conn: sqlite3.Connection) -> None:
    conn.execute(NEVER_SITES_SQL)
