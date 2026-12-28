"""Rebuild the policy decision a durable write intent persisted, for startup recovery."""

from __future__ import annotations

import logging
from pathlib import Path
import sqlite3

from infra.database import SchemaVersionError, TransactionOwnershipError
from infra.db_connection import LaneWriteError
from infra.db_loop_guard import LoopThreadWriteError
from registry import service
from registry.shared_principals import artifact_owner, project_holding, project_roots, require_placed
from registry.shared_target import SharedTarget


logger = logging.getLogger(__name__)


def remove_created_parent(path: Path) -> None:
    """Remove an unpublished category directory, failing on foreign contents."""
    try:
        path.rmdir()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RuntimeError(
            f"Unpublished shared category contains unexpected files: {path}"
        ) from exc


def recover_intents(db, workspace: Path, recover_one) -> None:
    """Hold document failures; propagate database faults. Cleanup remains best effort."""
    rows = db.execute(
        "SELECT * FROM durable_write_intents ORDER BY created_at,id"
    ).fetchall()
    for raw in rows:
        try:
            recover_one(dict(raw), workspace=workspace, db=db)
        except (sqlite3.Error, TransactionOwnershipError, SchemaVersionError, LaneWriteError, LoopThreadWriteError):
            if db.in_transaction:
                db.rollback()
            raise
        except Exception:
            if db.in_transaction:
                db.rollback()
            logger.exception(
                "Could not recover durable write intent %s for %s.",
                raw["id"], raw["target_path"],
            )


def recovery_shared_target(target: Path, row: dict, *, workspace: Path, db) -> SharedTarget:
    """Rebuild the policy decision already persisted in an interrupted intent.

    Raises for a file that may belong to a project whose folder doesn't resolve, so its save stays held.
    """
    require_placed(target, workspace=workspace, db=db)
    actor = str(row["actor_thread_id"])
    held_by = project_holding(target, project_roots(workspace=workspace, db=db))
    scope_id = held_by[1] if held_by else "workspace"
    category_root = target.parent
    artifact = service.find_file_identity(str(target), db=db)
    owner = artifact_owner(str(artifact["id"]), db=db) if artifact is not None else None
    return SharedTarget(
        target,
        category_root,
        category_root / "INDEX.md",
        bool(row["created_parent"]),
        scope_id,
        actor_principal=str(owner or actor),
        owner_thread_id=str(owner) if owner else None,
    )
