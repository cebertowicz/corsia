"""The quiet-PR sweep's ``pulls/{n}`` read, and what it does when GitHub answers not found.

A second not-found in a row ends the PR as closed through the same writer as a
read showing it closed, so its rows retire and nothing wakes. It ends only when,
in the same sweep, another PR in that repository read as found: a fault that
answers 404 for every pulls read in a repository, or an account that lost the
repository, then ends nothing, since a PR ended here was never closed on GitHub
and no reopen event would bring it back. So ends are decided once the sweep has
read every PR (``finish_sweep``). Otherwise, as for a first not-found, the
doubling wait in ``github_pr_quiet_rows`` continues. A read that shows the PR
again clears its count there, so one stray not-found never ends it.

Each sweep's PRs inside a not-found wait, and those it ended, are logged as one
WARNING summary, only when either set changed since the last: per-row lines log
at INFO, which a served install drops.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from events.connectors import github_notifications_feed as feed
from events.connectors import github_pr_quiet_rows as rows
from infra.db_async import run_in_db
from infra.github_pr_identity import GITHUB_INTEGRATION, PR_TYPE
from registry import pr_lifecycle

log = logging.getLogger(__name__)

Get = Callable[[str], Awaitable[Any]]
#: ``read_pull``'s answer when GitHub has no such pull request.
NOT_FOUND = object()

#: This sweep: repositories with a PR read as found; PRs not found again (id -> repo).
_found_repos: set[str] = set()
_second: dict[str, str] = {}
#: This sweep's PRs inside a not-found wait, with their next read, and those it ended.
_waiting: dict[str, datetime] = {}
_ended: list[str] = []
#: What the last summary said, so an unchanged sweep logs nothing.
_last_logged: tuple[frozenset[str], tuple[str, ...]] | None = None


def new_sweep() -> None:
    """Forget the last sweep's answers."""
    for kept in (_found_repos, _second, _waiting):
        kept.clear()
    _ended.clear()


async def waiting(candidate: Any, now: datetime) -> bool:
    """Whether the sweep skips this PR: GitHub answered not found and its wait runs on."""
    until = await run_in_db(rows.unfound_until, candidate.external_id)
    if until is None or now >= until:
        return False
    _waiting[candidate.external_id] = until
    return True


async def read_pull(get: Get, candidate: Any, now: datetime, sweep_interval_s: float) -> Any:
    """Read ``pulls/{n}``: its body, or ``NOT_FOUND`` once the not-found is noted.

    Any other failure is raised, so the PR is asked again next sweep.
    """
    try:
        body = await get(f"repos/{candidate.repo}/pulls/{candidate.number}")
    except feed.FeedError as exc:
        if exc.error_class != "http_404":
            raise
        if await run_in_db(rows.unfound_answers, candidate.external_id) > 0:
            _second[candidate.external_id] = candidate.repo  # decided in finish_sweep
        else:
            await _wait(candidate.external_id, now, sweep_interval_s)
        return NOT_FOUND
    _found_repos.add(candidate.repo)
    return body


async def _wait(external_id: str, now: datetime, sweep_interval_s: float) -> None:
    _waiting[external_id] = await run_in_db(rows.record_unfound, external_id, now, sweep_interval_s)


async def finish_sweep(now: datetime, sweep_interval_s: float) -> None:
    """End each PR not found twice in a repository where another PR read as found;
    the rest wait. Then log the summary if it changed."""
    for external_id, repo in _second.items():
        try:
            if repo not in _found_repos:
                await _wait(external_id, now, sweep_interval_s)
                continue
            await run_in_db(
                pr_lifecycle.record_pull_request_ended,
                GITHUB_INTEGRATION, PR_TYPE, external_id, pr_state="closed",
            )
            await run_in_db(rows.forget, external_id)
            _ended.append(external_id)
        except Exception as exc:  # noqa: BLE001 — asked again next sweep; the next PR still ends
            log.warning("pr-quiet-watch: %s not-found end failed: %s", external_id, exc)
    _log_summary()


def _log_summary() -> None:
    global _last_logged
    said = (frozenset(_waiting), tuple(_ended))
    if said != _last_logged and (_waiting or _ended or _last_logged is not None):
        _last_logged = said
        log.warning("pr-quiet-watch: %s", summary(_waiting, _ended))


def summary(waiting: dict[str, datetime], ended: list[str]) -> str:
    """One line: the two counts and the wait's span first, then the PRs by repo and number,
    so the figures survive a cut at the log's length limit."""
    def numbers(ids: Any) -> str:
        by_repo: dict[str, list[str]] = {}
        for external_id in sorted(ids):
            repo, _, number = external_id.rpartition("#")
            by_repo.setdefault(repo, []).append(number)
        return "; ".join(f"{repo} {' '.join(sorted(nums, key=int))}" for repo, nums in by_repo.items())

    times = sorted(waiting.values())
    line = f"{len(ended)} PRs ended as gone, {len(waiting)} inside a not-found wait"
    if times:
        line += f" (next reads {times[0].isoformat()} to {times[-1].isoformat()})"
    if ended:
        line += f"; ended: {numbers(ended)}"
    return line + (f"; waiting: {numbers(waiting)}" if waiting else "")
