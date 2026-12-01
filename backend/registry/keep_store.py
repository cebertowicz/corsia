"""The single durable writer for file Keep marks."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from infra.database import write_transaction


def write_keep(path: str | Path, *, kind: str, by_id: str | None, source: str,
               db, at: str | None = None) -> None:
    """Keep a resolved local path, retaining the newest mark on backfill or retry."""
    canonical = str(Path(path).expanduser().resolve(strict=False))
    when = at or datetime.now(timezone.utc).isoformat()
    with write_transaction(db, scope="write_file_keep") as connection:
        connection.execute(
            """INSERT INTO file_keeps(path,kept_at,kept_by_kind,kept_by_id,source)
               VALUES (?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                 kept_at=excluded.kept_at, kept_by_kind=excluded.kept_by_kind,
                 kept_by_id=excluded.kept_by_id, source=excluded.source
               WHERE julianday(excluded.kept_at) > julianday(file_keeps.kept_at)""",
            (canonical, when, kind, by_id, source),
        )
        from registry.keep_facts import apply_keep

        apply_keep(connection, canonical, when, source)


def keep_person_comment(artifact_id: str, author_kind: str, now: str, db) -> None:
    """Keep a document only for a newly created person's comment."""
    if author_kind == 'user':
        keep_artifact(artifact_id, kind='shown', by_id=None, source='comment', db=db, at=now)


def keep_artifact(artifact_id: str, *, kind: str, by_id: str | None,
                  source: str, db, at: str | None = None) -> bool:
    """Keep the local path of an active artifact; return whether it had one."""
    row = db.execute("SELECT path FROM artifact_identities WHERE id=? AND state='active'", (artifact_id,)).fetchone()
    path = row[0] if row else None
    if not path or "://" in path:
        return False
    write_keep(path, kind=kind, by_id=by_id, source=source, db=db, at=at)
    return True
