"""Resolve the principals allowed to own and govern shared documents."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Collection, Iterator

from loguru import logger

from core.workspace_layout import resolve_project_root
from infra.conductor import WORKSPACE_SCOPE, get_scope_coordinator
from infra.path_resolve import resolve_with_memo
from infra.queries import thread_available_sql
from registry.identity_bridge import OWNER_REGISTRATION_STATES

UI_PRINCIPAL = "ui"


def acting_owner(
    thread_id: str,
    direct_user: bool,
    *,
    db,
    excluded_thread_ids: Collection[str] = (),
) -> str | None:
    """Return the persistent principal a write acts for, walking parent links."""
    if direct_user:
        return UI_PRINCIPAL
    excluded = set(excluded_thread_ids)
    current: str | None = thread_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        row = db.execute(
            "SELECT spawned_by,agent_enabled FROM threads WHERE id=?",
            (current,),
        ).fetchone()
        if row is None:
            return None
        if current not in excluded and bool(row["agent_enabled"]):
            return current
        current = row["spawned_by"]
    return None


def scope_conductor(project_id: str | None, *, db) -> str | None:
    """Return the designated conductor for one project or workspace scope."""
    return get_scope_coordinator(project_id or WORKSPACE_SCOPE, db=db)


_REPORTS_NOTHING = frozenset({"owner", "owner_subagent", "unowned"})


@dataclass(frozen=True, slots=True)
class WriteAuthority:
    """The one ownership decision for one write to one document (DCOL-FR5.9).

    ``basis`` names why the write is allowed (owner, owner_subagent, conductor,
    conductor_subagent, user, index_entry, unowned) or that it is ``refused``.
    ``actor`` is the principal the write is attributed to and ``path_rel`` the
    document's path relative to its scope root. Every reporter reads this value;
    none decides again.
    """

    basis: str
    owner: str | None
    path_rel: str
    actor: str
    artifact_id: str | None = None

    @property
    def allowed(self) -> bool:
        """Whether the write may land."""
        return self.basis != "refused"

    @property
    def reaches_owner(self) -> bool:
        """Whether a write that lands under this decision is reported to the owner."""
        return self.owner is not None and self.basis not in _REPORTS_NOTHING

    def to_record(self) -> dict:
        """Return the JSON-safe record a durable journal stores."""
        return asdict(self)

    @classmethod
    def from_record(cls, record: dict | None) -> WriteAuthority | None:
        """Restore ``to_record`` output; a record journaled before this field has none."""
        return cls(**record) if record else None


def may_edit_document(
    thread_id: str,
    direct_user: bool,
    *,
    owner: str | None,
    conductor: str | None,
    path_rel: str,
    db,
    artifact_id: str | None = None,
    mechanical_index: bool = False,
) -> WriteAuthority:
    """Decide whether this actor may change a document ``owner`` owns.

    The one decision for every write path. The owner, the owner's temporary
    subagents, and the user may edit. The scope conductor and its temporary
    subagents may edit unless the document is person-owned; other agents suggest.
    One ``acting_owner`` walk serves both subagent exceptions. ``conductor`` is
    the document's scope conductor, never the actor's. A mechanical
    ``INDEX.md`` entry is allowed to anyone, and an unowned document is
    nobody's to refuse.
    """
    def decide(basis: str, actor: str) -> WriteAuthority:
        return WriteAuthority(basis, owner, path_rel, actor, artifact_id)

    if direct_user:
        basis = "unowned" if owner is None else "owner" if owner == UI_PRINCIPAL else "user"
        return decide(basis, UI_PRINCIPAL)
    if owner is None:
        return decide("unowned", thread_id)
    if thread_id == owner:
        return decide("owner", thread_id)
    if thread_id == conductor and owner != UI_PRINCIPAL:
        return decide("conductor", thread_id)
    principal = acting_owner(thread_id, False, db=db)
    if principal is not None and principal == owner:
        return decide("owner_subagent", principal)
    if principal is not None and principal == conductor and owner != UI_PRINCIPAL:
        return decide("conductor_subagent", principal)
    if mechanical_index:
        return decide("index_entry", principal or thread_id)
    if principal is not None and principal == acting_owner(owner, False, db=db):
        # An owner thread that is no longer a persistent agent acts through the agent above it.
        return decide("owner_subagent", principal)
    return decide("refused", principal or thread_id)


def document_project(path: Path | str, *, workspace: Path, db) -> tuple[Path, str | None]:
    """Return the root and project id of the scope that holds ``path`` (``None`` for the workspace).

    The project that holds ``path`` is the one whose root, resolved the way
    every other caller resolves it (``core.project_context``, so a legacy row
    the startup converter keeps resolves too), contains it. Any other
    workspace path, and a project folder no project row resolves to, belongs
    to the workspace scope.
    """
    return project_holding(path, project_roots(workspace=workspace, db=db)) or (
        workspace.expanduser().resolve(strict=False), None,
    )


def project_folders(*, workspace: Path, db) -> tuple[list[tuple[Path, str]], dict[str, str]]:
    """Every project's resolved root and id, and by id why any other folder doesn't resolve, from one read."""
    from core.project_context import resolve_project_row_paths

    root = workspace.expanduser().resolve(strict=False)
    roots: list[tuple[Path, str]] = []
    unresolved: dict[str, str] = {}
    for row in db.execute("SELECT id, name, path FROM projects").fetchall():
        try:
            _name, project_root = resolve_project_row_paths(root, project_name=row["name"], raw_path=row["path"])
        except ValueError as exc:
            unresolved[str(row["id"])] = str(exc)
            continue
        if project_root is not None:
            roots.append((project_root, str(row["id"])))
    return roots, unresolved


def project_roots(*, workspace: Path, db) -> list[tuple[Path, str]]:
    """Every project's resolved root and id, read once for a caller that places many paths."""
    return project_folders(workspace=workspace, db=db)[0]


def unresolved_reason(unresolved: dict[str, str]) -> str:
    """Why a path no project holds may still be a project's, or "" when every folder resolves."""
    if not unresolved:
        return ""
    return "A project's folder can't be resolved, so this may be its file: " + "; ".join(dict.fromkeys(unresolved.values()))


def _project_places(workspace: Path) -> Iterator[Path]:
    """``projects/``, then where each link in it leads: a file there may be a project's.

    The folder is listed only for a caller that ``projects/`` itself didn't answer.
    """
    projects = workspace.expanduser().resolve(strict=False) / "projects"
    yield projects
    yield from (Path(os.path.realpath(entry)) for entry in projects.glob("*") if entry.is_symlink())


def scope_reader(*, workspace: Path, db) -> Callable[[Path | str], str | None]:
    """Read the projects and their folders once, and return what places each recorded path.

    It gives the scope a path is known to be in, or ``None`` when that can't be told.
    ``document_project`` gives the workspace every path no project holds. Here one
    that may be a project's is in no known scope, and neither is a path that now
    resolves to another place than the one recorded.
    """
    root = workspace.expanduser().resolve(strict=False)
    roots, places = project_roots(workspace=workspace, db=db), list(_project_places(workspace))

    def known_scope(path: Path | str) -> str | None:
        resolved = Path(os.path.realpath(path))
        if resolved != Path(path):
            return None
        holding = project_holding(resolved, roots)
        if holding is not None:
            return holding[1]
        may_be_a_projects = any(resolved.is_relative_to(place) for place in places)
        return WORKSPACE_SCOPE if resolved.is_relative_to(root) and not may_be_a_projects else None

    return known_scope


def require_placed(path: Path, *, workspace: Path, db) -> None:
    """Refuse a new record for a file that may be an unresolved project's.

    That is one under ``projects/``, or where a link there leads. Its owner
    depends on its project, and a record made now would keep the wrong owner
    or place after the folder is put right.
    """
    resolved = Path(os.path.realpath(path))
    if not any(resolved.is_relative_to(place) for place in _project_places(workspace)):
        return
    roots, unresolved = project_folders(workspace=workspace, db=db)
    if unresolved and project_holding(resolved, roots) is None:
        raise ValueError(f"{path} can't be registered yet. {unresolved_reason(unresolved)}")


def project_holding(path: Path | str, roots: list[tuple[Path, str]]) -> tuple[Path, str] | None:
    """The innermost of ``project_roots`` that contains ``path``."""
    # Path.resolve raises on a link that loops before Python 3.13; realpath answers the same on every version.
    resolved = Path(os.path.realpath(Path(path).expanduser()))
    holding = [entry for entry in roots if resolved.is_relative_to(entry[0])]
    return max(holding, key=lambda entry: len(entry[0].parts), default=None)


def document_scope(path: Path | str, *, workspace: Path, db) -> tuple[Path, str | None]:
    """Return the root and conductor of the scope that holds ``path``, in one lookup."""
    root, project_id = document_project(path, workspace=workspace, db=db)
    return root, scope_conductor(project_id, db=db)


def scope_relative(path: Path, scope_root: Path) -> str:
    """Return ``path`` relative to its scope root, as events and refusals show it."""
    return path.relative_to(scope_root).as_posix() if path.is_relative_to(scope_root) else str(path)


def pickable_agents(project_id: str | None, user_id: str, *, db, name: str | None = None) -> list:
    """The agents one person may pick as an owner or supervisor in one scope, by title; with ``name``, those whose id or title match.

    The one home of that rule: this person's persistent agents in this scope
    that are still available (not archived by the person, not purged). The scope's
    named lead is one of them whether or not it is also enabled as an agent.
    ``resolve_explicit_owner``, the document picker's choices and the ownership
    PUT all read it, so what is offered, accepted and resolved is one list.
    """
    scope_sql = "project_id IS NULL" if project_id is None else "project_id=?"
    params: list[object] = [user_id]
    if project_id is not None:
        params.append(project_id)
    params.append(scope_conductor(project_id, db=db))
    match_sql = ""
    if name is not None:
        match_sql = "AND (id=? OR title=?)"
        params.extend((name, name))
    return db.execute(
        f"""SELECT id,title,project_id,user_id,agent_enabled,lifecycle_state,archived_reason,agent_responsibility FROM threads
            WHERE user_id=? AND {scope_sql} AND (COALESCE(agent_enabled,0)=1 OR id=?) AND {thread_available_sql()} {match_sql}
            ORDER BY title COLLATE NOCASE, id""",
        params,
    ).fetchall()


def resolve_explicit_owner(
    value: str,
    *,
    project_id: str | None,
    user_id: str,
    db,
) -> str:
    """Resolve an explicit owner name, id, or reserved principal in one scope."""
    requested = value.strip()
    lowered = requested.casefold()
    if lowered == "user":
        return UI_PRINCIPAL
    if lowered == "conductor":
        conductor = scope_conductor(project_id, db=db)
        if conductor:
            return conductor
        raise ValueError("This scope has no designated conductor.")

    rows = pickable_agents(project_id, user_id, db=db, name=requested)
    if len(rows) != 1:
        raise ValueError(
            "owner must resolve to one persistent agent name or ID, "
            "`conductor`, or `user`."
        )
    return str(rows[0]["id"])


def artifact_owner(artifact_id: str, *, db) -> str | None:
    """Return the active owner principal for one artifact identity."""
    marks = ",".join("?" for _ in OWNER_REGISTRATION_STATES)
    row = db.execute(
        f"""SELECT parent_thread_id FROM artifact_registrations
            WHERE artifact_id=? AND relationship_state IN ({marks})
            ORDER BY CASE relationship_state WHEN 'owner-pinned' THEN 0 ELSE 1 END,
                     updated_at DESC LIMIT 1""",
        (artifact_id, *OWNER_REGISTRATION_STATES),
    ).fetchone()
    return str(row["parent_thread_id"]) if row else None


def owner_label(owner_thread_id: str, *, db) -> str:
    """Return a product-facing label for an owner principal."""
    if owner_thread_id == UI_PRINCIPAL:
        return "the user"
    if owner_thread_id.startswith("project:"):
        conductor = scope_conductor(owner_thread_id.removeprefix("project:"), db=db)
        return owner_label(conductor, db=db) if conductor else "None"
    row = db.execute(
        "SELECT title FROM threads WHERE id=?",
        (owner_thread_id,),
    ).fetchone()
    title = str(row["title"] or "").strip() if row else ""
    return title or owner_thread_id


def person_owner_label(owner: str | None, *, db, user_id: str | None = None, owner_user_id: str | None = None) -> str:
    """Show the recorded person's account name to other people, or You to the owner."""
    if owner is None:
        return "None"
    if owner == UI_PRINCIPAL:
        return str(owner_user_id) if owner_user_id and user_id and owner_user_id != user_id else "You"
    return owner_label(owner, db=db)


def shared_roots(*, workspace: Path, db) -> list[Path]:
    """Return every workspace and project ``shared/`` root, resolved once, from one read of the projects."""
    projects, unresolved = project_folders(workspace=workspace, db=db)
    for project_id, reason in unresolved.items():
        logger.warning("shared documents leave out project_id={}: {}", project_id, reason)
    return [root / "shared" for root in (workspace.resolve(strict=False), *(root for root, _id in projects))]


def is_under_shared_roots(
    path: str | Path, roots: list[Path], *, memo: dict[Path, Path] | None = None,
) -> bool:
    """Return whether ``path`` is below one of the precomputed ``roots``.

    A caller checking many paths passes one ``memo`` dict for the batch (see
    ``resolve_with_memo``), so sibling files share their directories' resolves
    instead of each re-walking every directory above it.
    """
    candidate = resolve_with_memo(path, memo)
    return any(
        candidate != root and candidate.is_relative_to(root) for root in roots
    )


def is_shared_document_path(path: str | Path, *, workspace: Path, db) -> bool:
    """Return whether ``path`` is below any workspace or project shared root."""
    return is_under_shared_roots(path, shared_roots(workspace=workspace, db=db))


def is_scope_conductor_for_shared_path(
    actor_thread_id: str,
    path: str | Path,
    *,
    workspace: Path,
    db,
) -> bool:
    """Return whether actor conducts the scope and ``path`` is a shared document."""
    actor = db.execute(
        "SELECT project_id FROM threads WHERE id=?",
        (actor_thread_id,),
    ).fetchone()
    if actor is None:
        return False
    project_id = actor["project_id"]
    if scope_conductor(project_id, db=db) != actor_thread_id:
        return False
    if project_id is None:
        root = workspace.resolve(strict=False)
    else:
        root = resolve_project_root(workspace, project_id, db=db)
        if root is None:
            return False
        root = root.resolve(strict=False)
    candidate = Path(path).expanduser().resolve(strict=False)
    shared_root = root / "shared"
    return candidate != shared_root and candidate.is_relative_to(shared_root)
