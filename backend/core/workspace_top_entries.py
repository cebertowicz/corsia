"""Read the workspace entries reported under FK8. This check never removes anything."""

from pathlib import Path

from core.scaffold_layouts import _workspace_layout
from core.file_cleanup_state import INVENTORY
from registry.keep_areas import WorkAreas, person_owned_paths

# The workspace scaffold plus System projections, knowledge, shared work and history.
_PLATFORM_ENTRIES = frozenset({".corsia", "memory", "working", ".git"})


def undeclared_top_entries(db) -> set[str]:
    areas = WorkAreas(db)
    if not areas.valid:
        raise OSError(INVENTORY) from areas.error
    workspace = areas.workspace
    layout = _workspace_layout()
    declared = set(_PLATFORM_ENTRIES) | {Path(path).parts[0] for path in layout.directories}
    declared |= {Path(path).parts[0] for path, _content in layout.files}
    for raw in person_owned_paths(db):
        path = Path(raw).resolve(strict=False)
        if workspace in path.parents:
            declared.add(path.relative_to(workspace).parts[0])
    return {
        item.name for item in workspace.iterdir()
        if item.name not in declared and not _names_repository(item, areas)
    }


def _names_repository(item: Path, areas: WorkAreas) -> bool:
    for path in {item, item.resolve(strict=False)}:
        if any(path == repo or path in repo.parents or repo in path.parents for repo in areas.repos):
            return True
    try:
        return areas.may_be_unlisted_copy(item)
    except OSError:  # One entry that can't be read is still undeclared, and must not end the check of the others.
        return False
