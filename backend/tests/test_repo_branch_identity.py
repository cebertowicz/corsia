# Exact local branch identity (#1000): the branch a checkout is on, and whether
# a saved pin still matches it, read from real Git in a temporary repository.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from infra.git_state_cache import clear_git_state_cache
from infra.project_repo_policy import current_repo_branch


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Isolate the global/system config so the key and the answers are
    # deterministic on any host.
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    path = (tmp_path / "repo").resolve()
    subprocess.run(
        ["git", "-c", "init.defaultRefFormat=files", "init", "-b", "main", str(path)],
        check=True, capture_output=True, text=True,
    )
    _git(path, "commit", "--allow-empty", "-m", "init")
    clear_git_state_cache()
    return path


def _runner(repo: Path):
    # The ``run`` a reader hands over: one Git command in the repository.
    def run(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, timeout=5,
        )

    return run


def _match(pinned: str, actual: str, repo: Path) -> bool:
    from infra.repo_branch_identity import pinned_branch_matches

    return pinned_branch_matches(pinned, actual, _runner(repo))


def _coalesce_error(repo: Path, pin: str) -> str | None:
    from infra.project_repo_policy import coalesce_repo_policies, RepoPolicy

    effective = coalesce_repo_policies(
        [RepoPolicy("p1", "app", repo.resolve(), pin, False)]
    )
    assert len(effective) == 1
    return effective[0].enforcement_error


def _upstream_ahead(tmp_path: Path, repo: Path) -> str:
    # Put one commit on a bare remote ahead of the checkout, and name it.
    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(remote)],
        check=True, capture_output=True, text=True,
    )
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")
    producer = tmp_path / "producer"
    subprocess.run(
        ["git", "clone", str(remote), str(producer)],
        check=True, capture_output=True, text=True,
    )
    (producer / "remote.txt").write_text("remote\n", encoding="utf-8")
    _git(producer, "add", "remote.txt")
    _git(producer, "commit", "-m", "remote")
    _git(producer, "push", "origin", "main")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=producer,
        check=True, capture_output=True, text=True,
    )
    return head.stdout.strip()


def _runner_recording(calls: list[list[str]]):
    # The runner the fast-forward uses, recording every command it runs.
    def runner(repo_path, args, operation, timeout):
        calls.append(list(args))
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=str(repo_path), capture_output=True, text=True, timeout=timeout,
        )

    return runner


def _fast_forward(repo: Path, pinned: str):
    from infra.project_repo_policy import RepoPolicy, fast_forward_repo

    policy = RepoPolicy("p1", "app", repo, pinned, True)
    calls: list[list[str]] = []
    result = fast_forward_repo(
        policy, runner=_runner_recording(calls),
        policy_loader=lambda: [policy], timeout=20,
    )
    return result, calls


# Case 1: a plain checkout, with nothing else named "main".
def test_plain_branch_reads_its_name(repo: Path) -> None:
    assert current_repo_branch(repo) == "main"
    assert _match("main", "main", repo) is True


# Case 2: a tag named "main" shadows the short form, so only the full ref is exact.
def test_tag_named_like_the_branch_reads_the_branch(repo: Path) -> None:
    _git(repo, "tag", "main")
    assert current_repo_branch(repo) == "main"
    assert _match("main", "main", repo) is True


# Case 3: a pin the old shortened read saved still names the same branch.
def test_pin_saved_by_the_shortened_read_matches(repo: Path) -> None:
    _git(repo, "tag", "main")
    assert current_repo_branch(repo) == "main"
    assert _match("heads/main", "main", repo) is True


# Case 4: a branch literally named "heads/main" is a real branch, not a prefix.
def test_a_real_branch_named_heads_main_blocks_the_short_pin_rule(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    assert current_repo_branch(repo) == "main"
    assert _match("heads/main", "main", repo) is False


# Case 5: the checkout really is on the branch named "heads/main".
def test_checkout_on_the_branch_named_heads_main(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "checkout", "heads/main")
    assert current_repo_branch(repo) == "heads/main"
    assert _match("heads/main", "heads/main", repo) is True


# Case 6: "main" is a different branch, so the pin does not match.
def test_pin_main_does_not_match_the_heads_main_checkout(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "checkout", "heads/main")
    assert current_repo_branch(repo) == "heads/main"
    assert _match("main", "heads/main", repo) is False


# Case 7: a tag and a real "heads/main" branch together leave nothing to match on.
def test_tag_beside_a_real_slashed_branch_does_not_match(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "tag", "main")
    assert current_repo_branch(repo) == "main"
    assert _match("heads/main", "main", repo) is False


# Case 8: no tag and no such branch left, the shortened name is no longer Git's answer.
def test_deleted_slashed_branch_without_a_tag_does_not_match(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "branch", "-D", "heads/main")
    assert current_repo_branch(repo) == "main"
    assert _match("heads/main", "main", repo) is False


# Case 9: the tag still makes Git shorten, so an old pin still names this branch.
def test_deleted_slashed_branch_with_a_tag_matches(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    _git(repo, "branch", "-D", "heads/main")
    _git(repo, "tag", "main")
    assert current_repo_branch(repo) == "main"
    assert _match("heads/main", "main", repo) is True


def test_detached_head_is_not_on_a_local_branch(repo: Path) -> None:
    _git(repo, "checkout", "--detach")
    with pytest.raises(ValueError, match="repository must be on a local branch"):
        current_repo_branch(repo)


# Case 2 through coalesce: the exact branch is accepted as pinned.
def test_coalesce_accepts_the_exact_branch_when_a_tag_shadows_it(repo: Path) -> None:
    _git(repo, "tag", "main")
    assert _coalesce_error(repo, "main") is None


# Case 3 through coalesce: a pin the old shortened read saved is still honoured.
def test_coalesce_accepts_a_pin_saved_by_the_shortened_read(repo: Path) -> None:
    _git(repo, "tag", "main")
    assert _coalesce_error(repo, "heads/main") is None


# Case 4 through coalesce: a real branch of that name is a difference, not a match.
def test_coalesce_reports_a_real_branch_named_heads_main(repo: Path) -> None:
    _git(repo, "branch", "heads/main")
    error = _coalesce_error(repo, "heads/main")
    assert error is not None
    assert "differs from pinned" in error


# The controlled fast-forward reads its branch through the same exact identity.
def test_fast_forward_with_a_tag_named_like_the_pinned_branch(
    tmp_path: Path, repo: Path
) -> None:
    upstream = _upstream_ahead(tmp_path, repo)
    _git(repo, "tag", "main")
    result, _calls = _fast_forward(repo, "main")
    assert result.branch == "main"
    assert result.upstream == "origin/main"
    assert result.current_oid == upstream
    assert result.updated is True


def test_fast_forward_accepts_a_saved_short_form_pin(
    tmp_path: Path, repo: Path
) -> None:
    upstream = _upstream_ahead(tmp_path, repo)
    _git(repo, "tag", "main")
    result, calls = _fast_forward(repo, "heads/main")
    assert result.branch == "main"
    assert result.upstream == "origin/main"
    assert result.current_oid == upstream
    assert result.updated is True
    assert ["config", "--local", "--includes", "--get-all",
            "branch.main.remote"] in calls
    assert ["show-ref", "--verify", "--quiet",
            "refs/heads/heads/main"] in calls


def test_fast_forward_refuses_a_short_form_pin_without_the_tag(
    tmp_path: Path, repo: Path
) -> None:
    _upstream_ahead(tmp_path, repo)
    from infra.project_repo_policy import RepoPolicy, fast_forward_repo

    policy = RepoPolicy("p1", "app", repo, "heads/main", True)
    calls: list[list[str]] = []
    with pytest.raises(ValueError) as raised:
        fast_forward_repo(
            policy, runner=_runner_recording(calls),
            policy_loader=lambda: [policy], timeout=20,
        )
    assert str(raised.value) == "pinned branch 'heads/main' does not match 'main'"
    assert not [args for args in calls if args[0] == "fetch"]


# The staleness probe reads its branch the same exact way.
def test_staleness_probe_names_the_exact_branch_when_a_tag_shadows_it(
    tmp_path: Path,
) -> None:
    import core.repo_staleness_notice as staleness
    from tests.test_repo_staleness_notice import _git as staleness_git
    from tests.test_repo_staleness_notice import _push_extra_commit, _repo_pair

    remote, local = _repo_pair(tmp_path)
    staleness_git(["tag", "main"], cwd=local)
    _push_extra_commit(remote, tmp_path, "main", "other")

    probe = staleness._probe(local)

    assert probe is not None
    assert probe.branch == "main"
    assert probe.behind is True


def test_staleness_probe_ignores_a_remote_branch_that_ends_with_the_name(
    tmp_path: Path,
) -> None:
    import core.repo_staleness_notice as staleness
    from tests.test_repo_staleness_notice import _git as staleness_git
    from tests.test_repo_staleness_notice import _push_extra_commit, _repo_pair

    remote, local = _repo_pair(tmp_path)
    staleness_git(["push", "-q", "origin", "main:refs/heads/other/main"], cwd=local)
    _push_extra_commit(remote, tmp_path, "main", "other")

    probe = staleness._probe(local)

    assert probe is not None
    assert probe.branch == "main"
    assert probe.behind is True
