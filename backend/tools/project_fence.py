"""The project roots one agent is fenced from, their Safehouse deny rules and refusal copy.

An agent's set is computed on every call and never cached, so a change to a
project's Local only switch or an agent's scope takes effect on its next tool call.
A local app's set is rendered at launch, so local apps relaunch when a project's
Local only switch changes; a repo registered later joins a running app's set at its
next launch, as that app could read the path before. The person's own app session is never fenced: only agent
identities reach this module. A project row, repo row or caller that can't be read
fences more, never less, and says so in a ``project_fence`` product event.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from infra.project_fence import refusal_copy
from tools.host_path_resolution import canonical, containment_key, key_contains

log = logging.getLogger(__name__)


def _event(action: str, thread_id: str | None = None, **properties) -> None:
    from infra.product_events import emit_product_event

    emit_product_event("project_fence", action, thread_id=thread_id, properties=properties)


def _failed_closed(reason: str, subject: object) -> None:
    log.warning("Project fence failed closed (%s): %s", reason, subject)
    _event("failed_closed", reason=reason)

@dataclass(frozen=True, slots=True)
class FencedRoot:
    """One fenced folder as written, with what the refusal copy needs to name it."""

    path: Path
    project: str | None = None
    local_only: bool = False
    conductor: str | None = None

    @property
    def forms(self) -> tuple[Path, ...]:
        """The path as written and, only when it differs, resolved."""
        return tuple(dict.fromkeys((self.path, canonical(self.path))))


@dataclass(frozen=True, slots=True)
class Fence:
    """The fenced roots of one caller."""

    roots: tuple[FencedRoot, ...] = ()
    caller: str | None = None
    _root_keys: tuple[tuple[FencedRoot, tuple[str, ...]], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_root_keys", tuple(
            (root, tuple(containment_key(form) for form in root.forms)) for root in self.roots
        ))

    def _rules(self, local_only: bool, quote: Callable[[Path], str]) -> list[str]:
        return [
            f'(deny file-read* file-write* (subpath "{quote(form)}"))'
            for root in self.roots if root.local_only == local_only
            for form in root.forms
        ]

    def local_only_rules(self, quote: Callable[[Path], str]) -> list[str]:
        """Deny rules for Local only projects, the only roots a lease cannot open."""
        return self._rules(True, quote)

    def ordinary_rules(self, quote: Callable[[Path], str]) -> list[str]:
        """Deny rules for every other fenced root."""
        return self._rules(False, quote)

    def matching_root(self, path: Path) -> FencedRoot | None:
        """Return the strongest fenced root containing either form of a path."""
        if not self.roots:
            return None
        candidates = (Path(os.path.abspath(path.expanduser())), canonical(path))
        keys = tuple(containment_key(candidate) for candidate in candidates)
        matches = [
            root for root, forms in self._root_keys
            if any(key_contains(form, key) for form in forms for key in keys)
        ]
        return next((root for root in matches if root.local_only), matches[0] if matches else None)

    def root_inside(self, folder: Path) -> FencedRoot | None:
        """The strongest fenced root below a folder, by either form of its path."""
        keys = {containment_key(Path(os.path.abspath(folder.expanduser()))), containment_key(canonical(folder))}
        matches = [root for root, forms in self._root_keys if any(key_contains(key, form) for key in keys for form in forms)]
        return next((root for root in matches if root.local_only), matches[0] if matches else None)

    def refusal(self, path: Path, *, leasable: bool = True, named: str | None = None) -> str | None:
        """The approved refusal naming a fenced project path, or None.

        ``leasable=False`` is for a tool no host-access lease covers: the wording then says so
        instead of offering a lease that would leave the call refused. ``named`` is what the caller
        gave when it wasn't the path: a file's name often says what is in it.
        """
        root = self.matching_root(path)
        if root is None:
            return None
        _event("refused", self.caller, local_only=root.local_only)
        return refusal_copy(named or str(path), root.project, root.local_only, root.conductor, leasable=leasable)


def _drop_nested(roots: list[FencedRoot]) -> tuple[FencedRoot, ...]:
    """Drop a root that sits inside another fenced root at least as strong.

    A root is dropped only when every form of it, written and resolved, is covered, because
    Seatbelt checks the resolved path. Only a Local only root covers a Local only one: a lease
    renders only those, so an ordinary root covering it would leave it open under the lease.
    """
    forms = [[str(form).casefold() for form in root.forms] for root in roots]

    def covered(index: int, root: FencedRoot, path: str) -> bool:
        return any(
            (path == form or path.startswith(form.rstrip("/") + "/"))
            and (candidate.local_only or not root.local_only)
            and (form != path or other < index or candidate.local_only != root.local_only)
            for other, candidate in enumerate(roots) if other != index
            for form in forms[other]
        )

    return tuple(
        root for index, root in enumerate(roots)
        if not all(covered(index, root, path) for path in forms[index])
    )


# A project is fenced from the caller when this says so: ``(project id, Local only)``.
_Fences = Callable[[str | None, bool], bool]


def _folder_roots(workspace: Path, db, fences: _Fences, rows, cloud_off) -> list[FencedRoot]:
    """Every folder on disk under ``projects/``, listed rather than registered, that the caller is fenced from.

    Fails closed: while a Local only project's folder does not resolve, any folder no
    project claims may be it, so each is fenced as Local only.
    """
    from core.project_context import project_row_folder

    by_root = {}
    lost_local_only = False
    for row in rows:
        root = project_row_folder(workspace, row)
        if root is not None:
            by_root[canonical(root)] = row
        elif row["id"] in cloud_off:
            _failed_closed("local_only_folder_unresolved", row["id"])
            lost_local_only = True
    projects_root = workspace / "projects"
    roots = []
    for child in sorted(projects_root.iterdir()) if projects_root.is_dir() else ():
        if not child.is_dir():  # first, because a link with no end has no name to look up
            continue
        row = by_root.get(canonical(child))
        local_only = row["id"] in cloud_off if row is not None else lost_local_only
        if fences(row["id"] if row else None, local_only):
            roots.append(FencedRoot(
                child, row["name"] if row else child.name, local_only,
                row["conductor_thread_id"] if row else None,
            ))
    return roots


def _registered_paths(db) -> dict[str, list[Path]]:
    """Every registered repo folder by project, valid binding or not, so a bad row still fences."""
    by_project: dict[str, list[Path]] = {}
    for row in db.execute("SELECT project_id, repo_path FROM project_repo_policies"):
        if isinstance(path := row["repo_path"], str) and Path(path).is_absolute():
            by_project.setdefault(row["project_id"], []).append(Path(os.path.normpath(path)))
        else:
            _failed_closed("repo_path_unreadable", row["project_id"])
    return by_project


def _repo_roots(workspace: Path, db, rows, fences: _Fences, cloud_off) -> list[FencedRoot]:
    """Fenced projects' registered repos, each as one whole root.

    A repo registered in two projects belongs to both: its worktrees' ``.git`` files
    point into one history, so folders can't split it. A root that a project the caller
    reaches holds a valid binding to stays open, unless a fenced Local only project also
    registers it and the caller reaches it only through projects that aren't: Local only
    content never reaches such a caller, so the whole repo is fenced, history included.
    Only a valid binding opens a root (a row whose ``source/`` link is gone opens
    nothing); any registered path fences one.
    """
    from infra.project_repo_binding import source_bound_paths

    registered = _registered_paths(db)
    fenced = [row for row in rows if fences(row["id"], row["id"] in cloud_off)]
    fenced_ids = {row["id"] for row in fenced}
    reaching = [row for row in rows if row["id"] not in fenced_ids and row["id"] in registered]
    # Each root the caller reaches, and whether a Local only project it reaches holds it.
    reached: dict[Path, bool] = {}
    for project_id, paths in source_bound_paths(workspace, db, reaching).items():
        for path in paths:
            key = canonical(path)
            reached[key] = reached.get(key, False) or project_id in cloud_off
    roots = []
    for row in fenced:
        local_only = row["id"] in cloud_off
        for path in registered.get(row["id"], []):
            key = canonical(path)
            if key not in reached or (local_only and not reached[key]):
                roots.append(FencedRoot(path, row["name"], local_only, row["conductor_thread_id"]))
    return roots


def _project_roots(workspace: Path, db, fences: _Fences) -> list[FencedRoot]:
    """The folders and the registered repos of every project the caller is fenced from."""
    from llm.locality import cloud_off_project_ids

    rows = db.execute("SELECT id, name, path, conductor_thread_id FROM projects").fetchall()
    cloud_off = cloud_off_project_ids(db=db)
    return _folder_roots(workspace, db, fences, rows, cloud_off) + _repo_roots(workspace, db, rows, fences, cloud_off)


def fence_for_thread(thread_id: str | None, *, db=None) -> Fence:
    """Compute the caller's fenced roots from the live workspace and database.

    Which projects the caller is fenced from is the one rule in
    ``infra.project_fence.fenced_project_ids``, which the history readers apply to
    the same set; this only turns those projects into paths. The caller's facts are
    read once with ``read_caller`` and every decision here comes from that value. No
    thread is the person's own session, so nothing is fenced from it. A thread id with
    no row is fenced from every project, as a workspace agent is.
    """
    if not thread_id:
        return Fence()
    from infra.config import WORKSPACE
    from infra.database import get_db
    from infra.project_fence import ALL, fenced_project_ids, read_caller

    db = db or get_db()
    workspace = Path(WORKSPACE)
    # One read of the caller's facts, so the project set and the inside-every-project
    # rule below can never be computed from two different answers.
    caller = read_caller(thread_id, db=db)
    fenced = fenced_project_ids(caller, db=db)
    corsia_agent = caller.is_corsia_agent
    inside_all = caller.inside_every_project

    def fences(project_id: str | None, local_only: bool) -> bool:
        """Whether one project row, or a folder claiming none, is fenced from this caller."""
        if fenced is ALL:
            return True
        if inside_all:
            # Inside every project by rule — the CORSIA agent on its own Local only
            # lock — so nothing is walled from it, not even a folder no project
            # claims. Fencing those would refuse it the work it is locked to do.
            return False
        if project_id is None:
            # A folder under ``projects/`` that claims no project row may still be a
            # project's folder, so every agent but one inside all of them fences it;
            # a Local only leak fences it for the CORSIA agent too.
            return local_only if corsia_agent else True
        return project_id in fenced

    if fenced is ALL:
        _failed_closed("caller_unknown", thread_id)
    roots = _project_roots(workspace, db, fences)
    if corsia_agent:
        return Fence(_drop_nested(roots), thread_id)
    if caller.project_id:
        agents = db.execute(
            "SELECT id FROM threads WHERE project_id IS NULL AND (agent_enabled = 1 OR id = ?) AND id != ?",
            (caller.designated_agent, thread_id),
        )
        roots.extend(FencedRoot(workspace / ".threads" / row["id"]) for row in agents)
    return Fence(_drop_nested(roots), thread_id)


def setup_refusal(thread_id: str | None, *folders: str | Path, project_name: str | None = None, db=None) -> str | None:
    """Why this agent may not set a project up with one of these folders, or None.

    A project's agents reach every folder registered to it and other projects' agents don't, so
    giving a project a folder that is, or holds, another project's would take it from that project.
    A folder no agent may write in, such as the home folder, can't be a project's either.
    ``project_name`` is a new project's name, which picks its folder under ``projects/``.
    """
    from infra.project_folder import project_folder

    paths = [Path(folder) for folder in folders]
    if project_name is not None:
        try:
            paths.append(project_folder(project_name))
        except ValueError:
            pass  # no such folder: creating the project refuses the name
    if not thread_id or not paths:
        return None
    from tools.host_path_policy import current_protected_host_path_policy  # it imports this module

    fence = fence_for_thread(thread_id, db=db)
    policy = current_protected_host_path_policy(fence=fence)
    for path in paths:
        if refusal := fence.refusal(path, leasable=False):
            return refusal
        if (root := fence.root_inside(path)) is not None:
            return f"`{path}` contains a folder outside your scope. {fence.refusal(root.path, leasable=False)}"
        if denial := policy.ordinary_denial(path, for_write=True):
            inside = " Choose a folder inside it." if canonical(path) in {Path("/"), canonical(Path.home())} else ""
            return f"`{path}` can't be a project's folder. {denial}{inside}"
    return None


def folders_for_setup(fence: Fence, folders: list[str]) -> set[str]:
    """The folders ``setup_refusal`` would let this fence's agent set a project up with.

    It resolves every folder on disk, so it belongs off the DB pool. The agent asked for none of
    these folders by name, so one left out isn't recorded as a refusal.
    """
    from tools.host_path_policy import current_protected_host_path_policy  # it imports this module

    policy = current_protected_host_path_policy(fence=fence)
    return {
        folder for folder in folders
        if fence.matching_root(path := Path(folder)) is None and fence.root_inside(path) is None
        and policy.ordinary_denial(path, for_write=True) is None
    }


def fence_for_project(workspace: Path, db, project_id: str | None) -> Fence:
    """Every Local only project but ``project_id``, for what is written to one project's readers, or to none's.

    A folder no project claims has no id. It counts as Local only while such a project's folder is lost.
    """
    return Fence(tuple(_project_roots(
        workspace, db, lambda project, local_only: local_only and (project is None or project != project_id))))


def fence_for_local_mcp(*, db=None) -> Fence:
    """Every Local only project: a local MCP server has no caller, so no ordinary project is fenced."""
    from infra.config import WORKSPACE
    from infra.database import get_db

    roots = _project_roots(Path(WORKSPACE), db or get_db(), lambda _id, local_only: local_only)
    return Fence(_drop_nested(roots))
