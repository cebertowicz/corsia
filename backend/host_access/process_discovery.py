"""Process discovery for host-access tools: bounded metadata about running processes, never their environment.

Every saved value is blanked out of the arguments discovery returns. This module also holds the metadata read
itself and the description of a bound signal target; ``host_access.processes`` keeps the exact-PID tools that
validate and signal a discovered process.
"""

from __future__ import annotations

from dataclasses import replace
import math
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

    Every saved value is blanked out of the arguments, as out of a command's output, so a running command
    that holds one in its argv doesn't show it; the query matches the blanked arguments. The values are read
    once per call; when they can't be read, every process's arguments come back empty.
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
    try:
        values: frozenset[str] | None = script_blanking.saved_values()
    except script_blanking.Unchecked:
        values = None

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
            metadata = metadata_for_process(process)
        except (ProcessBindingError, psutil.Error):
            continue
        metadata = replace(metadata, arguments=() if values is None else tuple(
            script_blanking.text(argument, values) for argument in metadata.arguments))
        searchable = " ".join(
            (
                metadata.name,
                metadata.executable,
                *metadata.arguments,
            )
        ).casefold()
        if normalized_query and normalized_query not in searchable:
            continue
        results.append(metadata)
        if len(results) >= limit:
            break
    return tuple(results)


def metadata_for_process(process: psutil.Process) -> ProcessMetadata:
    try:
        arguments = process.cmdline()
        parent_pid = process.ppid()
        name = process.name()
        create_time = process.create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
        raise ProcessBindingError("process metadata is unavailable") from exc
    if not math.isfinite(create_time):
        raise ProcessBindingError("process creation time is unavailable")
    executable, executable_fingerprint = fingerprint_executable(process)
    return ProcessMetadata(
        pid=process.pid,
        parent_pid=parent_pid,
        name=name[:200],
        executable=executable[:1024],
        arguments=_redact_arguments(arguments),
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
    return metadata_for_process(process)
