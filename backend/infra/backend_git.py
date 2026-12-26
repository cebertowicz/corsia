"""The one fixed set of Git options every backend Git runner shares.

These options stop Git running hooks, a filesystem monitor, the ext transport or
submodule recursion that a repository's own config names. Other
repository-named programs are out of scope for this layer.

The last option stops Git starting its automatic maintenance after a fetch, merge
or commit. Git runs the first maintenance steps before it detaches, so they count
against the caller's time limit; on a clone past ``gc.auto`` with many linked
worktrees they outlast it, and a command that had finished is reported as failed
(#4611).
"""

from __future__ import annotations

GIT_CONFIG_ARGS = (
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.fsmonitor=false",
    "-c", "protocol.ext.allow=never",
    "-c", "submodule.recurse=false",
    "-c", "maintenance.auto=false",
)


def git_argv(*args: str) -> list[str]:
    """Return ``git`` with the shared options, followed by ``args``."""
    return ["git", *GIT_CONFIG_ARGS, *args]
