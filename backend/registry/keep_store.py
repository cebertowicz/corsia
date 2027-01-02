"""The single durable writer for file Keep marks."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import logging
from pathlib import Path

from infra.database import TransactionOwnershipError, write_transaction
from infra.write_effects import after_commit

log = logging.getLogger(__name__)

_WRITE_KEEP = """INSERT INTO file_keeps(path,kept_at,kept_by_kind,kept_by_id,source)
                 VALUES (?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                   kept_at=excluded.kept_at, kept_by_kind=excluded.kept_by_kind,
                   kept_by_id=excluded.kept_by_id, source=excluded.source
                 WHERE julianday(excluded.kept_at) > julianday(file_keeps.kept_at)"""


def write_keep(path: str | Path, *, kind: str, by_id: str | None, source: str,
               db, at: str | None = None) -> None:
    """Keep a resolved local path, retaining the newest mark on backfill or retry."""
    canonical = str(Path(path).expanduser().resolve(strict=False))
    write_resolved_keep(canonical, kind=kind, by_id=by_id, source=source, db=db, at=at)


def write_resolved_keep(canonical: str, *, kind: str, by_id: str | None, source: str,
                        db, at: str | None = None) -> None:
    """Write an already resolved local path without consulting the filesystem."""
    when = at or datetime.now(timezone.utc).isoformat()
    with write_transaction(db, scope="write_file_keep") as connection:
        connection.execute(_WRITE_KEEP, (canonical, when, kind, by_id, source))
        from registry.keep_facts import apply_keep

        apply_keep(connection, canonical, when, source)


def write_entry_keeps(entries: Sequence[str], *, at: str, db) -> None:
    """Keep many cleanup entries, each by its own path, for the platform's own one-time marking.

    One statement for all, because every other write waits meanwhile. No agent made
    these, so they name none.
    """
    if not entries:
        return
    source = "migrated_marker"
    with write_transaction(db, scope="write_entry_keeps") as connection:
        connection.executemany(_WRITE_KEEP, [(entry, at, "agent", None, source) for entry in entries])
        from registry.keep_facts import apply_entry_keeps

        apply_entry_keeps(connection, entries, at, source)


def keep_person_comment(artifact_id: str, author_kind: str, now: str, db) -> None:
    """Keep a document only for a newly created person's comment."""
    if author_kind == 'user':
        _keep_safely(artifact_id, source='comment', db=db, at=now)


def keep_artifact(artifact_id: str, *, kind: str, by_id: str | None,
                  source: str, db, at: str | None = None) -> bool:
    """Keep the local path of an active artifact; return whether it had one."""
    row = db.execute("SELECT path FROM artifact_identities WHERE id=? AND state='active'", (artifact_id,)).fetchone()
    path = row[0] if row else None
    if not path or "://" in path:
        return False
    write_keep(path, kind=kind, by_id=by_id, source=source, db=db, at=at)
    return True


def _keep_safely(artifact_id: str, *, source: str, db, at: str | None = None) -> None:
    """Roll back only a failed Keep mark, preserving its caller's transaction."""
    try:
        with write_transaction(db, scope='keep_artifact_safely'):
            keep_artifact(artifact_id, kind='shown', by_id=None, source=source, db=db, at=at)
    except Exception:
        log.exception('Keep mark not written for %s document', source)


def keep_review_ask(artifact_id: str, *, db) -> None:
    """Keep a document raised to the person in a review ask, never failing the ask.

    Inside a write_transaction the keep waits for the ask's commit. An unowned
    implicit transaction cannot report its commit, so the keep runs inside it.
    The shared helper isolates and logs a failure in either case.
    """
    def keep() -> None:
        _keep_safely(artifact_id, source='review', db=db)

    try:
        after_commit(db, keep)
    except TransactionOwnershipError:
        keep()
