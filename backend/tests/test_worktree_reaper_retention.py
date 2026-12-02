"""Saved-copy expiry through the nightly reaper, using disposable Git repositories."""

from datetime import datetime
from pathlib import Path
import subprocess

import pytest

from infra import repo_flock, worktree_reaper, worktree_reaper_expiry
from infra.project_repo_policy import RepoPolicy
from infra.worktree_reaper_salvage import salvage_worktree


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "commit", "--allow-empty", "-qm", "initial")
    monkeypatch.setattr(repo_flock, "_lock_dir", lambda: tmp_path / "locks")
    monkeypatch.setattr(worktree_reaper, "pr_terminal_heads", lambda: {})
    return path


def pin(repo, day, name="saved"):
    ref = f"refs/corsia-salvage/{day}/{name}"
    git(repo, "update-ref", ref, git(repo, "rev-parse", "HEAD"))
    return ref


def refs(repo):
    return git(repo, "for-each-ref", "--format=%(refname)", "refs/corsia-salvage/").splitlines()


def test_expiry_removes_copy_and_pin_written_by_salvage(repo, tmp_path):
    worktree = tmp_path / "worktree"
    git(repo, "worktree", "add", "--detach", str(worktree))
    admin = Path(git(worktree, "rev-parse", "--absolute-git-dir"))
    (worktree / "notes").write_text("saved work")
    copied = salvage_worktree(repo, worktree, admin, "saved", datetime(2026, 11, 30).timestamp(), worktree)
    assert (copied / "files" / "notes").read_text() == "saved work"
    assert len(refs(repo)) == 1
    assert worktree_reaper_expiry.expire_salvage(repo, datetime(2026, 12, 3).timestamp()) == (1, 1)
    assert not copied.exists() and not refs(repo)


def test_nightly_removes_expired_copies_and_pins_only(repo, monkeypatch):
    root = repo.parent / "repo-salvage"
    for day in ("2026-12-01", "2026-12-02", "2026-12-01-old-history"):
        (root / day / "saved").mkdir(parents=True)
        (root / day / "saved" / "changes.patch").write_text("saved work")
    expired = pin(repo, "2026-12-01")
    recent = pin(repo, "2026-12-02")
    odd = pin(repo, "2026-12-01-old-history")
    orphan = pin(repo, "2026-11-30")
    monkeypatch.setattr(worktree_reaper.time, "time", lambda: datetime(2026, 12, 3, 23, 59).timestamp())
    report = worktree_reaper.reap(
        RepoPolicy(project_id="p", repo_name="repo", path=repo, pinned_branch=None,
                   protect_base_checkout=False), mode="idle",
    )
    assert not (root / "2026-12-01").exists()
    assert (root / "2026-12-02/saved/changes.patch").read_text() == "saved work"
    assert (root / "2026-12-01-old-history").is_dir()
    assert set(refs(repo)) == {recent, odd}
    assert expired not in refs(repo) and orphan not in refs(repo)
    assert (report.salvage_folders_removed, report.salvage_pins_removed) == (1, 2)
    events = []
    monkeypatch.setattr(worktree_reaper, "emit_product_event", lambda *args, **kwargs: events.append(kwargs["properties"]))
    worktree_reaper.emit_report(report)
    assert (events[0]["salvage_folders_removed"], events[0]["salvage_pins_removed"]) == (1, 2)


@pytest.mark.parametrize("raises", [False, True])
def test_folder_failure_keeps_pins_but_other_days_continue(repo, monkeypatch, raises):
    root = repo.parent / "repo-salvage"
    for day in ("2026-11-29", "2026-11-30"):
        (root / day).mkdir(parents=True)
        pin(repo, day)
    delete = worktree_reaper_expiry.delete_tree
    def delete_or_fail(path):
        if path.name != "2026-11-29":
            return delete(path)
        if raises:
            raise OSError("delete refused")
        return False
    monkeypatch.setattr(worktree_reaper_expiry, "delete_tree", delete_or_fail)
    folders, pins = worktree_reaper_expiry.expire_salvage(repo, datetime(2026, 12, 3).timestamp())
    assert (folders, pins) == (1, 1)
    assert refs(repo) == ["refs/corsia-salvage/2026-11-29/saved"]


def test_pin_failure_is_recovered_after_folder_is_gone(repo, monkeypatch):
    root = repo.parent / "repo-salvage" / "2026-11-30"
    root.mkdir(parents=True)
    ref = pin(repo, "2026-11-30")
    original = worktree_reaper_expiry.git
    def fail_delete(cwd, args, **kwargs):
        if args[0] == "update-ref":
            raise worktree_reaper_expiry.ReaperGitError("ref refused")
        return original(cwd, args, **kwargs)
    monkeypatch.setattr(worktree_reaper_expiry, "git", fail_delete)
    assert worktree_reaper_expiry.expire_salvage(repo, datetime(2026, 12, 3).timestamp()) == (1, 0)
    assert not root.exists() and refs(repo) == [ref]
    monkeypatch.setattr(worktree_reaper_expiry, "git", original)
    assert worktree_reaper_expiry.expire_salvage(repo, datetime(2026, 12, 3).timestamp()) == (0, 1)
    assert not refs(repo)


def test_busy_repo_lock_does_not_block_folder_expiry(repo):
    folder = repo.parent / "repo-salvage" / "2026-11-30"
    folder.mkdir(parents=True)
    ref = pin(repo, "2026-11-30")
    now = datetime(2026, 12, 3).timestamp()
    with repo_flock.repo_lock(repo):
        assert worktree_reaper_expiry.expire_salvage(repo, now) == (1, 0)
        assert not folder.exists()
        assert refs(repo) == [ref]
    assert worktree_reaper_expiry.expire_salvage(repo, now) == (0, 1)
    assert not refs(repo)


def test_symlinked_day_keeps_target_and_pin(repo, tmp_path):
    root = repo.parent / "repo-salvage"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "work").write_text("preserve")
    (root / "2026-11-30").symlink_to(outside, target_is_directory=True)
    ref = pin(repo, "2026-11-30")
    assert worktree_reaper_expiry.expire_salvage(repo, datetime(2026, 12, 3).timestamp()) == (0, 0)
    assert (outside / "work").read_text() == "preserve" and refs(repo) == [ref]
