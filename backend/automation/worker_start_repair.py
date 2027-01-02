"""Restore missing worker start directories left by older settlement code."""

from loguru import logger


def repair_worker_start_dirs() -> None:
    """Repair stored start paths of surviving confined children.

    Remove after every install has booted a release containing #3531.
    """
    from automation.worker_inputs import matching_start_dirs
    from core.project_context import resolve_project_row_paths
    from core.workspace_layout import ThreadRootResolver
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

    groups: dict[tuple[str, str | None, str | None, str | None], list[str]] = {}
    for owner, project_id, project_name, project_path, mode, raw_dirs in rows:
        try:
            dirs = parse(mode, raw_dirs)
            if dirs:
                groups.setdefault((owner, project_id, project_name, project_path), []).extend(dirs)
        except ConfinementRecordDamaged as error:
            logger.warning("worker start directory repair skipped: {}", error)

    repaired = 0
    resolver = ThreadRootResolver()
    project_roots = {}
    for (owner, project_id, project_name, project_path), dirs in groups.items():
        try:
            root = WORKSPACE
            if project_id:
                if project_name is None and project_path is None:
                    continue
                project_key = (project_id, project_name, project_path)
                if project_key not in project_roots:
                    _, project_roots[project_key] = resolve_project_row_paths(
                        WORKSPACE, project_name=project_name, raw_path=project_path,
                    )
                root = project_roots[project_key]
                if root is None:
                    continue
            folder = resolver.root(root, owner) / "workers"
            if not folder.is_dir():
                continue
            try:
                existing = {path.name for path in folder.iterdir()}
            except OSError:
                # A writable but unreadable directory can still accept mkdir.
                existing = set()
            for path in matching_start_dirs(folder, tuple(dirs)):
                if path.name in existing:
                    continue
                try:
                    path.mkdir()
                except FileExistsError:
                    continue
                repaired += 1
                existing.add(path.name)
        except (OSError, ValueError) as error:
            logger.warning("worker start directory repair skipped: {}", error)
    if repaired:
        logger.warning("repaired {} worker start directories", repaired)
