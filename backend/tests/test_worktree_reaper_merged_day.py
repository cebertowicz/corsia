"""A clean merged worktree leaves a full day after the later of its merge and its newest change.

Real Git worktrees in a temporary repository. Turn, process and open-PR reads are scripted.
"""

from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from infra import worktree_reaper, worktree_reaper_checks, worktree_reaper_store
import infra.worktree_reaper_pr as worktree_reaper_pr
from infra.worktree_reaper import RepoReport
from tests.test_worktree_reaper import (  # noqa: F401
    DAY, UUID, FakeProbe, _add, _age_all, _git, _merged, _merged_ago, _policy, _reasons, _run,
    isolated, repo,
)

NAME = f"{UUID}-feature"
OWNER_TURNS = pytest.mark.parametrize("turns", [set(), {UUID}], ids=["owner_idle", "owner_mid_turn"])


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(worktree_reaper, "ProcessProbe", FakeProbe)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: set())


def _turns(monkeypatch, turns: set[str]) -> None:
    monkeypatch.setattr(worktree_reaper_checks, "_load_active_threads", lambda: turns)


def _merge(repo: Path, worktree: Path, branch: str = "feature") -> RepoReport:
    sha = _git(worktree, "rev-parse", "HEAD")
    return worktree_reaper_pr.reap_merged_pr(_merged(repo, branch, sha), policies=[_policy(repo)])


def _another_merge(repo: Path) -> RepoReport:
    """Merge a second PR in the repository; its own worktree is always inside its day."""
    path = repo / ".worktrees" / "second"
    return _merge(repo, path if path.exists() else _add(repo, "second", "second"), "second")


@OWNER_TURNS
def test_it_stays_for_its_day_then_goes_at_the_next_merge(repo, monkeypatch, turns):
    _turns(monkeypatch, turns)
    wt = _add(repo, NAME, "feature")
    assert _reasons(_merge(repo, wt)) == {NAME: "recent"} and wt.is_dir()

    _merged_ago(repo, wt, DAY - 600)
    assert _reasons(_another_merge(repo))[NAME] == "recent" and wt.is_dir()

    _merged_ago(repo, wt, DAY + 60)
    report = _another_merge(repo)
    assert report.removed == 1 and _reasons(report) == {"second": "recent"}
    assert not wt.exists()
    assert _git(repo, "rev-parse", "--verify", "refs/heads/feature")
    assert set(worktree_reaper_store.pr_terminal_records()) == {str(repo / ".worktrees" / "second")}


@OWNER_TURNS
def test_the_nightly_pass_takes_it_too(repo, monkeypatch, turns):
    _turns(monkeypatch, turns)
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, DAY + 60)
    assert _run(repo).removed == 1 and not wt.exists()


@OWNER_TURNS
@pytest.mark.parametrize("prs,reason", [({"feature"}, "open_pr"), (None, "pr_state_unknown")])
def test_another_open_pr_or_an_unreadable_github_keeps_it(repo, monkeypatch, turns, prs, reason):
    _turns(monkeypatch, turns)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: prs)
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    assert _reasons(_another_merge(repo))[NAME] == reason
    assert _reasons(_run(repo))[NAME] == reason and wt.is_dir()


def test_an_old_worktree_merged_just_now_waits_a_day_from_the_merge(repo):
    wt = _add(repo, NAME, "feature")
    _age_all(repo, wt, 3 * DAY)
    assert _reasons(_merge(repo, wt)) == {NAME: "recent"}
    assert _reasons(_another_merge(repo))[NAME] == "recent" and wt.is_dir()


@pytest.mark.parametrize("changed", ["ro/kept", "node_modules/pkg/index.js"])
def test_one_change_deep_inside_restarts_the_day(repo, changed):
    wt = _add(repo, NAME, "feature")
    (wt / changed).parent.mkdir(parents=True, exist_ok=True)
    (wt / changed).write_text("x\n")
    _merged_ago(repo, wt, 2 * DAY)
    os.utime(wt / changed)
    assert _reasons(_another_merge(repo))[NAME] == "recent" and wt.is_dir()


def test_a_repeated_merge_event_does_not_restart_the_day(repo):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, DAY - 600)
    first = worktree_reaper_store.pr_terminal_records()
    _merge(repo, wt)
    assert worktree_reaper_store.pr_terminal_records() == first


@pytest.mark.parametrize("name,reason", [("README", "dirty"), ("notes.md", "untracked")])
def test_unsaved_work_keeps_it_past_its_day(repo, name, reason):
    wt = _add(repo, NAME, "feature")
    (wt / name).write_text("mine\n")
    _merged_ago(repo, wt, 2 * DAY)
    assert _reasons(_another_merge(repo))[NAME] == reason
    assert (wt / name).read_text() == "mine\n"


def test_a_running_program_keeps_it_past_its_day(repo, monkeypatch):
    monkeypatch.setattr(worktree_reaper, "ProcessProbe", lambda: FakeProbe({NAME: "in_use"}))
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    assert _reasons(_another_merge(repo))[NAME] == "in_use" and wt.is_dir()


def test_a_commit_after_the_merge_returns_it_to_the_ordinary_rule(repo):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    (wt / "more").write_text("x")
    _git(wt, "add", "more")
    _git(wt, "commit", "-q", "-m", "more")
    _age_all(repo, wt, 2 * DAY)
    assert _reasons(_another_merge(repo))[NAME] == "ahead_of_pr"
    assert str(wt) not in worktree_reaper_store.pr_terminal_records()
    assert _reasons(_run(repo))[NAME] == "recent" and wt.is_dir()


@pytest.mark.parametrize("damage", [{}, {"recorded_at": None}, {"recorded_at": "soon"}])
def test_a_record_without_its_merge_time_leaves_the_ordinary_rule(repo, damage):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    head = _git(wt, "rev-parse", "HEAD")
    worktree_reaper_store._write({str(wt): {"head": head, **damage}})
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()


def test_a_merge_in_one_repository_leaves_another_ones_worktrees(repo, tmp_path):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(repo), str(other))
    _git(other, "remote", "set-url", "origin", "git@github.com:Owner/Repo.git")
    report = _merge(other, _add(other, "theirs", "feature"))
    assert report.scanned == 1 and _reasons(report) == {"theirs": "recent"} and wt.is_dir()


def test_an_ignored_file_written_during_the_removal_puts_it_back(repo, monkeypatch):
    # Git ignores the file, so only the second look at the file times sees it.
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    real = worktree_reaper.status_at

    def _late(ctx, candidate, path, merged):
        (path / "node_modules").mkdir()
        return real(ctx, candidate, path, merged)

    monkeypatch.setattr(worktree_reaper, "status_at", _late)
    assert _reasons(_run(repo)) == {NAME: "raced_dirty"}
    assert (wt / "node_modules").is_dir()


def test_a_fresh_merge_asks_neither_git_status_nor_github_nor_processes(repo, monkeypatch):
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("read before the day was up")

    monkeypatch.setattr(worktree_reaper_checks, "status_skip_reason", _unexpected)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", _unexpected)
    monkeypatch.setattr(FakeProbe, "skip_reason", _unexpected)
    wt = _add(repo, NAME, "feature")
    started = time.time()
    assert _reasons(_merge(repo, wt)) == {NAME: "recent"}
    assert worktree_reaper_store.pr_terminal_records()[str(wt)].merged_at >= started
