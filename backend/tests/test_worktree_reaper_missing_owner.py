"""Nightly removal of worktrees whose full owner ID is no longer in the database."""

from pathlib import Path

from infra import worktree_reaper, worktree_reaper_checks
from tests.test_worktree_reaper import (  # noqa: F401
    DAY, FakeProbe, _add, _admin, _age_all, _git, _reasons, _run, isolated, repo,
)
from tests.test_worktree_reaper_gone_owner import _unfinished

MISSING = "aaaaaaaa-1111-2222-3333-444455556666"


def test_missing_full_id_is_salvaged_after_one_day(repo):
    wt = _unfinished(repo, f"{MISSING}-task")
    _age_all(repo, wt, 2 * DAY)
    report = _run(repo)
    assert report.removed == 1 and not wt.exists()
    assert len(report.salvaged) == 1
    saved = Path(report.salvaged[0].destination)
    assert b"never committed" in (saved / "changes.patch").read_bytes()
    assert (saved / "files" / "scratch.txt").read_text() == "untracked\n"


def test_missing_full_id_with_recent_activity_is_kept(repo):
    wt = _unfinished(repo, f"{MISSING}-task")
    _age_all(repo, wt, DAY / 2)
    assert _run(repo).removed == 0 and wt.exists()


def test_missing_short_id_is_not_assumed_gone(repo):
    wt = _unfinished(repo, "aaaaaaaa-task")
    _age_all(repo, wt, 2 * DAY)
    assert _run(repo).removed == 0 and wt.exists()


def test_ambiguous_prefix_with_only_purged_owners_keeps_discard_path(repo, monkeypatch):
    discard = worktree_reaper_checks.RemovalVerdict.DISCARD
    monkeypatch.setattr(worktree_reaper_checks, "_load_thread_lifecycles", lambda: {
        MISSING: discard, "aaaaaaaa-2222-2222-3333-444455556666": discard,
    })
    wt = _unfinished(repo, "aaaaaaaa-task")
    _age_all(repo, wt, 2 * DAY)
    report = _run(repo)
    assert report.discarded == [wt.name] and not wt.exists()


def test_missing_owner_with_active_turn_is_kept(repo, monkeypatch):
    wt = _unfinished(repo, f"{MISSING}-task")
    _age_all(repo, wt, 2 * DAY)
    monkeypatch.setattr(worktree_reaper_checks, "_load_active_threads", lambda: {MISSING})
    assert _reasons(_run(repo)) == {f"{MISSING}-task": "thread_active"}
    assert wt.exists()


def test_missing_owner_with_open_process_is_kept(repo):
    wt = _unfinished(repo, f"{MISSING}-task")
    _age_all(repo, wt, 2 * DAY)
    assert _reasons(_run(repo, FakeProbe({wt.name: "in_use"}))) == {wt.name: "in_use"}
    assert wt.exists()


def test_worktree_config_cannot_execute_a_filter(repo):
    (repo / ".gitattributes").write_text("README filter=probe\n")
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-qm", "attributes")
    wt = _unfinished(repo, f"{MISSING}-task")
    _git(repo, "config", "extensions.worktreeConfig", "true")
    marker = repo.parent / "filter-ran"
    (_admin(wt) / "config.worktree").write_text(f'[filter "probe"]\n clean = touch {marker}; cat\n')
    _age_all(repo, wt, 2 * DAY)
    report = _run(repo)
    assert not marker.exists()
    assert _reasons(report) == {wt.name: "worktree_config"}
    assert wt.exists()


def test_archived_worker_orphan_without_git_keeps_existing_removal(repo, monkeypatch):
    monkeypatch.setattr(worktree_reaper_checks, "_load_thread_lifecycles", lambda: {
        MISSING: worktree_reaper_checks.RemovalVerdict.SALVAGE,
    })
    wt = repo / ".worktrees" / f"{MISSING}-task"
    wt.mkdir(parents=True)
    (wt / "work.txt").write_text("work")
    from tests.test_worktree_reaper import _age_tree
    _age_tree(wt, 8 * DAY)
    report = _run(repo)
    assert not wt.exists() and report.orphan_removed == 1


def test_budget_reason_is_recorded_when_candidates_are_not_reached(repo):
    wt = _add(repo, "budgeted")
    _age_all(repo, wt, 2 * DAY)
    for budget, reason in (
        (worktree_reaper.RunBudget(removals_left=0), "removals"),
        (worktree_reaper.RunBudget(deadline=0), "deadline"),
    ):
        report = _run(repo, budget=budget)
        assert report.budget_reason == reason
        assert _reasons(report) == {"budgeted": "cap_reached"}
        assert wt.exists()


def test_warning_includes_counts_elapsed_and_budget(monkeypatch, isolated):
    messages = []
    monkeypatch.setattr(worktree_reaper.logger, "warning", lambda message, *args: messages.append(message.format(*args)))
    report = worktree_reaper.RepoReport(repo="repo", trigger="idle", removed=3, orphan_removed=2,
                                        elapsed=12.34, budget_reason="deadline")
    worktree_reaper.emit_report(report)
    assert "removed=3 orphan_removed=2 elapsed=12.3 budget=deadline" in messages[0]
