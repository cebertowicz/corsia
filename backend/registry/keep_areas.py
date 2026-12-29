"""Identify cleanup entries and exclude protected ownership and repositories."""

from __future__ import annotations

from pathlib import Path
import logging
import os
import sqlite3

from core.project_context import project_row_folder, project_slug
from core.workspace_layout import uploads_root_for_path
from infra import config
from infra.path_resolve import resolve_with_memo
from infra.project_repo_policy import RepoPolicyQueryError, list_registered_repo_policies
from registry.entry_index import EntryIndex, Location
from registry.holding import has_holding_prefix
from registry.identity_bridge import OWNER_REGISTRATION_STATES
from registry.keep_walk import EntryFacts, entry_facts, in_linked_copy
from registry.nearby_registrations import EVERY_REGISTRATION, NearbyRegistrations
from registry.shared_principals import UI_PRINCIPAL

log = logging.getLogger(__name__)

#: The folders of an agent whose direct contents are each an entry of their own; the folders themselves are none.
AGENT_WORK_FOLDERS = ("working", "scratch")
PLATFORM_ENTRIES = frozenset({
    "context", "skills", "uploads", "confined", "measures.yaml", "time-to-agent.md", *AGENT_WORK_FOLDERS,
})
#: Also the platform's, so the nightly cleanup never removes them and the Files list gives them no date. They
#: stay entries, because the cleanup of an already purged agent's folder removes them and must honor a Keep in them.
PURGE_ONLY_ENTRIES = frozenset({"shared", "workers"})


def is_purge_only(entry: Path) -> bool:
    """Whether this cleanup entry is one of an agent's own folder that goes only once the agent is purged."""
    return entry.name in PURGE_ONLY_ENTRIES and entry.parent.parent.name == ".threads"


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


def _repo_inventory(db, workspace: Path, policies=None) -> tuple[list[Path], dict[Path, Exception]]:
    """Every registered repository with the working copies it lists, and why any couldn't list them all.

    A registration outlives its folder: a checkout can be deleted, or be on a disk that isn't
    connected. Such a repository says nothing about any other, so it never fails the inventory.
    Its own path is protected all the same. Its copies are told by their own files instead
    (``WorkAreas.may_be_unlisted_copy``).
    """
    protected: list[Path] = []
    unlisted: dict[Path, Exception] = {}
    # Fail closed on malformed or orphaned registrations in the same inventory read.
    if policies is None:
        policies = list_registered_repo_policies(workspace=workspace, db=db, strict=True)
    for policy in policies:
        repo = policy.path.resolve(strict=False)
        protected.append(repo)
        try:
            for record in _copy_records(repo / ".git"):
                try:
                    protected.append(_recorded_copy(record / "gitdir"))
                except (OSError, ValueError) as error:  # The records beside it still count.
                    unlisted[repo] = error
        except OSError as error:
            unlisted[repo] = error
    return protected, unlisted


def _copy_records(git: Path) -> list[Path]:
    """The folders in which a repository's Git folder records its linked working copies."""
    if not git.is_dir():
        raise OSError(f"repository metadata is not a directory: {git}")
    try:
        return list((git / "worktrees").iterdir())
    except FileNotFoundError:
        return []


def _recorded_copy(gitdir: Path) -> Path:
    """The working copy one record names."""
    if not gitdir.is_file():
        raise OSError(f"worktree registration cannot be read: {gitdir}")
    target = Path(gitdir.read_text(encoding="utf-8").strip())
    if not target.is_absolute() or target.name != ".git":
        raise ValueError(f"invalid worktree registration: {gitdir}")
    return target.parent.resolve(strict=False)


def project_scope_rows(db) -> list:
    """Inputs to the work-area project fence, without consulting the filesystem."""
    return db.execute("SELECT id,name,path FROM projects ORDER BY rowid").fetchall()


def _has_no_folder(workspace: Path, row) -> bool:
    """Whether a project row names no folder and nothing stands where its folder would be.

    True also when the name gives no usable folder name, or the folder has another name.
    The cleanups find folders through the same resolver, so they don't reach such a
    project. One renamed since they listed its folder is answered by ``covers_place``:
    the listed paths are in no scope, so nothing there may be removed.

    A stored path that does not resolve, or a link or file in the folder's place, is not
    that: files may be there that cannot be placed. A place that cannot be read raises.
    """
    if row["path"]:
        return False
    slug = project_slug(row["name"])
    if slug is None:
        return True
    try:
        (workspace / "projects" / slug).lstat()
    except FileNotFoundError:
        return True
    return False


def person_owned_paths(db, near: NearbyRegistrations | None = None, locations: list[Location] | None = None,
                       ) -> list[str]:
    """Every path the person owns; with ``near``, those that can hold one of ``locations``."""
    source, asked = near.source(locations or []) if near else (EVERY_REGISTRATION, ())
    states = ','.join('?' for _ in OWNER_REGISTRATION_STATES)
    return [row[0] for row in db.execute(
        f"""SELECT i.path FROM {source}
            WHERE i.state='active' AND r.parent_thread_id=? AND r.retired_at IS NULL
              AND r.relationship_state IN ({states}) AND i.path IS NOT NULL
              AND i.path != '' AND instr(i.path, '://')=0""",
        (*asked, UI_PRINCIPAL, *OWNER_REGISTRATION_STATES),
    )]


class WorkAreas:
    """A request's snapshot of scope roots and protected repository inventory."""

    def __init__(self, db, *, workspace: Path | None = None, policies=None, policy_invalid=False):
        self.db = db
        self.workspace = (workspace or config.WORKSPACE).resolve(strict=False)
        self.valid = False
        self.scopes: list[Path] = [self.workspace]
        self.project_rows: list = []
        self.repos: list[Path] = []
        #: Registered repositories whose working copies couldn't all be listed, and why. While there
        #: is one, ``repos`` isn't complete: ask ``may_be_unlisted_copy`` before taking a path not in
        #: it for no repository's.
        self.unlisted: dict[Path, Exception] = {}
        self._told_unlisted = False
        self._copy_tops: dict[Path, bool] = {}
        self._repos: frozenset[Path] = frozenset()
        self._above_repos: frozenset[Path] = frozenset()
        try:
            self.project_rows = project_scope_rows(db)
            for row in self.project_rows:  # Keep the roots that resolved before a failure.
                scope = project_row_folder(self.workspace, row)
                if scope is None:
                    if _has_no_folder(self.workspace, row):
                        continue
                    raise ValueError("project root is unavailable")
                self.scopes.append(scope.resolve(strict=False))
            if policy_invalid:
                raise RepoPolicyQueryError("repository policy is malformed")
            self.repos, self.unlisted = _repo_inventory(db, self.workspace, policies)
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

    def may_be_unlisted_copy(self, path: Path, facts: EntryFacts | None = None) -> bool:
        """Whether ``path`` is, holds or sits inside what may be a working copy of a repository in ``unlisted``.

        False, with nothing read, while every repository listed its copies. A link may lead to one,
        and is never followed to find out. ``facts`` is what the caller walked; without it ``path``
        is walked here. An I/O error propagates: the question stays open.

        The first ask logs which repositories, and why, so no reader holds an entry without a trace.
        """
        if not self.unlisted:
            return False
        if not self._told_unlisted:
            self._told_unlisted = True
            log.warning(
                'cleanup leaves every linked working copy: %d registered repositories could not list theirs: %s',
                len(self.unlisted), '; '.join(f'{repo} ({error!r})' for repo, error in self.unlisted.items()),
            )
        if path.is_symlink() or in_linked_copy(path.parent.resolve(strict=False) / path.name, self._copy_tops):
            return True
        return (facts or entry_facts(path)).linked_copy is not False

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
                if parts[2] in AGENT_WORK_FOLDERS and len(parts) >= 4:
                    root = thread_root / parts[2]
                    return root, root / parts[3]
                if platform or parts[2] not in PLATFORM_ENTRIES:
                    return thread_root, thread_root / parts[2]
            return None
        return None

    def entries_for(self, paths: list[str | Path], *, resolved: dict[str, Path] | None = None,
                    protected: set[str] | None = None, index: EntryIndex | None = None,
                    near: NearbyRegistrations | None = None) -> dict[str, tuple[Path, Path]]:
        """Resolve rows once and check person-owned paths in batches of entries.

        A path left out of the answer is one cleanup cannot reach, which is not the
        same as one nothing holds. ``protected``, when given, receives ``str(path)``,
        the key the answer itself uses, for each path left out because cleanup must
        never remove it: a registered repository overlaps it or its entry, the person owns
        something at or under it, it is an uploads folder holding a file, or it is or is
        in a holding folder, which only the removal that made it may touch.

        A caller that compares other spellings, or reads again for the same entries,
        passes its ``index``. Only a list passes ``near``, which can miss what the
        person owns behind a link.
        """
        if not self.valid:
            return {}
        index = index or EntryIndex()
        if resolved is None:
            resolved = {str(path): resolve_with_memo(path, index.memo) for path in paths}
        locations, unreached, never = self._sorted_out(paths, resolved, platform=protected is not None)
        asked = {**locations, **unreached}
        owned = self._person_owned(list(dict.fromkeys(asked.values())), index, near)
        if owned is None:
            return {}
        never.update(path for path, location in asked.items() if location[1] in owned)
        if protected is not None:
            protected.update(never)
        return {path: location for path, location in locations.items() if location[1] not in owned}

    def _sorted_out(self, paths: list[str | Path], resolved: dict[str, Path], *, platform: bool,
                    ) -> tuple[dict[str, tuple[Path, Path]], dict[str, tuple[Path, Path]], set[str]]:
        """Each path's entry; with ``platform``, also the platform's own; and the paths never to remove."""
        locations: dict[str, tuple[Path, Path]] = {}
        unreached: dict[str, tuple[Path, Path]] = {}
        never: set[str] = set()
        for path in paths:
            candidate = resolved[str(path)]
            result = self._entry(candidate)
            if result is None:
                if platform:
                    self._no_entry(str(path), candidate, never, unreached)
            elif has_holding_prefix(result[1].name) or self._meets_repository(result[1]):
                never.add(str(path))
            else:
                locations[str(path)] = result
        return locations, unreached, never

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

    def _person_owned(self, unique: list[Location], index: EntryIndex,
                      near: NearbyRegistrations | None) -> set[Path] | None:
        """The entries holding something the person owns, or inside it; None when that cannot be read."""
        if not unique:
            return set()
        try:
            paths = person_owned_paths(self.db, near, unique)
        except sqlite3.Error as error:
            self.error = error
            log.warning('WorkAreas ownership lookup failed: %r', error)
            self.valid = False
            return None
        # The index's lookups in place of a test of every owned path against every entry:
        # that test took 20.8 s for 600 entries against 2,000 owned paths, where the
        # whole ask now takes 0.4 s (measured for cebertowicz/corsia#4264).
        index.include(unique)
        asked = set(unique)
        return {location[1] for path in paths for location in index.touched(path, follow=True) if location in asked}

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

    def covers_place(self, path: Path, index: EntryIndex) -> bool:
        """Whether a scope read here holds the place ``path`` sits, wherever a link there points."""
        place = resolve_with_memo(path.parent, index.memo) / path.name
        return self._entry(place, platform=True) is not None

    def entry_for(self, path: str | Path) -> tuple[Path, Path] | None:
        return self.entries_for([path]).get(str(path))


def is_in_work_area(path: str | Path, db, *, areas: WorkAreas | None = None) -> bool:
    return (areas or WorkAreas(db)).entry_for(path) is not None
