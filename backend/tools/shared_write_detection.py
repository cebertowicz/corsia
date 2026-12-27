"""Detect shell writes that bypass durable shared-document governance."""

from __future__ import annotations

import glob
import logging
import os
import shlex
import stat
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path

from infra.database import get_db, write_transaction
from registry import file_identity_reads, service
from registry.identity_metadata import last_written_sha256, sha256_file
from registry.shared_document_events import report_owner_write
from registry.shared_documents import _scope_root
from registry.shared_write_errors import ThreadUnavailableError
from registry.shared_principals import (
    WriteAuthority,
    artifact_owner,
    document_scope,
    may_edit_document,
    scope_relative,
)


log = logging.getLogger(__name__)


async def collect_shell_shared_write_notices(
    thread_id: str,
    project_id: str | None,
    command: str,
    started_at_ns: int,
    cwd: str | Path,
    *,
    runner,
) -> list[str]:
    """Run the blocking detector and make an inspection failure visible.

    The read-only scan (scope, command naming, stats) runs in a helper
    process when one is free; the server keeps everything after it, including
    the owner reports, and runs it only when the scan found a named change.
    Without a free helper, or on any helper failure, the whole detector runs
    here as before.
    """
    try:
        changed = await _scan_in_helper(thread_id, project_id, command, started_at_ns, cwd)
        if changed is None:
            return await runner(
                detect_shell_shared_writes,
                thread_id,
                project_id,
                command,
                started_at_ns,
                cwd,
            ) or []
        if not changed:
            return []
        return await runner(report_scanned_shared_writes, thread_id, project_id, changed) or []
    except ThreadUnavailableError:
        return []
    except Exception:
        log.exception("shared write detection failed in %s", thread_id)
        return ["Warning: CORSIA could not inspect this command's shared-file writes."]


async def _scan_in_helper(
    thread_id: str, project_id: str | None, command: str, started_at_ns: int, cwd: str | Path,
) -> list[Path] | None:
    """The named changed paths from a helper, or None to run the detector here."""
    from infra import agent_pool_route

    if not agent_pool_route.enabled():
        return None
    payload = agent_pool_route.target_payload(
        thread_id=thread_id, project_id=project_id, command=command,
        started_at_ns=started_at_ns, cwd=str(cwd),
    )
    result = await agent_pool_route.call(
        "shared_write_scan", payload, agent_id=thread_id, thread_id=thread_id,
    )
    if result is agent_pool_route.FALLBACK:
        return None
    return [Path(path) for path in result["ok"]["changed"]]


def scan_named_changes(
    db, *, workspace: Path, thread_id: str, project_id: str | None,
    command: str, started_at_ns: int, cwd: str | Path,
) -> tuple[Path, list[Path]]:
    """Read-only: the scope root, and the shared files changed since the command started that it names."""
    scope_root, _ = _scope_root(
        workspace=workspace,
        thread_id=thread_id,
        project_id=project_id,
        direct_user=False,
        db=db,
    )
    exact, patterns = _command_paths(command, Path(cwd))
    shared = scope_root / "shared"
    root = shared.resolve()
    named = {os.path.realpath(path) for path in exact if _changed_since(path, started_at_ns)}
    named |= _changed_matches(root, patterns, started_at_ns, db=db)
    inside = sorted(path for path in map(Path, named) if path.is_relative_to(root))
    return scope_root, [shared / path.relative_to(root) for path in inside]


def _changed_matches(root: Path, patterns: list[str], started_at_ns: int, *, db) -> set[str]:
    """The changed documents below ``root`` that a pattern names.

    Only a registered document has an owner to tell, so the registrations below
    each pattern's fixed folder are the candidates, not the files on disk. A
    pattern that cannot reach ``root`` reads nothing.
    """
    below = f"{root}/"
    folders: set[Path] = set()
    for pattern in patterns:
        fixed = pattern[:min(pattern.find(char) for char in _WILDCARDS if char in pattern)]
        if fixed.startswith(below):
            folders.add(Path(fixed.rpartition("/")[0]))
        elif below.startswith(fixed):
            folders.add(root)
    candidates: set[Path] = set()
    for folder in {root} if root in folders else folders:
        candidates |= file_identity_reads.workspace_files_below(folder, db=db)
    changed = [str(path) for path in candidates if _changed_since(path, started_at_ns)]
    return {
        os.path.realpath(path) for path in changed
        if any(fnmatchcase(path, pattern) for pattern in patterns)
    }


def _report_changes(db, *, workspace: Path, thread_id: str, scope_root: Path, changed: list[Path]) -> list[str]:
    """Tell each changed file's owner, deciding the write like any other."""
    if not changed:
        return []
    _, conductor = document_scope(changed[0], workspace=workspace, db=db)
    reports: list[tuple[Path, dict, WriteAuthority]] = []
    for path in changed:
        artifact = service.find_file_identity(str(path), db=db)
        if artifact is None:
            continue
        owner = artifact_owner(str(artifact["id"]), db=db)
        if not owner:
            continue
        stored = last_written_sha256(artifact.get("metadata"))
        if stored and sha256_file(path) == stored:
            continue
        authority = may_edit_document(
            thread_id, False, owner=str(owner), conductor=conductor,
            path_rel=scope_relative(path, scope_root), artifact_id=str(artifact["id"]), db=db,
        )
        if authority.reaches_owner:
            reports.append((path, artifact, authority))
    if not reports:
        return []
    with write_transaction(db, scope="detect_shell_shared_writes") as connection:
        notices = [
            report_owner_write(authority, artifact, path=path, before=None, after=None,
                               thread_id=thread_id, db=connection, source="shell")
            for path, artifact, authority in reports
        ]
    return [notice for notice in notices if notice]


def report_scanned_shared_writes(thread_id: str, project_id: str | None, changed: list[Path]) -> list[str]:
    """Server half after a helper scan: re-resolve the scope here, then report.

    Scope resolution is repeated on the server so the thread's identity and
    project stay decided here; a path outside that scope's shared folder is
    dropped rather than trusted.
    """
    from infra.config import WORKSPACE

    db = get_db()
    try:
        scope_root, _ = _scope_root(
            workspace=WORKSPACE,
            thread_id=thread_id,
            project_id=project_id,
            direct_user=False,
            db=db,
        )
        shared = scope_root / "shared"
        inside = [path for path in changed if path.is_relative_to(shared)]
        return _report_changes(db, workspace=WORKSPACE, thread_id=thread_id, scope_root=scope_root, changed=inside)
    finally:
        db.close()


def _changed_since(path: str | Path, started_at_ns: int) -> bool:
    """Whether ``path`` is a file modified since then; words that are no path are not."""
    try:
        found = os.stat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISREG(found.st_mode) and found.st_mtime_ns >= started_at_ns


_SHELL_OPERATORS = frozenset("();<>|&")
_WILDCARDS = "*?["


def _command_paths(command: str, cwd: Path) -> tuple[set[str], list[str]]:
    """Return the exact paths and glob patterns a command names.

    Relative words resolve against the working directory and every folder the
    command names after ``cd``, which the command may have removed since.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        words = command.split()
    # The shell drops ".." from a cd folder as text, before it follows any link.
    bases = {cwd, *(Path(os.path.normpath(cwd / os.path.expanduser(word)))
                    for previous, word in zip(["", *words], words) if previous == "cd")}
    exact: set[str] = set()
    patterns: set[str] = set()
    for word in set(words):
        if not word or set(word) <= _SHELL_OPERATORS:
            continue
        word = os.path.expanduser(word.rpartition("=")[2] if word.startswith("-") else word)
        for base in bases:
            # A wildcard may be part of a quoted name, or be stepped back over by "..".
            exact.add(os.path.normpath(base / word))
            for cut in _pattern_starts(base, word):
                rest = os.path.normpath(word[cut:])
                if any(char in rest for char in _WILDCARDS):
                    folder = os.path.realpath(base / word[:cut])
                    patterns.add(os.path.normpath(os.path.join(glob.escape(folder), rest)))
    return exact, sorted(patterns)


def _pattern_starts(base: Path, word: str) -> Iterator[int]:
    """Where the pattern in ``word`` may start: after the folder before its first wildcard, and
    after each real folder below that whose own name holds one."""
    wildcards = [word.find(char) for char in _WILDCARDS if char in word]
    if not wildcards:
        return
    cut = word.rfind("/", 0, min(wildcards)) + 1
    yield cut
    while (cut := word.find("/", cut) + 1) and os.path.isdir(base / word[:cut]):
        yield cut


def detect_shell_shared_writes(
    thread_id: str,
    project_id: str | None,
    command: str,
    started_at_ns: int,
    cwd: str | Path,
) -> list[str]:
    """Report owned shared files one foreground shell command changed to their owners.

    The command is decided like any other write to each file it changed; a
    refused change landed anyway, so the writer is told to suggest instead.
    A changed file is attributed to the command only when the command names
    it; an mtime inside the command's window alone cannot tell this command
    from a concurrent writer. The reads, stats and hashes run before the write
    transaction, which is taken only when an owner needs telling.
    """
    from infra.config import WORKSPACE

    db = get_db()
    try:
        scope_root, changed = scan_named_changes(
            db, workspace=WORKSPACE, thread_id=thread_id, project_id=project_id,
            command=command, started_at_ns=started_at_ns, cwd=cwd,
        )
        return _report_changes(db, workspace=WORKSPACE, thread_id=thread_id, scope_root=scope_root, changed=changed)
    finally:
        db.close()
