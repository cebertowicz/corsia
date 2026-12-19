# Exact local branch identity (#1000): a checkout's branch is the name after
# refs/heads/, never Git's shortened form, and a saved pin compares to it exactly.

from __future__ import annotations

import subprocess
from collections.abc import Callable

_REF_PREFIX = "refs/heads/"

_GitRun = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
_GitLines = Callable[[list[str]], list[str]]


def branch_from_head_ref(ref: str) -> str:
    """Return the branch a full ``refs/heads/<name>`` ref names."""
    if not ref.startswith(_REF_PREFIX) or len(ref) == len(_REF_PREFIX):
        raise ValueError("repository must be on a local branch")
    return ref[len(_REF_PREFIX):]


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


def short_form_pin_branch(pinned: str, branch: str, lines: _GitLines) -> str | None:
    """Return ``branch`` when ``pinned`` is that branch saved in Git's short form, else None.

    Before #1000 a repository linked while a tag shared its branch's name saved the pin
    as ``heads/<branch>``. A pin is one of those only while it is ``heads/`` plus the
    checkout's branch, no branch is literally named the pin, and Git still shortens
    HEAD to the pin.
    """
    if pinned != f"heads/{branch}":
        return None
    ref = f"refs/heads/{pinned}"
    if ref in lines(["for-each-ref", "--format=%(refname)", ref]):
        return None
    if lines(["symbolic-ref", "--quiet", "--short", "HEAD"]) != [pinned]:
        return None
    return branch
