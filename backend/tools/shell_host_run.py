"""Run one bash tool command in its sandbox envelope under the process owner."""

from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable

from host_access.processes import BackgroundProcessResult, ForegroundProcessResult
import tools.shell_sandbox as shell_sandbox
from tools.shell_envelope import (
    execution_envelope_for_consumed_action,
    prepare_execution_envelope,
)


async def spawn_command(
    command: str,
    canonical_cwd: Path,
    consumed: Any,
    *,
    owner: Any,
    leased: bool,
    thread_id: str,
    turn_id: str,
    grant_policies: list[Any],
    policies: list[Any],
    agent_account: Any,
    env: dict[str, str],
    cwd_fd: int | None,
    timeout_seconds: int,
    background: bool,
    long_call: Any,
    build_profile: Callable[..., str],
    build_argv: Callable[..., list[str]],
) -> str | tuple[ForegroundProcessResult, int]:
    """Spawn the command; return a message to show as-is, or the finished result and its start time."""
    envelope = execution_envelope_for_consumed_action(
        consumed,
        leased=leased, thread_id=thread_id,
        grant_policies=grant_policies,
        policies=policies,
        agent_account=agent_account,
        env=env,
        build_profile=build_profile,
        build_argv=build_argv,
    )
    profile_path, argv = await prepare_execution_envelope(
        command, canonical_cwd, envelope,
    )
    try:
        shared_write_started_at_ns = time.time_ns()
        owned = await owner.spawn(
            argv,
            thread_id=thread_id,
            turn_id=turn_id,
            lease_id=getattr(consumed, "lease_id", None),
            lease_revision=getattr(consumed, "lease_revision", None),
            permit_id=getattr(consumed, "permit_id", None),
            cwd=canonical_cwd,
            cwd_fd=cwd_fd,
            env=env,
            timeout_seconds=timeout_seconds,
            background=background,
            cleanup_paths=(profile_path,) if background and profile_path is not None else (),
            **long_call.spawn_options,
        )
        if isinstance(owned, BackgroundProcessResult):
            # ProcessOwner now owns the profile through terminal cleanup.
            profile_path = None
            return long_call.started_message(owned.handle)
        if not isinstance(owned, ForegroundProcessResult):
            raise RuntimeError("process owner returned an invalid result")
        await shell_sandbox.recheck_after(owned, leased=leased)
        if owned.timed_out:
            return f"Error: Command timed out after {timeout_seconds} seconds"
        return owned, shared_write_started_at_ns
    finally:
        if profile_path is not None:
            profile_path.unlink(missing_ok=True)
