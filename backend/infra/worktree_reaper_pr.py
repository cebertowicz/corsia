"""The ``pr_merged`` trigger for the worktree reaper.

The router's source-fact step is synchronous and must never wait on Git or
see a reaper error, so ``schedule_merged_pr_record`` starts one ``to_thread``
task, kept by the process's background-task keeper until it finishes, and
drained at shutdown. There is no loop: one merge, one task. It only records the
merged worktree; the nightly pass removes it once its day is up. Every outcome,
including "nothing mapped", emits the run metric.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from infra.background_tasks import track_background_task
from infra.project_repo_policy import RepoPolicy, list_registered_repo_policies
from infra.worktree_reaper import RepoReport, emit_report, failed_report
from infra.worktree_reaper_probe import (
    ReaperGitError,
    WorktreeEntry,
    is_ancestor,
    list_worktrees,
    origin_full_name,
)
from infra.worktree_reaper_scan import owner_thread
from infra.worktree_reaper_store import remember_pr_terminal
from tools.sandbox_config import repo_worktree_root


def _policy_for(full_name: str, policies: list[RepoPolicy]) -> RepoPolicy | None:
    for policy in policies:
        if not policy.source_binding_valid or policy.enforcement_error:
            continue
        try:
            if origin_full_name(policy.path) == full_name.lower():
                return policy
        except ReaperGitError:
            continue
    return None


def _mapped_worktree(
    repo: Path, branch: str, pr_sha: str, report: RepoReport,
) -> WorktreeEntry | None:
    matches = [
        entry for entry in list_worktrees(repo)
        if entry.branch == f"refs/heads/{branch}"
    ]
    entry = matches[0] if len(matches) == 1 else None
    if entry is None or repo_worktree_root(entry.path, repo) != entry.path:
        report.skip(branch, None, "no_worktree")
        return None
    if entry.head is None or not is_ancestor(repo, entry.head, pr_sha):
        report.skip(entry.path.name, None, "ahead_of_pr")
        return None
    return entry


def _merge_facts(pr: dict[str, Any]) -> tuple[str, str, float] | None:
    """Return the PR's branch, head and GitHub's merge time, or None when one is missing."""
    head = pr.get("head") or {}
    branch, pr_sha = head.get("ref"), head.get("sha")
    try:
        merged = datetime.fromisoformat(pr["merged_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (merged.tzinfo and isinstance(branch, str) and isinstance(pr_sha, str)):
        return None
    return branch, pr_sha, merged.timestamp()


def record_merged_pr(
    payload: dict[str, Any], *, policies: list[RepoPolicy] | None = None,
) -> RepoReport:
    """Record the worktree mapped to one merged PR; nothing is removed here.

    The report says why each worktree stays: one just recorded is ``recent``.
    """
    repository = payload.get("repository") or {}
    pr = payload.get("pull_request") or {}
    head = pr.get("head") or {}
    full_name = str(repository.get("full_name") or "")
    report = RepoReport(repo=full_name, trigger="pr_terminal")
    if (head.get("repo") or {}).get("full_name") != full_name:
        report.skip(str(head.get("ref")), None, "fork")
        return report
    facts = _merge_facts(pr)
    if not full_name or facts is None:
        report.skip(str(head.get("ref")), None, "payload_incomplete")
        return report
    branch, pr_sha, merged_at = facts
    loaded = policies if policies is not None else list_registered_repo_policies()
    policy = _policy_for(full_name, loaded)
    if policy is None:
        report.skip(branch, None, "no_repo")
        return report
    repo = policy.path.resolve(strict=False)
    report.repo = str(repo)
    worktree = _mapped_worktree(repo, branch, pr_sha, report)
    if worktree is None or worktree.head is None:
        return report
    remember_pr_terminal(worktree.path, worktree.head, merged_at)
    report.scanned = 1
    report.skip(worktree.path.name, owner_thread(worktree.path.name), "recent")
    return report


def _record_merged_pr_safely(payload: dict[str, Any]) -> None:
    try:
        report = record_merged_pr(payload)
    except Exception as exc:
        logger.exception("worktree_reaper: merged PR could not be recorded")
        repo = str((payload.get("repository") or {}).get("full_name") or "")
        report = failed_report(repo, "pr_terminal", "pass_error", exc)
    try:
        emit_report(report)
    except Exception:
        logger.exception("worktree_reaper: metric emit failed")


def schedule_merged_pr_record(payload: dict[str, Any]) -> None:
    """Record a merged PR's worktree for the nightly pass, off the loop; never blocks or raises."""
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(
            asyncio.to_thread(_record_merged_pr_safely, payload),
            name="worktree_reaper_pr:merged_pr_record",
        )
    except Exception:
        logger.exception("worktree_reaper: could not schedule the merged-PR record")
        return
    track_background_task(task)
