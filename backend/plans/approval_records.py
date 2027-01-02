"""The single writer for approved artifact records."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def record_approval(
    db: sqlite3.Connection, *, artifact_id: str, node_id: str | None,
    source: str, source_id: str | None, doc_sha256: str | None, copy_path: str | None,
    images: list[dict], not_kept: str | None = None, prepared=None,
) -> None:
    """Record one prepared version in the caller's transaction.

    A person's latest direct save supersedes their previous direct save. Approval
    and suggestion rows remain part of the record.
    """
    if source == "save":
        from infra.write_effects import after_commit

        previous = db.execute(
            "SELECT copy_path,images FROM artifact_approvals WHERE artifact_id=? AND source='save'", (artifact_id,),
        ).fetchall()
        db.execute("DELETE FROM artifact_approvals WHERE artifact_id=? AND source='save'", (artifact_id,))
        if previous:
            def clean_previous():
                _delete_unreferenced(db, [path for row in previous for path in _kept_paths(row)])
            after_commit(db, clean_previous)
    db.execute(
        "INSERT INTO artifact_approvals (artifact_id,node_id,source,source_id,doc_sha256,copy_path,not_kept,images,at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (artifact_id, node_id, source, source_id, doc_sha256, copy_path, not_kept, json.dumps(images),
         datetime.now(timezone.utc).isoformat()),
    )
    if prepared is not None:
        from infra.write_effects import after_commit
        after_commit(db, prepared.restore_missing)


def _kept_paths(row: sqlite3.Row) -> list[str]:
    """The copy files one record names: its page and each kept image."""
    page = [row["copy_path"]] if row["copy_path"] is not None else []
    return [*page, *(image["copy_path"] for image in json.loads(row["images"]) if "copy_path" in image)]


def _delete_unreferenced(db: sqlite3.Connection, paths: list[str]) -> None:
    """Recheck committed records before removing copy files no record names.

    A record names a file by its path: the same bytes kept in two folders are two copies.
    """
    from plans.approval_copies import copy_lock

    with copy_lock:
        unnamed = [path for path in paths if db.execute(
            "SELECT 1 FROM artifact_approvals WHERE copy_path=? LIMIT 1", (path,)).fetchone() is None]
        if not unnamed:
            return
        # One pass over the kept images for all the paths, since no index reaches inside them.
        as_image = {row[0] for row in db.execute(
            "SELECT json_extract(i.value, '$.copy_path') FROM artifact_approvals a, json_each(a.images) i "
            "WHERE json_extract(i.value, '$.copy_path') IN (SELECT value FROM json_each(?))", (json.dumps(unnamed),),
        )}
        for path in unnamed:
            if path not in as_image:
                Path(path).unlink(missing_ok=True)


class ApprovalChangedDuringSave(RuntimeError):
    """The approval state changed between preparation and registration."""


def record_saved_version(db: sqlite3.Connection, artifact_id: str, prepared, accepted: tuple[str, ...] = (), *, retry: bool = False) -> bool:
    """Recheck and record a person's save in its registration transaction."""
    exists = db.execute("SELECT 1 FROM artifact_approvals WHERE artifact_id=? LIMIT 1", (artifact_id,)).fetchone() is not None
    if exists != (prepared is not None) and (exists or retry):
        raise ApprovalChangedDuringSave("Approval changed during save. Please try again.")
    if not exists or prepared is None:
        return False
    version = {"doc_sha256": prepared.doc_sha256, "copy_path": prepared.copy_path,
               "not_kept": prepared.not_kept, "images": prepared.images, "prepared": prepared}
    if accepted:
        from plans.user_ask import raised_asks
        if raised_asks(db, artifact_id):
            return False
        for suggestion_id in accepted:
            record_approval(db, artifact_id=artifact_id, node_id=None, source="suggestion",
                            source_id=suggestion_id, **version)
    else:
        record_approval(db, artifact_id=artifact_id, node_id=None, source="save", source_id=None, **version)
    return True
