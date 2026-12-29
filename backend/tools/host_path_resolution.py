"""Path helpers for host path policy: canonicalisation, containment, OS denials."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from tools.macos_path_names import system_name, without_prefix

# The most links a system follows in one path before it refuses to open it: 40 on Linux
# (path_resolution(7)), 32 on macOS (MAXSYMLINKS in sys/param.h). A round of naming follows
# at least one link, so a path that needs more rounds than this opens nothing.
_MAX_LINKS = 40


def canonical(path: Path) -> Path:
    """Resolve links and give the path the name the system uses for that place.

    A new name is resolved again, because links in it have not been followed yet.
    """
    place = without_prefix(path.expanduser())
    for _ in range(_MAX_LINKS):
        resolved = place.resolve(strict=False)
        place = system_name(resolved)
        if place == resolved:
            return place
    raise RuntimeError(f"Too many links in {path}")


def links_followed(path: Path) -> frozenset[Path]:
    """Every link the system follows on the way to ``path``, named by the folder that holds it.

    A place that can't be read as a link is passed over, as ``canonical`` passes over it.
    """
    found: set[Path] = set()
    pending = [absolute_unresolved(path)]
    while pending:
        written = without_prefix(pending.pop())
        for entry in (written, *written.parents):
            place = canonical(entry.parent) / entry.name
            if place in found:
                continue
            try:
                target = os.readlink(place)
            except OSError:
                continue
            found.add(place)
            pending.append(place.parent / target)
    return frozenset(found)


def is_missing(path: Path) -> bool:
    """Whether nothing is at ``path``. A place that can't be looked at isn't known to be missing."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def absolute_unresolved(path: Path) -> Path:
    """Make ``path`` absolute without collapsing unresolved components."""
    expanded = path.expanduser()
    if expanded.is_absolute():
        return expanded
    return Path.cwd() / expanded


def resolution_touches(root: Path, path: Path, *, loop_touches: bool = True) -> bool:
    """Return whether component-wise resolution ever enters ``root``.

    An unresolved symlink loop counts as touching unless ``loop_touches`` is false.
    """
    current = Path("/")  # two leading slashes name the same place
    pending = list(absolute_unresolved(path).parts[1:])
    symlink_hops = 0

    while pending:
        if current == Path("/"):
            pending = [*without_prefix(current.joinpath(*pending)).parts[1:], "."]
        part = pending.pop(0)
        if part in {"", "."}:
            continue
        if part == "..":
            current = current.parent
            continue

        candidate = system_name(current / part)
        if contains(root, candidate):
            return True
        try:
            target = Path(os.readlink(candidate))
        except OSError:
            current = candidate
            continue

        symlink_hops += 1
        if symlink_hops > _MAX_LINKS:
            # An unresolved loop is not an ordinary protected path.
            return loop_touches
        if not target.is_absolute():
            target = candidate.parent / target
        current = Path("/")
        pending = list(target.joinpath(*pending).parts[1:])

    return contains(root, current)


def containment_key(path: Path) -> str:
    """Normalize a path for the shared case- and composition-insensitive boundary."""
    return unicodedata.normalize("NFC", str(Path(path))).casefold()


def key_contains(root: str, path: str) -> bool:
    """Compare normalized keys at a path-component boundary."""
    if root == ".":
        return not path.startswith(os.sep)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def contains(root: Path, path: Path) -> bool:
    """Return whether ``path`` is ``root`` or below it, ignoring case and Unicode composition."""
    return key_contains(containment_key(root), containment_key(path))


# macOS reports a sandbox refusal as ``<prog>: <path>: Operation not permitted``.
# Reading the path back out of the OS's own message is more reliable than
# parsing the agent's command line.
_DENIAL_SUFFIX = ": Operation not permitted"


def refusals_in(text: str) -> tuple[tuple[str, str], ...]:
    """Return ``(program, path as written)`` for each macOS refusal line in ``text``.

    ``cp -p`` names the failing call before the path (``cp: utimensat: <path>``);
    that call stays with the program, so the path is the same either way.
    """
    found: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.endswith(_DENIAL_SUFFIX):
            continue
        head = line[: -len(_DENIAL_SUFFIX)]
        program, separator, candidate = head.partition(": ")
        if not separator:
            program, candidate = "", head
        call, separator, rest = candidate.partition(": ")
        if separator and rest and call.isidentifier():
            program, candidate = f"{program}: {call}", rest
        found.append((program, candidate.strip().rstrip("/")))
    return tuple(found)


def denied_paths_in(text: str) -> tuple[Path, ...]:
    """Return the absolute paths the OS itself named as refused in ``text``."""
    return tuple(dict.fromkeys(Path(path) for _, path in refusals_in(text) if path.startswith("/")))


# A bwrap mask refuses with ``Permission denied``, naming the path as the program was given it:
# ``cat: ../B/file: ...``, ``ls: cannot open directory '../B': ...``, ``mkdir: ... ‘../B/x’: ...``
# or ``PermissionError: [Errno 13] Permission denied: '../B/file'`` (Ubuntu 24.04, bubblewrap 0.9.0).
_LINUX_DENIAL = "Permission denied"
_LINUX_READ_ONLY = "Read-only file system"  # a read-only bind, as for an instruction file
# A quote opens only after a non-word character, so the apostrophe in ``can't`` never opens one.
_LINUX_QUOTED = re.compile(r"(?<!\w)['‘]([^'’\r\n]+)['’]")


def linux_denied_paths_in(text: str, cwd: Path) -> tuple[Path, ...]:
    """Return the paths a Linux program named as refused in ``text``, relative ones joined to ``cwd``.

    ``cwd`` is where the command started, so a ``cd`` inside it can point a relative path elsewhere.
    """
    found: list[Path] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        refusal = next((marker for marker in (_LINUX_DENIAL, _LINUX_READ_ONLY) if marker in line), None)
        if refusal is None:
            continue
        candidates = _LINUX_QUOTED.findall(line)
        if not candidates and line.endswith(f": {refusal}"):
            field = line[: -len(f": {refusal}")].rpartition(": ")[2]
            candidates = [field.rpartition(" ")[2]]  # sed: can't read ../B/file
        found.extend(canonical(cwd / candidate) for candidate in candidates if candidate.strip("/"))
    return tuple(dict.fromkeys(found))
