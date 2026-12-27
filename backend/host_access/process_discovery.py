"""Process discovery for host-access tools: bounded metadata about running processes, never their environment.

The one metadata read (``metadata_for_process``) blanks every saved value out of the arguments it returns, for
discovery and for the description of a bound signal target alike; ``host_access.processes`` keeps the exact-PID
tools that validate and signal a discovered process.
"""

from __future__ import annotations

import math
import os
from typing import Sequence

import psutil

from automation import script_blanking
from host_access.group_probe import current_control_plane_pids
from host_access.processes import (
    ProcessBindingError,
    ProcessMetadata,
    fingerprint_executable,
    validate_bound_process,
)
from host_access.redaction import redact_process_arguments as _redact_arguments


def discover_processes(
    *,
    pid: int | None = None,
    query: str | None = None,
    limit: int = 20,
) -> tuple[ProcessMetadata, ...]:
    """Return bounded process metadata without reading process environments.

    The arguments come blanked from :func:`metadata_for_process`, and the query matches the blanked arguments.
    The saved values are read once per call.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ProcessBindingError("process discovery limit is invalid")
    if pid is not None:
        if isinstance(pid, bool) or not isinstance(pid, int):
            raise ProcessBindingError("process discovery PID is invalid")
        if pid <= 1:
            raise ProcessBindingError(
                "protected control-plane PID cannot be discovered"
            )
    normalized_query = (query or "").strip().casefold()
    if len(normalized_query) > 200:
        raise ProcessBindingError("process discovery query is too long")
    protected_pids = current_control_plane_pids()
    values = saved_values()

    if pid is not None:
        if pid in protected_pids:
            raise ProcessBindingError(
                "protected control-plane PID cannot be discovered"
            )
        try:
            exact_process = psutil.Process(pid)
        except psutil.NoSuchProcess as exc:
            raise ProcessBindingError("bound process no longer exists") from exc
        candidates: Sequence[psutil.Process] = (exact_process,)
    else:
        candidates = tuple(psutil.process_iter(["pid"]))
    results: list[ProcessMetadata] = []
    for process in candidates:
        if process.pid <= 1 or process.pid in protected_pids:
            continue
        try:
            metadata = metadata_for_process(process, values)
        except (ProcessBindingError, psutil.Error):
            continue
        searchable = " ".join(
            (
                metadata.name,
                metadata.executable or "",
                *metadata.arguments,
            )
        ).casefold()
        if normalized_query and normalized_query not in searchable:
            continue
        results.append(metadata)
        if len(results) >= limit:
            break
    return tuple(results)


def saved_values() -> frozenset[str] | None:
    """Every saved value to blank out of process arguments, or None when they can't be read."""
    try:
        return script_blanking.saved_values()
    except script_blanking.Unchecked:
        return None


def metadata_for_process(process: psutil.Process, values: frozenset[str] | None) -> ProcessMetadata:
    """One process's metadata, its arguments with every saved value blanked as out of a command's output.

    ``values`` comes from :func:`saved_values`; when it is None (they couldn't be read) the arguments are empty.
    When the executable of a running process of CORSIA's own account can't be read (macOS withholds a hardened app's,
    and gives an empty path once the file is removed, as an app update does), its other fields are kept, with
    ``executable`` and ``executable_fingerprint`` None; nothing can signal it without a fingerprint. Another account's
    process whose executable can't be read is unavailable, as Linux denies it for every one of them. So is one with no
    arguments: a Linux kernel thread, which is root's own when CORSIA runs as root.
    """
    try:
        arguments = process.cmdline()
        parent_pid = process.ppid()
        name = process.name()
        create_time = process.create_time()
        own_account = process.uids().real == os.getuid()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
        raise ProcessBindingError("process metadata is unavailable") from exc
    if not math.isfinite(create_time):
        raise ProcessBindingError("process creation time is unavailable")
    executable: str | None
    executable_fingerprint: str | None
    try:
        executable, executable_fingerprint = fingerprint_executable(process)
    except ProcessBindingError as exc:
        if not (own_account and arguments) or isinstance(exc.__cause__, psutil.NoSuchProcess):
            raise
        executable = executable_fingerprint = None
    return ProcessMetadata(
        pid=process.pid,
        parent_pid=parent_pid,
        name=name[:200],
        executable=executable and executable[:1024],
        arguments=() if values is None else tuple(
            script_blanking.text(argument, values) for argument in _redact_arguments(arguments)),
        create_time=create_time,
        executable_fingerprint=executable_fingerprint,
    )


def describe_bound_process(
    *,
    pid: int,
    create_time: float,
    executable_fingerprint: str,
) -> ProcessMetadata:
    """Return sanitized metadata for one already identity-bound signal target."""
    process = validate_bound_process(
        pid=pid,
        create_time=create_time,
        executable_fingerprint=executable_fingerprint,
    )
    target = metadata_for_process(process, saved_values())
    if target.executable_fingerprint is None:
        raise ProcessBindingError("process executable identity is unavailable")
    return target
