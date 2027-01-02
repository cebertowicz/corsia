"""Removal of worktrees whose full owner ID is no longer in the database."""


import pytest

from infra import worktree_reaper, worktree_reaper_checks
from tests.test_worktree_reaper import (  # noqa: F401
    DAY, FakeProbe, _add, _admin, _age_all, _git, _policy, _reasons, _run, isolated, repo,
)
from tests.test_worktree_reaper_gone_owner import _unfinished

MISSING = "aaaaaaaa-1111-2222-3333-444455556666"


@pytest.mark.parametrize("mode", ["idle", "pr_terminal"])
def test_missing_full_id_is_removed_after_one_day(repo, mode):
    wt = _unfinished(repo, f"{MISSING}-task")
    _age_all(repo, wt, 2 * DAY)
    report = worktree_reaper.reap(_policy(repo), mode=mode, probe=FakeProbe())
    assert report.removed == 1 and not wt.exists()
    assert not (repo.parent / f"{repo.name}-salvage").exists()
    assert _git(repo, "for-each-ref", "refs/corsia-salvage/").strip() == ""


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


def test_missing_owner_clean_tree_takes_clean_removal(repo):
    wt = _add(repo, f"{MISSING}-task")
    _age_all(repo, wt, 2 * DAY)
    report = _run(repo)
    assert report.removed == 1 and not wt.exists()


def test_ambiguous_archived_owners_are_removed_in_nightly_pass(repo, monkeypatch):
    dirty = worktree_reaper_checks.RemovalVerdict.DIRTY
    monkeypatch.setattr(worktree_reaper_checks, "_load_thread_lifecycles", lambda: {
        MISSING: dirty, "aaaaaaaa-2222-2222-3333-444455556666": dirty,
    })
    wt = _unfinished(repo, "aaaaaaaa-task")
    _age_all(repo, wt, 2 * DAY)
    report = _run(repo)
    assert report.removed == 1 and not wt.exists()
    assert not (repo.parent / f"{repo.name}-salvage").exists()


def test_archived_owner_with_submodule_has_dirty_verdict_in_nightly_pass(repo, monkeypatch):
    dirty = worktree_reaper_checks.RemovalVerdict.DIRTY
    monkeypatch.setattr(worktree_reaper_checks, "_load_thread_lifecycles", lambda: {MISSING: dirty})
    wt = _add(repo, f"{MISSING}-task")
    sha = _git(wt, "rev-parse", "HEAD")
    _git(wt, "update-index", "--add", "--cacheinfo", f"160000,{sha},module")
    _age_all(repo, wt, 2 * DAY)
    verdicts = []
    original = worktree_reaper.candidate_verdict

    def capture(*args, **kwargs):
        verdicts.append(original(*args, **kwargs))
        return "captured"

    monkeypatch.setattr(worktree_reaper, "candidate_verdict", capture)
    _run(repo)
    assert verdicts == [dirty]


def test_archived_owners_dirty_worktree_with_submodule_is_removed_like_the_rest(repo, monkeypatch):
    # Before the copy step was removed, a submodule kept such a tree only because the
    # copy refused it; eligibility is unchanged, so it now goes like any dirty tree.
    dirty = worktree_reaper_checks.RemovalVerdict.DIRTY
    monkeypatch.setattr(worktree_reaper_checks, "_load_thread_lifecycles", lambda: {MISSING: dirty})
    wt = _unfinished(repo, f"{MISSING}-task")
    sha = _git(wt, "rev-parse", "HEAD")
    _git(wt, "update-index", "--add", "--cacheinfo", f"160000,{sha},module")
    _age_all(repo, wt, 2 * DAY)

    report = _run(repo)

    assert report.removed == 1 and not wt.exists()
    assert report.removed_with_work == [wt.name]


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
        MISSING: worktree_reaper_checks.RemovalVerdict.DIRTY,
    })
    wt = repo / ".worktrees" / f"{MISSING}-task"
    wt.mkdir(parents=True)
    (wt / "work.txt").write_text("work")
    from tests.test_worktree_reaper import _age_tree
    _age_tree(wt, 8 * DAY)
    report = _run(repo)
    assert not wt.exists() and report.orphan_removed == 1
    assert not (repo.parent / f"{repo.name}-salvage").exists()
    assert _git(repo, "for-each-ref", "refs/corsia-salvage/").strip() == ""


def test_warning_includes_counts_and_elapsed(monkeypatch, isolated):
    messages = []
    monkeypatch.setattr(worktree_reaper.logger, "warning", lambda message, *args: messages.append(message.format(*args)))
    report = worktree_reaper.RepoReport(repo="repo", trigger="idle", scanned=60, removed=3,
                                        orphan_removed=2, elapsed=12.34)
    worktree_reaper.emit_report(report)
    assert "removed=3 orphan_removed=2 elapsed=12.3" in messages[0]
