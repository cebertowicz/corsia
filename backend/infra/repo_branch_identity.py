# Exact local branch identity (#1000): a checkout's branch is the name after
# refs/heads/, never Git's shortened form, and a saved pin is matched to it.

from __future__ import annotations

import subprocess
from collections.abc import Callable

_REF_PREFIX = "refs/heads/"

_GitRun = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def branch_from_head_ref(ref: str) -> str:
    """Return the branch a full ``refs/heads/<name>`` ref names."""
    if not ref.startswith(_REF_PREFIX) or len(ref) == len(_REF_PREFIX):
        raise ValueError("repository must be on a local branch")
    return ref[len(_REF_PREFIX):]


def pinned_branch_matches(pinned: str, actual: str, run: _GitRun) -> bool:
    """Return whether a saved pin still names ``actual``, reading short pins once."""
    if pinned == actual:
        return True
    if pinned != f"heads/{actual}":
        return False
    try:
        absent = run(["show-ref", "--verify", "--quiet", f"refs/heads/{pinned}"])
        if absent.returncode != 1:
            return False
        shortened = run(["symbolic-ref", "--quiet", "--short", "HEAD"])
    except (ValueError, OSError, TimeoutError, subprocess.SubprocessError):
        return False
    return shortened.returncode == 0 and shortened.stdout.strip() == pinned


def read_current_branch(run: _GitRun) -> str:
    """Return the checkout's exact local branch, or raise when HEAD names none."""
    result = run(["symbolic-ref", "--quiet", "HEAD"])
    ref = result.stdout.strip()
    if result.returncode != 0 or not ref:
        detail = (result.stderr or result.stdout).strip()[:160]
        raise ValueError(
            "repository must be on a local branch"
            + (f": {detail}" if detail else "")
        )
    return branch_from_head_ref(ref)


def require_pinned_branch(pinned: str | None, actual: str, run: _GitRun) -> None:
    """Raise when a saved pin does not name the checkout's branch."""
    if pinned is not None and not pinned_branch_matches(pinned, actual, run):
        raise ValueError(f"pinned branch {pinned!r} does not match {actual!r}")
