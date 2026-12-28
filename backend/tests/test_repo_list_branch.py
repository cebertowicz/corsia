"""The branch a project's repository list shows when a checkout's ``.git`` is a file."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from api.project_scaffolding import list_source_repos

_GIT = (
    "git", "-c", "init.defaultRefFormat=files", "-c", "protocol.file.allow=always",
    "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
)


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        [*_GIT, "-C", str(folder), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "project" / "source"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A plain repository with one commit, outside the project."""
    folder = tmp_path / "plain"
    folder.mkdir()
    _git(folder, "init", "-b", "main")
    _git(folder, "commit", "--allow-empty", "-m", "first")
    return folder


def _listed(source: Path) -> dict[str, dict]:
    return {row["name"]: row["git"] for row in list_source_repos(source.parent)}


def test_a_linked_worktree_shows_its_own_branch(source: Path, repo: Path) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-b", "feature/one", str(worktree))
    (source / "plain").symlink_to(repo)
    (source / "worktree").symlink_to(worktree)

    assert _listed(source) == {
        "plain": {"is_repo": True, "branch": "main"},
        "worktree": {"is_repo": True, "branch": "feature/one"},
    }


def test_a_submodule_shows_its_own_branch(source: Path, repo: Path) -> None:
    outer = repo.parent / "outer"
    outer.mkdir()
    _git(outer, "init", "-b", "main")
    _git(outer, "submodule", "add", str(repo), "inner")
    _git(outer / "inner", "switch", "-c", "inner-work")
    assert (outer / "inner" / ".git").read_text(encoding="utf-8").startswith("gitdir: ../")
    (source / "inner").symlink_to(outer / "inner")

    assert _listed(source) == {"inner": {"is_repo": True, "branch": "inner-work"}}


def test_a_detached_worktree_shows_what_a_detached_plain_repository_shows(source: Path, repo: Path) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "--detach", str(worktree))
    _git(repo, "switch", "--detach")
    (source / "plain").symlink_to(repo)
    (source / "worktree").symlink_to(worktree)

    listed = _listed(source)

    assert listed["worktree"] == listed["plain"] == {"is_repo": True, "branch": _git(repo, "rev-parse", "HEAD")[:8]}


@pytest.mark.parametrize("marker", [
    b"gitdir: loop\n", b"gitdir: gone\n", b"gitdir:\n", b"nothing git writes\n", b"\xff\xfe\n",
])
def test_a_pointer_that_leads_nowhere_shows_no_branch_and_keeps_the_list(
    source: Path, repo: Path, marker: bytes,
) -> None:
    broken = source / "broken"
    broken.mkdir()
    (broken / "loop").symlink_to("loop")
    (broken / ".git").write_bytes(marker)
    (source / "plain").symlink_to(repo)

    assert _listed(source) == {
        "broken": {"is_repo": True, "branch": None},
        "plain": {"is_repo": True, "branch": "main"},
    }


def test_a_head_that_is_not_text_shows_no_branch_and_keeps_the_list(source: Path, repo: Path) -> None:
    odd = source / "odd" / ".git"
    odd.mkdir(parents=True)
    (odd / "HEAD").write_bytes(b"\xff\xfe\n")
    (source / "plain").symlink_to(repo)

    assert _listed(source) == {
        "odd": {"is_repo": True, "branch": None},
        "plain": {"is_repo": True, "branch": "main"},
    }


def test_a_reftable_repository_and_its_worktree_show_no_branch(source: Path, repo: Path) -> None:
    worktree = repo.parent / "worktree"
    _git(repo, "worktree", "add", "-b", "feature/one", str(worktree))
    # What Git writes in both files with reftable storage. Written here because Git before 2.45 has no reftable.
    for head in (repo / ".git" / "HEAD", repo / ".git" / "worktrees" / "worktree" / "HEAD"):
        head.write_text("ref: refs/heads/.invalid\n", encoding="utf-8")
    (source / "plain").symlink_to(repo)
    (source / "worktree").symlink_to(worktree)

    assert _listed(source) == {
        "plain": {"is_repo": True, "branch": None},
        "worktree": {"is_repo": True, "branch": None},
    }
