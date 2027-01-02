"""A clean merged worktree leaves a full day after the later of its merge and its newest change.

A merge records the worktree and the nightly pass removes it. Real Git worktrees in a
temporary repository; turn, process and open-PR reads are scripted.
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
PRS_NOT_CLEAR = pytest.mark.parametrize("prs", [{"feature"}, None], ids=["open_pr", "list_unreadable"])


@pytest.fixture(autouse=True)
def reads(monkeypatch):
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: set())


def _turns(monkeypatch, turns: set[str]) -> None:
    monkeypatch.setattr(worktree_reaper_checks, "_load_active_threads", lambda: turns)


def _merge(repo: Path, worktree: Path, ago: float = 0.0) -> RepoReport:
    """Deliver GitHub's event for a PR from the worktree's head, merged ``ago`` seconds back."""
    event = _merged(repo, "feature", _git(worktree, "rev-parse", "HEAD"), merged_at=time.time() - ago)
    return worktree_reaper_pr.record_merged_pr(event, policies=[_policy(repo)])


def _merged_at(worktree: Path) -> float:
    return worktree_reaper_store.pr_terminal_records()[str(worktree)].merged_at


@OWNER_TURNS
def test_it_stays_for_its_day_then_goes_at_night(repo, monkeypatch, turns):
    _turns(monkeypatch, turns)
    wt = _add(repo, NAME, "feature")
    assert _reasons(_merge(repo, wt)) == {NAME: "recent"}
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()

    _merged_ago(repo, wt, DAY - 600)
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()

    _merged_ago(repo, wt, DAY + 60)
    report = _run(repo)
    assert report.removed == 1 and report.skips == [] and not wt.exists()
    assert _git(repo, "rev-parse", "--verify", "refs/heads/feature")
    assert worktree_reaper_store.pr_terminal_records() == {}


@OWNER_TURNS
def test_a_second_pr_merged_from_the_same_head_starts_its_own_day(repo, monkeypatch, turns):
    _turns(monkeypatch, turns)
    wt = _add(repo, NAME, "feature")
    _age_all(repo, wt, 3 * DAY)
    _merge(repo, wt, ago=2 * DAY)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: {"feature"})
    assert _reasons(_run(repo)) == {NAME: "recent"}

    _merge(repo, wt)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: set())
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()


def test_a_repeated_or_late_event_does_not_restart_the_day(repo):
    wt = _add(repo, NAME, "feature")
    _merge(repo, wt, ago=600)
    first = _merged_at(wt)
    _merge(repo, wt, ago=600)
    assert abs(_merged_at(wt) - first) <= 1  # the same event, to the second
    _merge(repo, wt, ago=2 * DAY)
    assert abs(_merged_at(wt) - first) <= 1


def test_an_event_that_arrives_late_counts_the_day_from_the_merge(repo):
    wt = _add(repo, NAME, "feature")
    _age_all(repo, wt, 3 * DAY)
    _merge(repo, wt, ago=2 * DAY)
    assert _run(repo).removed == 1 and not wt.exists()


def test_an_old_worktree_merged_just_now_waits_a_day_from_the_merge(repo):
    wt = _add(repo, NAME, "feature")
    _age_all(repo, wt, 30 * DAY)
    _merge(repo, wt)
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()


@PRS_NOT_CLEAR
def test_an_open_pr_or_an_unreadable_list_leaves_the_ordinary_rule(repo, monkeypatch, prs):
    # With and without the record it stays, then goes, on the same nights.
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: prs)
    for recorded in (True, False):
        wt = _add(repo, NAME, f"feature{'' if recorded else '2'}")
        for days, left in ((2, False), (6, False), (8, True)):
            _merged_ago(repo, wt, days * DAY)
            if not recorded:
                worktree_reaper_store.forget_pr_terminal(wt)
                _age_all(repo, wt, days * DAY)
            report = _run(repo)
            assert (not wt.exists()) is left, (recorded, days, _reasons(report))


@PRS_NOT_CLEAR
def test_an_old_worktree_keeps_its_day_whatever_the_pr_list_says(repo, monkeypatch, prs):
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", lambda _: prs)
    wt = _add(repo, NAME, "feature")
    _age_all(repo, wt, 30 * DAY)
    _merge(repo, wt)
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()


@pytest.mark.parametrize("changed", ["ro/kept", "node_modules/pkg/index.js"])
def test_one_change_deep_inside_restarts_the_day(repo, changed):
    wt = _add(repo, NAME, "feature")
    (wt / changed).parent.mkdir(parents=True, exist_ok=True)
    (wt / changed).write_text("x\n")
    _merged_ago(repo, wt, 2 * DAY)
    os.utime(wt / changed)
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()


@pytest.mark.parametrize("name,reason", [("README", "dirty"), ("notes.md", "untracked")])
def test_unsaved_work_keeps_it_past_its_day(repo, name, reason):
    wt = _add(repo, NAME, "feature")
    (wt / name).write_text("mine\n")
    _merged_ago(repo, wt, 2 * DAY)
    assert _reasons(_run(repo)) == {NAME: reason}
    assert (wt / name).read_text() == "mine\n"


def test_a_running_program_keeps_it_past_its_day(repo):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    assert _reasons(_run(repo, FakeProbe({NAME: "in_use"}))) == {NAME: "in_use"} and wt.is_dir()


def test_a_commit_after_the_merge_returns_it_to_the_ordinary_rule(repo):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    (wt / "more").write_text("x")
    _git(wt, "add", "more")
    _git(wt, "commit", "-q", "-m", "more")
    _age_all(repo, wt, 2 * DAY)
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()
    assert worktree_reaper_store.pr_terminal_records() == {}


@pytest.mark.parametrize("damage", [{}, {"recorded_at": None}, {"recorded_at": "soon"}])
def test_a_damaged_record_leaves_the_ordinary_rule_until_the_next_merge(repo, damage):
    wt = _add(repo, NAME, "feature")
    _merged_ago(repo, wt, 2 * DAY)
    head = _git(wt, "rev-parse", "HEAD")
    worktree_reaper_store._write({str(wt): {"head": head, **damage}})
    assert _reasons(_run(repo)) == {NAME: "recent"} and wt.is_dir()
    _merge(repo, wt)
    assert str(wt) in worktree_reaper_store.pr_terminal_records()


@pytest.mark.parametrize("stamp", [None, "", "soon", "2027-01-02T08:00:00", 5])
def test_an_event_without_a_usable_merge_time_records_nothing(repo, stamp):
    wt = _add(repo, NAME, "feature")
    event = _merged(repo, "feature", _git(wt, "rev-parse", "HEAD"))
    event["pull_request"]["merged_at"] = stamp
    report = worktree_reaper_pr.record_merged_pr(event, policies=[_policy(repo)])
    assert _reasons(report) == {"feature": "payload_incomplete"}
    assert worktree_reaper_store.pr_terminal_records() == {}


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


def test_inside_its_day_it_costs_no_status_github_or_process_read(repo, monkeypatch):
    def _unexpected(*_args, **_kwargs):
        raise AssertionError("read before the day was up")

    monkeypatch.setattr(worktree_reaper_checks, "status_skip_reason", _unexpected)
    monkeypatch.setattr(worktree_reaper_checks, "open_pr_branches", _unexpected)
    monkeypatch.setattr(FakeProbe, "skip_reason", _unexpected)
    wt = _add(repo, NAME, "feature")
    _merge(repo, wt)
    assert _reasons(_run(repo)) == {NAME: "recent"}
