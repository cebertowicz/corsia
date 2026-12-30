"""Guidance-history helpers backed by the canonical Git runner."""
from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable
from pathlib import Path

from infra.fs_durability import stage_beside

# Appended to a file's last commit when its working copy differs: two drafts can share it.
LOCAL_EDIT_MARK = "·dirty"
#: Opens the version of a workflow that ships with CORSIA; any other names a commit.
SYSTEM_VERSION_PREFIX = "system:"


def digest(content: str | bytes | None) -> str | None:
    """The one compare-and-swap hash: a file's content as the bytes it holds.

    Text is its own bytes (``str.encode``), so a caller that read a file's bytes and one that holds
    its text agree, while a read that turned CRLF into LF does not claim to be the file."""
    if content is None:
        return None
    return hashlib.sha256(content if isinstance(content, bytes) else content.encode()).hexdigest()


def write_bytes(path: Path, data: bytes) -> None:
    """Write guidance bytes, creating their parent directory when needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    from doceditor.comment_snapshots import adopt_before_write
    adopt_before_write(path)
    path.write_bytes(data)


def keep_copy(path: Path) -> Path | None:
    """Copy a file, with its permissions, beside itself so a write to it can be undone; the copy is on disk.

    None when there is no file, or when its folder takes no new file."""
    data = read_regular(path)
    if data is None:
        return None
    try:
        return stage_beside(path, data, mode=stat.S_IMODE(path.stat().st_mode))
    except PermissionError:
        return None


def read_regular(path: Path) -> bytes | None:
    """A regular file's bytes, or None when absent; a symlink or other file type raises.

    It is also the compare-and-swap expectation: a caller reads these bytes before the file's text and
    passes :func:`digest` of them, so a change made after this read refuses the write instead of being
    overwritten by content built from older text. Text is never the expectation: a text read turns CRLF
    and a lone CR into LF, which is not what the destination holds."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return handle.read()


def read_inside(root: Path, path: str) -> bytes | None:
    """The bytes of a file named from ``root``, or None when absent; a link at any step of the way raises.

    Each folder is opened from the one before it, so one swapped for a link after the path was checked
    is refused, not followed. A file with a second name elsewhere raises too."""
    parts = path.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Path must be a regular file with one link.")
            return handle.read()
    except FileNotFoundError:
        return None
    finally:
        os.close(fd)


def is_empty_git_dir(path: Path) -> bool:
    """Whether ``path`` is the empty ``.git`` a Linux shell launch leaves where it could not init; Git discovery skips it."""
    try:
        return path.is_dir() and not path.is_symlink() and not any(path.iterdir())
    except OSError:
        return False


def history_git(workspace: Path, *args: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
    """Run one read-only Git command in the workspace's own guidance history; a fault raises."""
    from infra.guidance_git import GitFault, _git_bytes, workspace_repository

    repo, why = workspace_repository(workspace, create=False)
    if repo is None:
        raise GitFault(why or "workspace guidance history unavailable")
    return _git_bytes(repo, *args, data=data, ok=ok)


def commit_parent(workspace: Path, sha: str) -> str | None:
    """The first parent of one recorded guidance commit; None for a root commit."""
    out = history_git(workspace, "rev-parse", "--verify", "-q", f"{sha}^", ok=(0, 1))
    return out.decode().strip() or None


def committed_bytes(workspace: Path, commit: str, rel: str) -> bytes | None:
    """One workspace-relative path's exact bytes at a recorded commit; None when it has none."""
    oid = history_git(workspace, "rev-parse", "--verify", "-q", f"{commit}:{rel}", ok=(0, 1))
    return history_git(workspace, "cat-file", "blob", oid.decode().strip()) if oid.strip() else None


def committed_files(workspace: Path, commits: Iterable[str], names: Iterable[str]) -> dict[str, set[str]]:
    """The workspace-relative files with one of ``names`` that each full commit id added or changed, in one Git call.

    A commit the history doesn't hold is left out.
    """
    asked = sorted(commits)
    if not asked:
        return {}
    # No path starts with a slash, so "//" marks a commit. Git passes over an unknown id only with that option before --stdin.
    out = history_git(
        workspace, "log", "--ignore-missing", "--stdin", "--no-walk=unsorted", "--no-renames", "--diff-filter=d",
        "--name-only", "-z", "--format=//%H", "--", *(f":(glob)**/{name}" for name in names), data="\n".join(asked).encode())
    files: dict[str, set[str]] = {}
    changed: set[str] = set()
    for entry in out.decode(errors="surrogateescape").split("\0"):
        entry = entry.removeprefix("\n")
        if entry.startswith("//"):
            changed = files.setdefault(entry[2:], set())
        elif entry:
            changed.add(entry)
    return files


def file_version(repo: Path, path: Path) -> str | None:
    from infra.guidance_git import _changed, _git

    rel = path.resolve(strict=False).relative_to(repo.resolve(strict=False)).as_posix()
    commit = _git(repo, "log", "-1", "--format=%H", "--", f":(literal){rel}").strip()
    if not commit:
        return None
    return commit + (LOCAL_EDIT_MARK if _changed(repo, [f":(literal){rel}"]) else "")
