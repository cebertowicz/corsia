"""Identify cleanup entries and exclude protected ownership and repositories."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import logging
import os
import sqlite3

from core.project_context import project_row_folder
from core.workspace_layout import uploads_root_for_path
from infra import config
from infra.path_resolve import resolve_with_memo
from infra.project_repo_policy import RepoPolicyQueryError, list_registered_repo_policies
from registry.holding import has_holding_prefix
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.shared_principals import UI_PRINCIPAL

log = logging.getLogger(__name__)

PLATFORM_ENTRIES = frozenset({"context", "skills", "working", "uploads", "confined", "measures.yaml", "time-to-agent.md"})


def _raise(error: OSError) -> None:
    raise error


def _holds_attached_file(path: Path) -> bool:
    """Whether ``path`` is at or under a thread's uploads folder that holds a file.

    The files a person attaches live there. A folder holding only empty folders
    holds none. No link is followed: a link to a file counts as a file, and a link
    to a folder counts as an empty folder. A folder that cannot be listed is taken
    to hold a file.
    """
    root = uploads_root_for_path(path)
    if root is None:
        return False
    try:
        return any(files for _folder, _folders, files in os.walk(root, onerror=_raise))
    except FileNotFoundError:
        return False
    except OSError:
        return True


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
        self._repos: frozenset[Path] = frozenset()
        self._above_repos: frozenset[Path] = frozenset()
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
            # Two lookups per entry in place of a test against every repository:
            # that test took 17 microseconds a pair, 11 s for 2,000 entries against
            # 300 working copies (measured for cebertowicz/corsia#4264).
            self._repos = frozenset(self.repos)
            self._above_repos = frozenset(parent for repo in self._repos for parent in repo.parents)
        except (OSError, ValueError, UnicodeError, sqlite3.Error, RepoPolicyQueryError) as error:
            # Registry failures cannot be read as an empty inventory.
            self.error = error
            log.warning('WorkAreas inventory failed: %r', error)
            return
        self.valid = True

    def _meets_repository(self, entry: Path) -> bool:
        """Whether a registered repository or working copy is this entry, holds it or is inside it."""
        return (entry in self._repos or entry in self._above_repos
                or any(parent in self._repos for parent in entry.parents))

    def _entry(self, path: Path, *, platform: bool = False) -> tuple[Path, Path] | None:
        """The work-area root and entry holding ``path``; None when cleanup cannot reach it.

        ``platform`` also answers for the platform's own entry in a thread folder,
        which is no cleanup entry, so that what the person owns there can be found.
        """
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
                if platform or parts[2] not in PLATFORM_ENTRIES:
                    return thread_root, thread_root / parts[2]
            return None
        return None

    def entries_for(self, paths: list[str | Path], *, resolved: dict[str, Path] | None = None,
                    protected: set[str] | None = None,
                    respell: Callable[[Path], Path] | None = None) -> dict[str, tuple[Path, Path]]:
        """Resolve rows once and check person-owned paths in batches of entries.

        A path left out of the answer is one cleanup cannot reach, which is not the
        same as one nothing holds. ``protected``, when given, receives ``str(path)``,
        the key the answer itself uses, for each path left out because cleanup must
        never remove it: a registered repository overlaps it or its entry, the person owns
        something at or under it, it is an uploads folder holding a file, or it is or is
        in a holding folder, which only the removal that made it may touch.

        ``respell`` rewrites an owned path in an entry's own spelling
        (``registry.path_spelling``); without it, paths are compared as written.
        """
        if not self.valid:
            return {}
        locations = {}
        unreached: dict[str, tuple[Path, Path]] = {}
        never: set[str] = set()
        memo: dict[Path, Path] = {}
        for path in paths:
            candidate = resolved[str(path)] if resolved is not None else resolve_with_memo(path, memo)
            result = self._entry(candidate)
            if result is None:
                if protected is not None:
                    self._no_entry(str(path), candidate, never, unreached)
            elif has_holding_prefix(result[1].name) or self._meets_repository(result[1]):
                never.add(str(path))
            else:
                locations[str(path)] = result
        asked = {**locations, **unreached}
        owned = self._person_owned(list(dict.fromkeys(asked.values())), memo, respell)
        if owned is None:
            return {}
        never.update(path for path, location in asked.items() if location[1] in owned)
        if protected is not None:
            protected.update(never)
        return {path: location for path, location in locations.items() if location[1] not in owned}

    def _no_entry(self, key: str, candidate: Path, never: set[str],
                  unreached: dict[str, tuple[Path, Path]]) -> None:
        """Sort a path with no entry: the platform's own folder in a thread folder, or
        a path outside every scope.

        A repository there is still a repository and an attached file still attached,
        so the path goes in ``never``. Otherwise the platform's own folder goes in
        ``unreached``, to be asked about what the person owns with the entries. Only
        a caller that asks for ``protected`` pays for the listing of an uploads folder.
        """
        if self._meets_repository(candidate) or _holds_attached_file(candidate):
            never.add(key)
            return
        location = self._entry(candidate, platform=True)
        if location is not None:
            unreached[key] = location

    def _person_owned(self, unique: list[tuple[Path, Path]], memo: dict[Path, Path],
                      respell: Callable[[Path], Path] | None = None) -> set[Path] | None:
        """The entries holding something the person owns; None when that cannot be read."""
        owned_entries: set[Path] = set()
        if not unique:
            return owned_entries
        try:
            states = ','.join('?' for _ in OWNER_REGISTRATION_STATES)
            rows = self.db.execute(
                f"""SELECT i.path FROM artifact_identities i JOIN artifact_registrations r ON r.artifact_id=i.id
                    WHERE i.state='active' AND r.parent_thread_id=? AND r.retired_at IS NULL
                      AND r.relationship_state IN ({states}) AND i.path IS NOT NULL
                      AND i.path != '' AND instr(i.path, '://')=0""",
                (UI_PRINCIPAL, *OWNER_REGISTRATION_STATES),
            ).fetchall()
        except sqlite3.Error as error:
            self.error = error
            log.warning('WorkAreas ownership lookup failed: %r', error)
            self.valid = False
            return None
        # Set lookups in place of a test of every owned path against every entry:
        # that test took 20.8 s for 600 entries against 2,000 owned paths, where the
        # whole ask now takes 0.4 s (measured for cebertowicz/corsia#4264).
        owned_paths = _spelled_paths([row[0] for row in rows], memo, respell)
        entries = {entry for _root, entry in unique}
        for owned in owned_paths:  # The entry is what is owned, or holds it.
            owned_entries.update(path for path in (owned, *owned.parents) if path in entries)
        for root, entry in unique:  # Something owned holds the entry, inside its root.
            above = entry
            while above != root and above != above.parent:
                above = above.parent
                if above in owned_paths:
                    owned_entries.add(entry)
                    break
        return owned_entries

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


def _spelled_paths(paths: list[str], memo: dict[Path, Path],
                   respell: Callable[[Path], Path] | None) -> set[Path]:
    """Where registered paths lead, in an entry's own spelling when ``respell`` is given."""
    resolved = {resolve_with_memo(path, memo) for path in paths}
    if respell is None:
        return resolved
    # As registered too: a link that is itself the entry resolves away.
    return {respell(path) for path in (*resolved, *map(Path, paths))}


def is_in_work_area(path: str | Path, db, *, areas: WorkAreas | None = None) -> bool:
    return (areas or WorkAreas(db)).entry_for(path) is not None
