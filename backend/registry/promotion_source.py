"""What a promote would move, and where to: every check that needs no side effect, so a caller can run them first."""

from __future__ import annotations

from pathlib import Path

from core.workspace_layout import resolve_thread_working_root
from doceditor.comment_transfer import refuse_if_occupied
from registry import service
from registry.shared_documents import _scope_root, resolve_shared_target
from registry.shared_target import SharedTarget
from registry.shared_write_errors import DurableWritePolicyError


def _promotion_source(
    source: Path, category: str, *, thread_id: str, project_id: str | None, workspace: Path, db,
) -> tuple[Path, Path]:
    """``(scope_root, source_path)``: one exact regular file under the calling thread's own working root."""
    if not isinstance(category, str) or not category or Path(category).name != category:
        raise DurableWritePolicyError("Promotion requires one approved shared category name.")
    scope_root, _authoritative_project = _scope_root(
        workspace=workspace, thread_id=thread_id, project_id=project_id, direct_user=False, db=db,
    )
    working_root = resolve_thread_working_root(scope_root, thread_id).resolve(strict=False)
    source_input = source.expanduser()
    if not source_input.is_absolute():
        source_input = workspace / source_input
    source_path = source_input.resolve(strict=False)
    if not source_path.is_file() or source_path.is_symlink():
        raise DurableWritePolicyError(f"Promotion source is not a regular file: {source}")
    if source_path == working_root or not source_path.is_relative_to(working_root):
        raise DurableWritePolicyError("Only a file under the exact owning thread working root can be promoted.")
    return scope_root, source_path


def checked_promotion(
    source: Path, category: str, *, thread_id: str, project_id: str | None, workspace: Path,
    description: str | None, owner: str | None, update_trigger: str | None, db,
) -> tuple[Path, SharedTarget]:
    """``(source_path, target)`` for a promote of ``source`` into ``category``, else a refusal.

    Nothing is written or held here: a taken name is refused, and for a new one the shared-target check only
    reads. Comments on both the file and a document already registered at the new path are refused too, on the
    same two rows ``settle_promoted_source`` would join once the file has moved. ``promote_file`` calls it
    first, and so does a caller that must hold the file's path before the move, so a call refused here never
    touches anyone's open document.
    """
    scope_root, source_path = _promotion_source(
        source, category, thread_id=thread_id, project_id=project_id, workspace=workspace, db=db,
    )
    target = scope_root / "shared" / category / source_path.name
    if target.exists():
        raise DurableWritePolicyError(f"Promotion destination already exists: {target}")
    shared = resolve_shared_target(
        target, workspace=workspace, thread_id=thread_id, project_id=project_id, description=description,
        direct_user=False, db=db, owner=owner, update_trigger=update_trigger,
    )
    if shared is None:  # pragma: no cover - target is constructed under shared/
        raise DurableWritePolicyError("Promotion destination is not durable shared scope.")
    leaving = service.find_file_identity(str(source_path), db=db)
    there = service.find_file_identity(str(shared.path), db=db)
    if leaving is not None and there is not None:
        refuse_if_occupied(db, from_artifact_id=leaving["id"], to_artifact_id=there["id"])
    return source_path, shared
