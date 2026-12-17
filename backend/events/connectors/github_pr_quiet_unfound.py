"""What the quiet-PR sweep does when GitHub answers not found for an owned PR.

A second not-found in a row, while the same account can read the repository,
means GitHub has no such pull request: its end is recorded as closed through the
same writer as a read showing it closed, so its rows retire and nothing wakes. A
first not-found, or a repository out of reach (access lost, a private
repository), keeps the doubling wait in ``github_pr_quiet_rows``. A read that
shows the PR again clears the count there, so one stray not-found never ends it.

Each sweep's PRs inside a not-found wait, and those it ended, are logged as one
WARNING summary at the start of the next sweep, only when either set changed
since the last summary: per-row lines log at INFO, which a served install drops.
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

#: repo -> whether GitHub shows it to this account; one sweep's reads only.
_readable: dict[str, bool] = {}
#: This sweep's PRs inside a not-found wait, with their next read, and those it ended.
_waiting: dict[str, datetime] = {}
_ended: list[str] = []
#: What the last summary said, so an unchanged sweep logs nothing.
_last_logged: tuple[frozenset[str], tuple[str, ...]] | None = None


def new_sweep() -> None:
    """Log the last sweep's summary if it changed, then forget its answers."""
    global _last_logged
    said = (frozenset(_waiting), tuple(_ended))
    if said != _last_logged and (_waiting or _ended or _last_logged is not None):
        _last_logged = said
        log.warning("pr-quiet-watch: %s", summary(_waiting, _ended))
    _readable.clear()
    _waiting.clear()
    _ended.clear()


def summary(waiting: dict[str, datetime], ended: list[str]) -> str:
    """One line: how many PRs wait and until when, by repo and number, and which were ended."""
    def numbers(ids: Any) -> str:
        by_repo: dict[str, list[str]] = {}
        for external_id in sorted(ids):
            repo, _, number = external_id.rpartition("#")
            by_repo.setdefault(repo, []).append(number)
        return "; ".join(f"{repo} {' '.join(sorted(nums, key=int))}" for repo, nums in by_repo.items())

    times = sorted(waiting.values())
    line = f"{len(waiting)} PRs inside a not-found wait"
    if times:
        line += f", next reads {times[0].isoformat()} to {times[-1].isoformat()} ({numbers(waiting)})"
    line += f"; {len(ended)} ended as gone"
    return line + (f" ({numbers(ended)})" if ended else "")


async def waiting(candidate: Any, now: datetime) -> bool:
    """Whether the sweep skips this PR: GitHub answered not found and its wait runs on."""
    until = await run_in_db(rows.unfound_until, candidate.external_id)
    if until is None or now >= until:
        return False
    _waiting[candidate.external_id] = until
    return True


async def _repo_readable(get: Get, repo: str) -> bool:
    """Read once per repo per sweep. A 404 is no; any other failure is raised,
    so nothing ends on it and the PR is asked again next sweep."""
    if repo not in _readable:
        try:
            await get(f"repos/{repo}")
            _readable[repo] = True
        except feed.FeedError as exc:
            if exc.error_class != "http_404":
                raise
            _readable[repo] = False
    return _readable[repo]


async def record_unfound_or_end(get: Get, candidate: Any, now: datetime, sweep_interval_s: float) -> None:
    """``pulls/{n}`` answered not found for the sweep's ``candidate`` (its
    ``external_id`` and ``repo``): end a PR that no longer exists, else wait."""
    external_id, repo = candidate.external_id, candidate.repo
    if await run_in_db(rows.unfound_answers, external_id) > 0 and (
        await _repo_readable(get, repo)
    ):
        await run_in_db(
            pr_lifecycle.record_pull_request_ended,
            GITHUB_INTEGRATION, PR_TYPE, external_id, pr_state="closed",
        )
        await run_in_db(rows.forget, external_id)
        _ended.append(external_id)
        log.info("%s not found twice in a readable repository; ended as closed", external_id)
        return
    _waiting[external_id] = await run_in_db(rows.record_unfound, external_id, now, sweep_interval_s)
