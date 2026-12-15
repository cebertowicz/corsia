"""Cleanup's durable removal record and the Files lists that saw it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from infra.database import write_transaction
from registry import models
from registry.view import _pane_visible_where


def record_removal(path: str | Path, *, owner_thread_id: str | None, is_folder: bool,
                   db, now: datetime | None = None) -> int:
    """Record one removed entry and retire its identities in the same transaction."""
    now = now or datetime.now(timezone.utc)
    canonical = str(Path(path).expanduser().resolve(strict=False))
    with write_transaction(db, scope="record_cleanup_removal") as connection:
        from registry.keep_facts import invalidate

        invalidate(connection, canonical)
        identities = connection.execute(
            "SELECT id FROM artifact_identities WHERE state='active' AND path=? ORDER BY id", (canonical,),
        ).fetchall()
        ids = [row[0] for row in identities]
        where, parameters = _pane_visible_where()
        # Bind the thread slot to each registration's own thread to apply the
        # exact live-pane predicate to every thread in one query.
        every_thread = where.replace("r.parent_thread_id=?", "r.parent_thread_id=r.parent_thread_id", 1)
        visible = connection.execute(
            f"""SELECT DISTINCT r.parent_thread_id FROM artifact_identities i
                JOIN artifact_registrations r ON r.artifact_id=i.id
                WHERE {every_thread} AND i.path=?""", (*parameters, canonical),
        ).fetchall()
        removal_id = connection.execute(
            "INSERT INTO file_removals(path,removed_at,owner_thread_id,is_folder,artifact_id) VALUES (?,?,?,?,?)",
            (canonical, now.isoformat(), owner_thread_id, int(is_folder), ids[0] if ids else None),
        ).lastrowid
        connection.executemany(
            "INSERT INTO file_removal_panes(removal_id,thread_id) VALUES (?,?)",
            [(removal_id, row[0]) for row in visible],
        )
        for artifact_id in ids:
            models.retire(artifact_id, tombstone=True, cause="cleanup", db=connection)
        # FK7: approved file keep and cleanup design, project owner's decision 2026-12-01.
        cutoff = (now - timedelta(days=30)).isoformat()
        connection.execute("DELETE FROM file_removal_panes WHERE removal_id IN "
                           "(SELECT id FROM file_removals WHERE julianday(removed_at)<julianday(?))", (cutoff,))
        connection.execute("DELETE FROM file_removals WHERE julianday(removed_at)<julianday(?)", (cutoff,))
        return removal_id


def removed_for_thread(db, thread_id: str, now: datetime) -> list[dict]:
    """List only entries present on this thread's pane when cleanup removed them."""
    # FK7: approved file keep and cleanup design, project owner's decision 2026-12-01.
    cutoff = (now - timedelta(days=30)).isoformat()
    rows = db.execute(
        """SELECT d.path,d.removed_at,d.is_folder,d.artifact_id FROM file_removal_panes p
           JOIN file_removals d ON d.id=p.removal_id
           WHERE p.thread_id=? AND julianday(d.removed_at)>=julianday(?)
           ORDER BY d.removed_at DESC,d.id DESC""", (thread_id, cutoff),
    ).fetchall()
    return [dict(row) for row in rows]
