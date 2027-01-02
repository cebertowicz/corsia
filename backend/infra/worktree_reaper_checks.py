"""Safety checks for the worktree reaper, cheapest first.

The first failed check ends a worktree's processing and names the skip reason.
Every check fails closed: a probe error is a skip with its own reason, never
a pass.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from uuid import UUID

from loguru import logger

from infra.worktree_reaper_probe import (
    ProcessProbe,
    ReaperGitError,
    WorktreeEntry,
    git_lock_files,
    has_unpublished_commits,
    is_ancestor,
    list_worktrees,
    open_pr_branches,
    has_worktree_config,
    status_skip_reason,
    worktree_git_env,
)
from infra.worktree_reaper_scan import Candidate, idle_since, newest_tree_mtime


# The one short idle clock, a full day. A published worktree with no open PR
# leaves once idle this long. So does a worktree whose owning worker is gone,
# uncommitted and unpublished work included; its branch outlives the tree. A clean
# merged worktree leaves a full day after its merge or its newest change, whichever
# is later, even while its owner's turn runs.
# No reading yet: needs how long a gone owner's worktree is still returned to.
SHORT_IDLE_THRESHOLD_SECONDS = 86400


def _load_active_threads() -> set[str]:
    from core.turn_core import active_turn_thread_ids

    return active_turn_thread_ids()


def _load_thread_lifecycles() -> dict[str, RemovalVerdict | None]:
    """Map every thread id to how a gone owner's idle worktree leaves; None while it may return.

    DISCARD: any purged thread (worker, roster agent or root thread), so it cannot
    come back. DIRTY: a temporary worker (spawned, not a roster agent) archived
    for any reason. None: every other thread, including an archived roster agent
    or root thread; its worktree is never gone here.
    """
    from infra.database import get_db

    connection = get_db()
    try:
        rows = connection.execute(
            "SELECT id, spawned_by, agent_enabled, lifecycle_state FROM threads",
        ).fetchall()
    finally:
        connection.close()
    verdicts: dict[str, RemovalVerdict | None] = {}
    for row in rows:
        state = row["lifecycle_state"] or "active"
        worker = row["spawned_by"] is not None and not row["agent_enabled"]
        if state == "purged":
            verdicts[str(row["id"])] = RemovalVerdict.DISCARD
        elif worker and state == "archived":
            verdicts[str(row["id"])] = RemovalVerdict.DIRTY
        else:
            verdicts[str(row["id"])] = None
    return verdicts


@dataclass
class CheckContext:
    """Per-run state shared by every check in one repository pass."""

    repo: Path
    probe: ProcessProbe
    now: float
    # The repository's ``generated_trees``: read once per pass.
    generated: frozenset[str] = frozenset()
    _active_threads: set[str] | None = field(default=None, init=False)
    _threads_loaded: bool = field(default=False, init=False)
    _open_prs: set[str] | None = field(default=None, init=False)
    _prs_loaded: bool = field(default=False, init=False)
    _lifecycles: dict[str, RemovalVerdict | None] | None = field(default=None, init=False)
    _lifecycles_loaded: bool = field(default=False, init=False)

    def owner_verdict(
        self, owner: str | None, *, fresh: bool = False,
    ) -> RemovalVerdict | None:
        """How a gone owner's worktree leaves, or None while any thread it can mean may return.

        A short owner matches by prefix. An unmatched full UUID is gone;
        an unreadable table and unmatched short names remain unknown.
        """
        if owner is None:
            return None
        if fresh or not self._lifecycles_loaded:
            self._lifecycles_loaded = True
            try:
                self._lifecycles = _load_thread_lifecycles()
            except Exception as exc:
                logger.warning("worktree_reaper: thread lifecycle read failed: {}", exc)
                self._lifecycles = None
        if self._lifecycles is None:
            return None
        matches = [verdict for thread, verdict in self._lifecycles.items()
                   if thread == owner or thread.startswith(owner)]
        if not matches:
            try:
                full_uuid = str(UUID(owner)) == owner
            except ValueError:
                full_uuid = False
            return RemovalVerdict.DIRTY if full_uuid else None
        if all(verdict is RemovalVerdict.DISCARD for verdict in matches):
            return RemovalVerdict.DISCARD
        if None in matches:
            return None
        return RemovalVerdict.DIRTY

    def gone_owner_verdict(
        self, candidate: Candidate, idle: float, *, fresh: bool = False,
    ) -> str | RemovalVerdict | None:
        """DISCARD, DIRTY or CLEAN for an idle worktree of a gone owner; None when the rule does not apply.

        Idle means nothing anywhere in the tree changed for the day, not only
        Git's files: someone may be finishing the work in an editor. A tree with
        nothing uncommitted is CLEAN for any owner: its branch keeps every commit,
        so it takes the ordinary clean removal, re-checked in the quarantine.
        """
        if self.now - idle < SHORT_IDLE_THRESHOLD_SECONDS:
            return None
        verdict = self.owner_verdict(candidate.owner_thread, fresh=fresh)
        if verdict is None:
            return None
        newest = newest_tree_mtime(candidate.path)
        if newest is None:
            return "unreadable"
        if self.now - newest < SHORT_IDLE_THRESHOLD_SECONDS:
            return "recent"
        status = _status_reason(self, candidate, False)
        if status == "status_error":
            return status
        if status is None:
            verdict = RemovalVerdict.CLEAN
        if fresh:
            self.probe.refresh()
        return self.probe.skip_reason(candidate.path) or verdict

    def open_pr_branches(self, *, fresh: bool = False) -> set[str] | None:
        """Open-PR head branches, read once per pass; None when unknown.

        ``fresh`` re-reads them, as the pre-removal recheck must.
        """
        if fresh or not self._prs_loaded:
            self._prs_loaded = True
            self._open_prs = open_pr_branches(self.repo)
        return self._open_prs

    def is_recent(
        self, entry: WorktreeEntry | None, idle_since_value: float,
        threshold_seconds: float, short_threshold_seconds: float | None,
    ) -> bool:
        """Return whether the idle clock still protects a worktree.

        The short clock replaces the long one only for a worktree whose HEAD is
        contained in a remote-tracking ref and whose branch has no open PR; an
        unknown PR set keeps the long clock.
        """
        idle = self.now - idle_since_value
        if idle >= threshold_seconds:
            return False
        if short_threshold_seconds is None or idle < short_threshold_seconds:
            return True
        if entry is None or entry.head is None or has_unpublished_commits(self.repo, entry.head):
            return True
        open_prs = self.open_pr_branches()
        if open_prs is None:
            return True
        branch = (entry.branch or "").removeprefix("refs/heads/")
        return branch in open_prs

    def thread_skip_reason(self, owner: str | None, *, fresh: bool = False) -> str | None:
        """Return ``thread_active`` when the owning thread has a running turn.

        The first call reads the active turns once per pass; ``fresh`` re-reads
        them, as the pre-removal recheck must.
        """
        if owner is None:
            return None
        if fresh or not self._threads_loaded:
            self._threads_loaded = True
            try:
                self._active_threads = _load_active_threads()
            except Exception as exc:
                logger.warning("worktree_reaper: active turn read failed: {}", exc)
                self._active_threads = None
        if self._active_threads is None:
            return "thread_state_unknown"
        if any(thread == owner or thread.startswith(owner) for thread in self._active_threads):
            return "thread_active"
        return None


def status_at(ctx: CheckContext, candidate: Candidate, path: Path, merged: bool) -> str | None:
    """Run the tree check that clears ``candidate`` against ``path``, where it now is.

    The removal path runs it again at the quarantine path; a Git failure raises.
    """
    git_env = worktree_git_env(ctx.repo, candidate.admin, path)
    return status_skip_reason(path, git_env, merged=merged, generated=ctx.generated)


def changed_within_a_day(ctx: CheckContext, path: Path, *, moved: bool = False) -> str | None:
    """Return why the newest change in the tree at ``path`` still keeps it, or None."""
    newest = newest_tree_mtime(path, moved=moved)
    if newest is None:
        return "unreadable"
    return "recent" if ctx.now - newest < SHORT_IDLE_THRESHOLD_SECONDS else None


def _merged_skip_reason(
    ctx: CheckContext, entry: WorktreeEntry | None, path: Path,
) -> str | None:
    """Return what keeps a clean merged worktree whose day is up by Git's own files."""
    reason = changed_within_a_day(ctx, path)
    if reason:
        return reason
    prs = ctx.open_pr_branches()
    if prs is None:
        return "pr_state_unknown"
    if entry and (entry.branch or "").removeprefix("refs/heads/") in prs:
        return "open_pr"
    return ctx.probe.skip_reason(path)


def _status_reason(ctx: CheckContext, candidate: Candidate, merged: bool) -> str | None:
    try:
        return status_at(ctx, candidate, candidate.path, merged)
    except ReaperGitError:
        return "status_error"


def _entry_reason(entry: WorktreeEntry | None) -> str | None:
    if entry is None:
        return "unregistered"
    if entry.locked:
        return "locked"
    if entry.prunable:
        return "orphan"
    return None


class RemovalVerdict(Enum):
    # Remove the tree although it holds uncommitted, untracked, ignored or submodule
    # work; nothing is copied out. The opposite of the ``dirty`` skip reason, which keeps it.
    DIRTY = "remove_with_work"
    # The owner is purged.
    DISCARD = "discard"
    # A gone owner's tree with nothing uncommitted: the ordinary clean removal.
    CLEAN = "clean"


def _status_verdict(
    ctx: CheckContext, entry: WorktreeEntry | None, path: Path, status: str | None,
    idle: float, threshold: float,
) -> str | RemovalVerdict | None:
    if status is None or status in ("status_error", "submodule"):
        return status
    if ctx.now - idle < threshold:
        return status
    # Git's admin files move only on Git commands; an editor writes the tree.
    # Uncommitted work leaves only when nothing anywhere in it changed either.
    newest = newest_tree_mtime(path)
    if newest is None or ctx.now - newest < threshold:
        return status
    prs = ctx.open_pr_branches()
    if prs is None:
        return "pr_state_unknown"
    if entry and (entry.branch or "").removeprefix("refs/heads/") in prs:
        return "open_pr"
    return RemovalVerdict.DIRTY


def _is_recent(
    ctx: CheckContext, entry: WorktreeEntry | None, idle: float, merged_at: float | None,
    threshold_seconds: float, short_threshold_seconds: float | None,
) -> bool:
    """Return whether the clock still protects a worktree: file times only when it merged."""
    if merged_at is not None:
        return ctx.now - max(idle, merged_at) < SHORT_IDLE_THRESHOLD_SECONDS
    return ctx.is_recent(entry, idle, threshold_seconds, short_threshold_seconds)


def candidate_verdict(
    ctx: CheckContext, candidate: Candidate, threshold_seconds: float,
    *, merged_at: float | None = None, short_threshold_seconds: float | None = None,
) -> str | RemovalVerdict | None:
    """Return a skip reason or removal verdict.

    ``merged_at`` is when the worktree's PR merged, None when it did not. A clean
    merged worktree leaves a full day after the later of the merge and the newest
    change in it, whether or not its owner has a running turn. Uncommitted edits
    and files never added to Git require the long idle clock even there.
    """
    reason = _entry_reason(candidate.entry)
    if reason:
        return reason
    if git_lock_files(candidate.admin):
        return "git_lock"
    if has_worktree_config(candidate.admin):
        return "worktree_config"
    gone = ctx.gone_owner_verdict(candidate, candidate.idle_since)
    if gone is not None:
        return gone
    if _is_recent(ctx, candidate.entry, candidate.idle_since, merged_at,
                  threshold_seconds, short_threshold_seconds):
        return "recent"
    verdict = _status_verdict(
        ctx, candidate.entry, candidate.path,
        _status_reason(ctx, candidate, merged_at is not None),
        candidate.idle_since, threshold_seconds,
    )
    if isinstance(verdict, str):
        return verdict
    if verdict is None and merged_at is not None:
        return _merged_skip_reason(ctx, candidate.entry, candidate.path)
    return (ctx.probe.skip_reason(candidate.path)
            or ctx.thread_skip_reason(candidate.owner_thread)
            or verdict)


def recheck_before_removal(
    ctx: CheckContext,
    candidate: Candidate,
    threshold_seconds: float,
    expected_head: str | None = None,
    *, merged_at: float | None = None, short_threshold_seconds: float | None = None,
) -> str | RemovalVerdict | None:
    """Repeat every check against live state just before acting.

    A pass can run for minutes after the first check, so nothing cached is
    trusted here: registration, locks, the idle clock, the worktree status,
    live processes and running turns are all read again, under the same
    ``merged_at`` rules as the first check. The open-PR set is the exception: a
    slow ``gh`` call never holds the repo lock, so this uses the set the pass
    already read, which the caller re-reads before removing uncommitted work.
    ``expected_head`` (the head recorded at merge time) must still contain the
    worktree's current HEAD.
    """
    try:
        entry = next(
            (item for item in list_worktrees(ctx.repo) if item.path == candidate.path),
            None,
        )
    except ReaperGitError:
        return "status_error"
    reason = _entry_reason(entry)
    if reason:
        return reason
    if git_lock_files(candidate.admin):
        return "git_lock"
    if has_worktree_config(candidate.admin):
        return "worktree_config"
    idle = idle_since(candidate.path, candidate.admin)
    gone = ctx.gone_owner_verdict(candidate, idle, fresh=True)
    if gone is not None:
        return gone
    if _is_recent(ctx, entry, idle, merged_at, threshold_seconds, short_threshold_seconds):
        return "recent"
    if expected_head is not None:
        head = entry.head if entry else None
        try:
            if head is None or not is_ancestor(ctx.repo, head, expected_head):
                return "ahead_of_pr"
        except ReaperGitError:
            return "status_error"
    verdict = _status_verdict(
        ctx, entry, candidate.path, _status_reason(ctx, candidate, merged_at is not None),
        idle, threshold_seconds,
    )
    if isinstance(verdict, str):
        return verdict
    ctx.probe.refresh()
    if verdict is None and merged_at is not None:
        return _merged_skip_reason(ctx, entry, candidate.path)
    return (ctx.probe.skip_reason(candidate.path)
            or ctx.thread_skip_reason(candidate.owner_thread, fresh=True)
            or verdict)
