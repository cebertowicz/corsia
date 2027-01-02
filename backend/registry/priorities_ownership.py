"""Person ownership for project and agent priorities documents."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import stat

from loguru import logger

from core.workspace_layout import ABSENT_ERRNOS


def _at_priorities_location(path: Path, root: Path, *, project: bool) -> bool:
    """True when the resolved path sits at a priorities location under the resolved root."""
    try:
        parts = path.resolve(strict=False).relative_to(root).parts
    except ValueError:
        return False
    return ((project and parts == ("context", "PRIORITIES.md"))
            or (len(parts) == 4 and parts[0] == ".threads" and bool(parts[1])
                and parts[2:] == ("context", "PRIORITIES.md")))


def is_priorities_path(path: Path, *, workspace: Path, db) -> bool:
    """Identify only priorities files at the two instruction-file locations."""
    from registry.shared_principals import document_project

    root, project_id = document_project(path, workspace=workspace, db=db)
    return _at_priorities_location(path, root, project=project_id is not None)


def agent_priorities_files(thread_id: str, *, workspace: Path, db) -> list[Path]:
    """The priorities files that rank one agent's work, whether or not they exist yet.

    The agent's own file and, for an agent in a project, the project's file: the
    same two locations ``is_priorities_path`` recognizes. A thread whose scope
    root cannot be resolved, or whose own destination is unsafe, has none there,
    and a file reached through a link is not one of them, wherever the link leads.
    """
    return [path for path, place in _priorities_places(thread_id, workspace=workspace, db=db)
            if _in_place(path, place)]


def priorities_file_exists(path: Path) -> bool:
    """Whether the file is there. One that can't be checked raises; ``is_file`` hides that from Python 3.14."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError as error:
        if error.errno in ABSENT_ERRNOS:
            return False
        raise


def read_priorities_files(thread_id: str, *, workspace: Path, db) -> list[tuple[Path, str]]:
    """Those files that exist, each with its text, read only from its own place.

    A link put there after the check is refused, not followed: that raises ``OSError``, as a file
    that can't be opened does, so no caller takes it for a missing file.
    """
    from tools.filesystem_effects import open_bound_text

    found = []
    for path, place in _priorities_places(thread_id, workspace=workspace, db=db):
        if not _in_place(path, place) or not priorities_file_exists(path):
            continue
        try:
            with open_bound_text(place) as (file, _stat):
                found.append((path, file.read()))
        except FileNotFoundError:
            continue
    return found


def _in_place(path: Path, place: Path) -> bool:
    """Whether nothing on the way to this priorities location is a link leading elsewhere."""
    try:
        return path.resolve(strict=False) == place
    except RuntimeError:  # a link that loops, before Python 3.13
        return False


def _priorities_places(thread_id: str, *, workspace: Path, db) -> list[tuple[Path, Path]]:
    """Each priorities location of an agent, beside the resolved path of a file that is really there."""
    from core.workspace_layout import resolve_project_root, resolve_thread_root, resolve_workspace_root

    row = db.execute("SELECT project_id FROM threads WHERE id=?", (str(thread_id),)).fetchone()
    project_id = row["project_id"] if row is not None else None
    root = (resolve_project_root(workspace, str(project_id), db=db) if project_id
            else resolve_workspace_root(workspace))
    if root is None:
        return []
    file, real = Path("context") / "PRIORITIES.md", root.resolve()
    places = [(root / file, real / file)] if project_id else []
    own = real / ".threads" / str(thread_id)
    try:
        places.append((resolve_thread_root(root, str(thread_id)) / file, own / file))
    except ValueError:
        pass
    except OSError:  # it can't be checked: kept, so a caller's own check of the file says so
        places.append((own / file, own / file))
    return places


def priorities_written_after(thread_id: str, moment: datetime, *, workspace: Path, db) -> list[Path]:
    """The priorities files ranking this agent's work that were written after ``moment``.

    A missing file has not changed. One that can't be read counts as unchanged and is logged:
    each review that asks this also runs weekly, whatever the answer.
    """
    written = []
    for path in agent_priorities_files(thread_id, workspace=workspace, db=db):
        try:
            if path.stat().st_mtime > moment.timestamp():
                written.append(path)
        except OSError as error:
            if error.errno not in ABSENT_ERRNOS:
                logger.warning(
                    "priorities file {} could not be read ({}); counted as unchanged, "
                    "the weekly review stays armed", path, type(error).__name__,
                )
    return written


def register_new_person_owner(identity, existing, metadata, title, description, retention, *, db) -> None:
    """Give a newly registered priorities file its person owner in the registration transaction."""
    if existing is not None or identity.zone != "workspace" or Path(identity.canonical).name != "PRIORITIES.md":
        return
    from infra import config
    from registry import models
    from registry.shared_principals import UI_PRINCIPAL

    if is_priorities_path(Path(identity.canonical), workspace=Path(config.WORKSPACE), db=db):
        models.register_artifact(
            integration="workspace", type=identity.artifact_type, external_id=identity.external_id,
            parent_thread_id=UI_PRINCIPAL, title=title or Path(identity.canonical).name,
            description=description, path=identity.canonical, retention=retention,
            retention_default=identity.ephemeral_default, metadata=metadata, db=db,
        )


def migrate_priorities_ownership(workspace: Path, *, db) -> int:
    """Give unregistered priorities files to the person at every start; hand registered ones over once.

    Registered files are rehomed only on the first run that finds every project's folder, so a file
    the person later gives to an agent stays with that agent.
    """
    from infra.settings import get_setting, set_setting
    from registry import service
    from registry.ownership import rehome_artifact
    from registry.shared_principals import UI_PRINCIPAL, artifact_owner, project_folders

    marker = "priorities_person_ownership_v1"
    projects, unresolved = project_folders(workspace=workspace, db=db)
    if unresolved:
        logger.warning("priorities ownership: projects left out until the next start: {}", unresolved)
    hand_over = not unresolved and not get_setting(marker, db=db)
    roots = [(workspace.resolve(), False), *((root.resolve(), True) for root, _project_id in projects)]
    count = 0
    for root, project in roots:
        paths = list((root / ".threads").glob("*/context/PRIORITIES.md"))
        if project:
            paths.append(root / "context" / "PRIORITIES.md")
        for path in paths:
            if (not path.is_file() or path.is_symlink()
                    or not _at_priorities_location(path, root, project=project)):
                continue
            artifact = service.find_file_identity(str(path), db=db)
            if artifact is None:
                service.register_write_strict(UI_PRINCIPAL, str(path), db=db)
                count += 1
            elif hand_over and artifact_owner(str(artifact["id"]), db=db) != UI_PRINCIPAL:
                rehome_artifact(integration=artifact["integration"], type=artifact["type"],
                                external_id=artifact["external_id"], new_owner_thread_id=UI_PRINCIPAL,
                                actor_thread_id=None, authority="migration", reason="priorities belong to the person",
                                source_path="registry.priorities_ownership", db=db, show_to_new_owner=False)
                count += 1
    if hand_over:
        set_setting(marker, {"done": True}, db=db)
    return count
