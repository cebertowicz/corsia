"""Per-person origins for which the person declined future save offers."""
from __future__ import annotations

import sqlite3

from infra.saved_logins import normalized_site


def contains(db: sqlite3.Connection, person_id: str, site: str) -> bool:
    return db.execute('SELECT 1 FROM saved_login_never_sites WHERE person_id=? AND site=?',
                      (person_id, normalized_site(site))).fetchone() is not None


def add(db: sqlite3.Connection, person_id: str, site: str) -> None:
    db.execute('INSERT OR IGNORE INTO saved_login_never_sites (person_id,site) VALUES (?,?)',
               (person_id, normalized_site(site)))


def remove(db: sqlite3.Connection, person_id: str, site: str) -> None:
    db.execute('DELETE FROM saved_login_never_sites WHERE person_id=? AND site=?',
               (person_id, normalized_site(site)))


def list_sites(db: sqlite3.Connection, person_id: str) -> list[str]:
    return [row[0] for row in db.execute('SELECT site FROM saved_login_never_sites WHERE person_id=? ORDER BY site',
                                        (person_id,))]
