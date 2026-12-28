"""Recover one identity after a file was moved outside CORSIA's tools."""

from __future__ import annotations

import logging
from pathlib import Path

from core.project_context import project_row_place
from infra.database import write_transaction
from registry import models, service
from registry.file_identity import MovedFileRecovery, external_identity_for_path
from registry.holding import surely_gone
from registry.identity_metadata import parse_metadata, sha256_file
from registry import relocate
from registry.relocation_identity import target_identity

log = logging.getLogger(__name__)


def _missing_hash_candidates(db, *, zone: str, digest: str) -> list[dict]:
    rows = db.execute(
        """SELECT * FROM artifact_identities
           WHERE state='active' AND integration='workspace' AND path IS NOT NULL
             AND json_extract(CASE WHEN json_valid(metadata) THEN metadata ELSE '{}'
                              END,'$.zone')=?
             AND json_extract(CASE WHEN json_valid(metadata) THEN metadata ELSE '{}'
                              END,'$.last_written_sha256')=?
           ORDER BY id""",
        (zone, digest),
    ).fetchall()
    return [dict(row) for row in rows
            if not Path(row["path"]).exists() and surely_gone(row["path"])]


def _in_target_scope(candidates: list[dict], target: Path, *, db) -> tuple[str | None, list[dict]]:
    """The scope ``target`` is known to be in, and the candidates known to be from it.

    A file with the same bytes in another project is that project's copy, not this
    one moved, so its record keeps its owner and comments. A record is from the
    project that left its folder (``note_folder_left``), or else from the scope its
    path is in.
    """
    from infra.config import WORKSPACE
    from registry.shared_principals import scope_reader

    if not candidates:
        return None, []
    known_scope = scope_reader(workspace=Path(WORKSPACE), db=db)
    scope = known_scope(target)
    if scope is None:
        return None, []
    return scope, [row for row in candidates if (_left_by(row) or known_scope(row["path"])) == scope]


def _left_by(record) -> str | None:
    """The project that had this record's folder and left it (``note_folder_left``)."""
    return parse_metadata(record["metadata"]).get(relocate.LEFT_BY_PROJECT)


def _project_row(project_id: str, *, db) -> tuple[str | None, str | None] | None:
    row = db.execute("SELECT name, path FROM projects WHERE id=?", (project_id,)).fetchone()
    return (row["name"], row["path"]) if row else None


def _row_holding(target: Path, project_id: str, *, db) -> tuple[str | None, str | None] | None:
    """The project's row as it is now, if the folder it names holds ``target``."""
    from infra.config import WORKSPACE

    row = _project_row(project_id, db=db)
    if row is None:
        return None
    folder = project_row_place(Path(WORKSPACE).expanduser().resolve(strict=False), {"name": row[0], "path": row[1]})
    return row if folder is not None and target.is_relative_to(folder) else None


def _still_in_scope(plan: MovedFileRecovery, current, *, db) -> bool:
    """Whether both files are still in the scope ``plan`` found them in; database only.

    A project that leaves the record's folder notes the record, and one that leaves
    the new file's folder names another folder in its own row. No project can take a
    file of the workspace's: a project's folder is directly inside ``projects/``.
    """
    from registry.shared_principals import WORKSPACE_SCOPE

    if plan.scope is None:
        return True
    if _left_by(current) != _left_by(plan.identity):
        return False
    if plan.scope == WORKSPACE_SCOPE:
        return True
    return plan.scope_row is not None and _project_row(plan.scope, db=db) == plan.scope_row


def note_folder_left(db, *, project_id: str, folder: Path) -> None:
    """Note whose the records in ``folder`` are, in the write that gives the project another folder.

    Their paths stay where they were, and a path says whose it is only while its
    project has the folder: later it may be no project's, or another's. A record an
    earlier project left there keeps that project's note, and a record that moves
    loses its note (``relocate._move_identity_path``).
    """
    note = f"$.{relocate.LEFT_BY_PROJECT}"
    db.execute(
        """UPDATE artifact_identities SET metadata=json_set(metadata,?,?)
           WHERE state='active' AND +integration='workspace' AND path>=? AND path<?
             AND CASE WHEN json_valid(metadata) THEN json_extract(metadata,'$.zone') IS NOT NULL
                       AND json_extract(metadata,?) IS NULL ELSE 0 END""",
        (note, project_id, f"{folder}/", f"{folder}0", note),
    )


def _validated_move(
    db,
    identity: dict,
    target: Path,
    *,
    zone: str,
    actor_thread_id: str,
) -> dict:
    source = Path(identity["path"])
    source_identity = service.normalize_file_path(str(source), db=db)
    if source_identity is None or source_identity[1] != zone:
        raise relocate.RelocationError("moved file changed registrable zones")
    relocate._reject_foreign_thread_tray(str(target), actor_thread_id)
    target_type, target_title = target_identity(identity, source, target)
    move = {
        "target_path": str(target),
        "target_external_id": external_identity_for_path(str(target), zone, db=db),
        "target_type": target_type,
        "target_title": target_title,
    }
    _reject_collision(db, identity, move)
    return move


def _reject_collision(db, identity: dict, move: dict) -> None:
    collision = models.find_identity_by_external_ids(
        "workspace", move["target_type"], (move["target_external_id"],), db=db,
    )
    if collision is not None and collision["id"] != identity["id"]:
        raise relocate.RelocationError(
            f"target identity already registered: {move['target_external_id']}"
        )


def plan_shared_moved_file_recovery(
    path: Path, actor_thread_id: str, db,
) -> MovedFileRecovery | None:
    """Plan a recovery only for the shared-document surface; reads, never writes."""
    from infra.config import WORKSPACE
    from registry.shared_principals import is_shared_document_path

    if not is_shared_document_path(path, workspace=WORKSPACE, db=db):
        return None
    return plan_moved_file_recovery(path, actor_thread_id=actor_thread_id, db=db)


def plan_moved_file_recovery(
    path: Path,
    *,
    actor_thread_id: str,
    db,
) -> MovedFileRecovery | None:
    """Find the unique missing active identity in ``path``'s own scope matching its hash."""
    target = path.expanduser().resolve(strict=False)
    if not target.is_file() or target.is_symlink():
        return None
    normalized = service.normalize_file_path(str(target), db=db)
    if normalized is None:
        return None
    _canonical, zone, _default = normalized
    scope, candidates = _in_target_scope(
        _missing_hash_candidates(db, zone=zone, digest=sha256_file(target)), target, db=db,
    )
    if len(candidates) != 1:
        if len(candidates) > 1:
            log.warning(
                "moved-file identity recovery is ambiguous for %s; candidates=%s",
                target,
                [candidate["id"] for candidate in candidates],
            )
        return None

    identity = candidates[0]
    move = _validated_move(
        db,
        identity,
        target,
        zone=zone,
        actor_thread_id=actor_thread_id,
    )
    scope_row = _row_holding(target, scope, db=db) if scope else None
    return MovedFileRecovery(identity, move, scope=scope, scope_row=scope_row)


def apply_moved_file_recovery(
    plan: MovedFileRecovery,
    *,
    actor_thread_id: str,
    db,
) -> dict | None:
    """Write a planned recovery; database only, so it may run under a writer."""
    identity, move = plan.identity, plan.move
    with write_transaction(db, scope="recover_moved_file_identity") as connection:
        current = connection.execute(
            "SELECT path, state, metadata FROM artifact_identities WHERE id=?", (identity["id"],),
        ).fetchone()
        if current is None or current["state"] != "active" or current["path"] != identity["path"]:
            return None
        if not _still_in_scope(plan, current, db=connection):
            return None
        _reject_collision(connection, identity, move)
        artifact = relocate.write_existing_move(
            identity,
            move,
            actor_thread_id=actor_thread_id,
            db=connection,
        )
        by_promote = plan.by_promote
        models.record_artifact_change(
            artifact_id=identity["id"],
            internal_event="relocated",
            external_id=move["target_external_id"],
            summary=(
                f"`{identity['path']}` was promoted to `{move['target_path']}` by the promote tool; it is still yours."
                if by_promote else
                f"`{identity['path']}` was moved to `{move['target_path']}` "
                "outside the file tools; it is still yours."
            ),
            provenance={
                "reason": "promoted" if by_promote else "moved_outside_tools",
                "source_path": identity["path"],
                "target_path": move["target_path"],
            },
            actor_thread_id=actor_thread_id,
            db=connection,
        )
    return artifact


def recover_moved_file_identity(
    path: Path,
    *,
    actor_thread_id: str,
    db,
) -> dict | None:
    """Relocate the unique missing active identity matching ``path``'s hash."""
    plan = plan_moved_file_recovery(path, actor_thread_id=actor_thread_id, db=db)
    if plan is None:
        return None
    return apply_moved_file_recovery(plan, actor_thread_id=actor_thread_id, db=db)
