from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from tools.git_branch_options import (  # noqa: E402
    MUTATING_OPTIONS,
    branch_mutates,
    resolve_long_option,
)

# The shortest spelling git 2.53.1 itself accepts for each option, found by
# running git on every prefix, not by asking the code under test.
SHORTEST_GIT_ACCEPTS = {
    "--copy": "--cop",
    "--create-reflog": "--cr",
    "--delete": "--d",
    "--edit-description": "--e",
    "--force": "--forc",
    "--move": "--mo",
    "--no-track": "--no-t",
    "--recurse-submodules": "--rec",
    "--set-upstream": "--set-upstream",
    "--set-upstream-to": "--set-upstream-",
    "--track": "--t",
    "--unset-upstream": "--u",
}

ABBREVIATIONS = [
    (option, option[:length])
    for option, shortest in SHORTEST_GIT_ACCEPTS.items()
    for length in range(len(shortest), len(option) + 1)
]


def test_the_table_covers_every_mutating_option() -> None:
    assert set(SHORTEST_GIT_ACCEPTS) == MUTATING_OPTIONS


@pytest.mark.parametrize("option,prefix", ABBREVIATIONS)
def test_abbreviated_mutating_option_is_a_mutation(
    option: str,
    prefix: str,
) -> None:
    assert resolve_long_option(prefix) == option
    assert branch_mutates([prefix]) is True
    assert branch_mutates([f"{prefix}=main"]) is True


@pytest.mark.parametrize("option,shortest", SHORTEST_GIT_ACCEPTS.items())
def test_a_shorter_spelling_is_not_that_option(option: str, shortest: str) -> None:
    assert resolve_long_option(shortest[:-1]) != option


@pytest.mark.parametrize(
    "args",
    [
        ["--set-up=main"],
        ["--wi", "main"],
        ["--no"],
        ["--bogus"],
        ["-x"],
    ],
)
def test_option_git_rejects_is_a_mutation(args: list[str]) -> None:
    assert branch_mutates(args) is True


# (arguments, whether git changes the repository). Each row is run against the
# installed git below, so a wrong expectation fails instead of being believed.
GIT_COMMANDS = [
    ([], False),
    (["-a"], False),
    (["-r"], False),
    (["-vv"], False),
    (["--"], False),
    (["--end-of-options"], False),
    (["--list"], False),
    (["--li", "new"], False),
    (["--show-cur"], False),
    (["--cont", "main"], False),
    (["--no-mer", "main"], False),
    (["--merged", "main", "old"], False),
    (["--points-at", "main", "old"], False),
    (["--format", "%(refname)"], False),
    (["--sort", "refname"], False),
    (["--sort", "refname", "--list", "new"], False),
    (["--list", "--sort", "--", "new"], False),
    (["--list", "--no-show-current", "new"], False),
    (["-h"], False),
    (["-a", "new"], False),
    (["new"], True),
    (["-v", "new"], True),
    (["--", "new"], True),
    (["--end-of-options", "new"], True),
    (["--sort", "refname", "new"], True),
    (["--sort=refname", "new"], True),
    (["--format=x", "new"], True),
    (["new", "--format", "--list"], True),
    (["--list", "--no-list", "new"], True),
    (["--points-at", "main", "--no-points-at", "new"], True),
    (["--show-current", "--no-show-current", "new"], True),
    (["--sort", "--", "-D", "old"], True),
    (["--list", "--format", "--end-of-options", "--no-list", "new"], True),
    (["-D", "old"], True),
    (["-m", "old", "new"], True),
    (["-a", "-m", "old", "new"], True),
    (["-r", "-M", "old", "new"], True),
    (["-c", "old", "new"], True),
    (["--unset-up", "old"], True),
]


@pytest.fixture
def repository(tmp_path: Path):
    """A throwaway repository, and a way to run git in it and see what changed."""
    env = {
        "PATH": os.environ["PATH"], "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_PAGER": "cat",
        "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com",
        "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.com",
    }

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=tmp_path, env=env, capture_output=True,
            text=True, timeout=20, stdin=subprocess.DEVNULL,
        )

    for args in (
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "first"],
        ["branch", "old"],
        ["branch", "--set-upstream-to=main", "old"],
    ):
        done = git(*args)
        assert done.returncode == 0, done.stderr

    def state() -> tuple[str, str, str]:
        return (
            git("for-each-ref").stdout,
            git("symbolic-ref", "HEAD").stdout,
            (tmp_path / ".git" / "config").read_text(),
        )

    return git, state


@pytest.mark.parametrize("args,changes", GIT_COMMANDS)
def test_the_reading_matches_what_git_does(
    repository,
    args: list[str],
    changes: bool,
) -> None:
    git, state = repository
    before = state()
    git("branch", *args)
    assert (state() != before) is changes
    assert branch_mutates(args) is changes


def test_asking_for_help_is_not_a_mutation() -> None:
    # Not run above: git opens a manual page, which a test host may not have.
    assert branch_mutates(["--help"]) is False
