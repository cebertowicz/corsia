"""Transaction-ordered identities for saved credentials and their choices."""

import sqlite3


def next_revision(db: sqlite3.Connection) -> int:
    """Allocate a unique, monotonically increasing credential revision in this write."""
    row = db.execute(
        'INSERT INTO credential_sequence (id,value) VALUES (1,1) '
        'ON CONFLICT(id) DO UPDATE SET value=value+1 RETURNING value'
    ).fetchone()
    return int(row[0])


def current(db: sqlite3.Connection) -> int:
    row = db.execute('SELECT value FROM credential_sequence WHERE id=1').fetchone()
    return int(row[0]) if row else 0


def mark_thread_deleted(db: sqlite3.Connection, thread_id: str) -> None:
    revision = next_revision(db)
    db.execute('INSERT INTO credential_thread_removals (thread_id,revision) VALUES (?,?) '
               'ON CONFLICT(thread_id) DO UPDATE SET revision=excluded.revision', (thread_id, revision))


def get(db: sqlite3.Connection, kind: str, credential_id: str) -> int | None:
    row = db.execute('SELECT generation FROM credential_generations WHERE kind=? AND credential_id=?',
                     (kind, credential_id)).fetchone()
    return int(row[0]) if row else None


def read_snapshot(db: sqlite3.Connection, kind: str, credential_id: str, thread_id: str) -> tuple[int | None, int | None]:
    """Capture identities that must not change across a value read."""
    marker = db.execute('SELECT revision FROM credential_thread_removals WHERE thread_id=?', (thread_id,)).fetchone()
    return get(db, kind, credential_id), int(marker[0]) if marker else None


def advance(db: sqlite3.Connection, kind: str, credential_id: str) -> int:
    generation = next_revision(db)
    db.execute('INSERT INTO credential_generations (kind,credential_id,generation) VALUES (?,?,?) '
               'ON CONFLICT(kind,credential_id) DO UPDATE SET generation=excluded.generation',
               (kind, credential_id, generation))
    return generation


def ensure(db: sqlite3.Connection, kind: str, credential_id: str) -> int:
    generation = get(db, kind, credential_id)
    return generation if generation is not None else advance(db, kind, credential_id)


def remove(db: sqlite3.Connection, kind: str, credential_id: str) -> None:
    db.execute('DELETE FROM credential_generations WHERE kind=? AND credential_id=?', (kind, credential_id))
    db.execute('DELETE FROM credential_scope_removals WHERE kind=? AND credential_id=?', (kind, credential_id))
