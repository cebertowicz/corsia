"""Identify cleanup entries and exclude protected ownership and repositories."""

from __future__ import annotations

from pathlib import Path
import logging
import sqlite3

from core.project_context import project_row_folder
from infra import config
from infra.project_repo_policy import RepoPolicyQueryError, list_registered_repo_policies
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.keep_paths import canonical_path
from registry.shared_principals import UI_PRINCIPAL

log = logging.getLogger(__name__)

PLATFORM_ENTRIES = frozenset({"context", "skills", "working", "uploads", "confined", "measures.yaml", "time-to-agent.md"})


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def entry_ancestors(root: Path, entry: Path) -> frozenset[str]:
    """Paths from an entry through its work-area root, inclusive."""
    paths = set()
    current = entry
    while True:
        paths.add(str(current))
        if current == root:
            return frozenset(paths)
        current = current.parent


def _repo_inventory(db, workspace: Path, policies=None) -> list[Path]:
    """Read every registered repository and all its Git admin-recorded worktrees."""
    protected: list[Path] = []
    # Fail closed on malformed or orphaned registrations in the same inventory read.
    if policies is None:
        policies = list_registered_repo_policies(workspace=workspace, db=db, strict=True)
    for policy in policies:
        repo = policy.path.resolve(strict=False)
        protected.append(repo)
        git = repo / ".git"
        if not git.is_dir():
            raise OSError(f"repository metadata is not a directory: {git}")
        administrative = git / "worktrees"
        try:
            administrative.stat()
        except FileNotFoundError:
            continue
        for directory in administrative.iterdir():
            gitdir = directory / "gitdir"
            if not gitdir.is_file():
                raise OSError(f"worktree registration cannot be read: {gitdir}")
            target = Path(gitdir.read_text(encoding="utf-8").strip())
            if not target.is_absolute() or target.name != ".git":
                raise ValueError(f"invalid worktree registration: {gitdir}")
            protected.append(target.parent.resolve(strict=False))
    return protected


class WorkAreas:
    """A request's snapshot of scope roots and protected repository inventory."""

    def __init__(self, db, *, workspace: Path | None = None, policies=None, policy_invalid=False):
        self.db = db
        self.workspace = (workspace or config.WORKSPACE).resolve(strict=False)
        self.valid = False
        self.scopes: list[Path] = []
        self.repos: list[Path] = []
        try:
            self.scopes = [self.workspace]
            for row in db.execute("SELECT name,path FROM projects"):
                root = project_row_folder(self.workspace, row)
                if root is None:
                    raise ValueError("project root is unavailable")
                self.scopes.append(root.resolve(strict=False))
            if policy_invalid:
                raise RepoPolicyQueryError("repository policy is malformed")
            self.repos = _repo_inventory(db, self.workspace, policies)
        except (OSError, ValueError, UnicodeError, sqlite3.Error, RepoPolicyQueryError) as error:
            # Registry failures cannot be read as an empty inventory.
            self.error = error
            log.warning('WorkAreas inventory failed: %r', error)
            return
        self.valid = True

    def _entry(self, path: Path) -> tuple[Path, Path] | None:
        for scope in sorted(self.scopes, key=lambda p: len(p.parts), reverse=True):
            try:
                parts = path.relative_to(scope).parts
            except ValueError:
                continue
            if len(parts) >= 2 and parts[0] == "working":
                root = scope / "working"
                return root, root / parts[1]
            if len(parts) >= 3 and parts[0] == ".threads":
                thread_root = scope / ".threads" / parts[1]
                if parts[2] == "working":
                    if len(parts) < 4:
                        return None
                    root = thread_root / "working"
                    return root, root / parts[3]
                if parts[2] not in PLATFORM_ENTRIES:
                    return thread_root, thread_root / parts[2]
            return None
        return None

    def entries_for(self, paths: list[str | Path], *, resolved: dict[str, Path] | None = None) -> dict[str, tuple[Path, Path]]:
        """Resolve rows once and check person-owned paths in batches of entries."""
        if not self.valid:
            return {}
        locations = {}
        parents: dict[Path, Path] = {}
        for path in paths:
            candidate = resolved[str(path)] if resolved is not None else canonical_path(path, parents)
            result = self._entry(candidate)
            if result and not any(_overlaps(result[1], repo) for repo in self.repos):
                locations[str(path)] = result
        unique = list(dict.fromkeys(locations.values()))
        excluded: set[Path] = set()
        try:
            if unique:
                states = ','.join('?' for _ in OWNER_REGISTRATION_STATES)
                rows = self.db.execute(
                    f"""SELECT i.path FROM artifact_identities i JOIN artifact_registrations r ON r.artifact_id=i.id
                        WHERE i.state='active' AND r.parent_thread_id=? AND r.retired_at IS NULL
                          AND r.relationship_state IN ({states}) AND i.path IS NOT NULL
                          AND i.path != '' AND instr(i.path, '://')=0""",
                    (UI_PRINCIPAL, *OWNER_REGISTRATION_STATES),
                ).fetchall()
                for row in rows:
                    owned = canonical_path(row[0], parents)
                    for root, entry in unique:
                        if owned == entry or entry in owned.parents or (owned in entry.parents and (owned == root or root in owned.parents)):
                            excluded.add(entry)
        except sqlite3.Error as error:
            self.error = error
            log.warning('WorkAreas ownership lookup failed: %r', error)
            self.valid = False
            return {}
        return {path: location for path, location in locations.items() if location[1] not in excluded}

    def is_working_root(self, root: Path) -> bool:
        """Whether this is a scope or agent's designated working folder."""
        for scope in self.scopes:
            if root == scope / 'working':
                return True
            try:
                parts = root.relative_to(scope).parts
            except ValueError:
                continue
            if len(parts) == 3 and parts[0] == '.threads' and parts[2] == 'working':
                return True
        return False

    def entry_for(self, path: str | Path) -> tuple[Path, Path] | None:
        return self.entries_for([path]).get(str(path))


def is_in_work_area(path: str | Path, db, *, areas: WorkAreas | None = None) -> bool:
    return (areas or WorkAreas(db)).entry_for(path) is not None
