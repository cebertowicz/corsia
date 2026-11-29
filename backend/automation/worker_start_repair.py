"""Restore missing worker start directories left by older settlement code."""

from loguru import logger


def repair_worker_start_dirs() -> None:
    """Repair only stored start paths belonging to surviving confined children."""
    from automation.worker_inputs import matching_start_dirs
    from core.project_context import resolve_project_row_paths
    from core.workspace_layout import resolve_thread_root
    from infra.config import WORKSPACE
    from infra.database import get_db
    from infra.thread_confinement import ConfinementRecordDamaged, parse

    db = get_db()
    try:
        rows = db.execute(
            "SELECT parent.id, parent.project_id, project.name, project.path, "
            "child.confinement, child.confined_read_dirs FROM threads child "
            "JOIN threads parent ON parent.id=child.spawned_by "
            "LEFT JOIN projects project ON project.id=parent.project_id "
            "WHERE child.confinement IS NOT NULL "
            "AND COALESCE(child.lifecycle_state, 'active') != 'purged'"
        ).fetchall()
    finally:
        db.close()

    repaired = 0
    for owner, project_id, project_name, project_path, mode, raw_dirs in rows:
        try:
            dirs = parse(mode, raw_dirs)
            root = WORKSPACE
            if project_id:
                if project_name is None and project_path is None:
                    continue
                _, root = resolve_project_row_paths(
                    WORKSPACE, project_name=project_name, raw_path=project_path,
                )
                if root is None:
                    continue
            folder = resolve_thread_root(root, owner) / "workers"
            if not folder.is_dir():
                continue
            for path in matching_start_dirs(folder, dirs or ()):
                try:
                    path.mkdir()
                except FileExistsError:
                    continue
                repaired += 1
        except (ConfinementRecordDamaged, OSError, ValueError) as error:
            logger.warning("worker start directory repair skipped: {}", error)
    if repaired:
        logger.info("repaired {} worker start directories", repaired)
