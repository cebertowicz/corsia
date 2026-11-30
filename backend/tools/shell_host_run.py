"""Run one bash tool command in its sandbox envelope under the process owner.

A host-access command that uses a saved item (``"$(corsia item NAME)"``, ``host_access.command_items``) gets,
for its foreground run only, the given-items socket built for scripts: it answers only the names that are both in
the command and in the lease's approved list, and only to the command or a process it started
(``host_access.socket_peer``). The ``corsia`` client is put first on PATH; no value is ever in the environment. Every saved value is blanked out of
the command's output before its log is written or anything reads it; when the values can't be read, the
command doesn't run.
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import os
from pathlib import Path
import tempfile
import time
from typing import Any, AsyncIterator, Callable

from automation import script_blanking
from automation.script_item_given import SOCKET_ENV as GIVEN_SOCKET_ENV, given_items
from automation.script_items import ItemUse, RunItems
from host_access import command_items
from host_access.processes import BackgroundProcessResult, ForegroundProcessResult
from host_access.socket_peer import in_command
from infra.host_access_lease_types import LeaseError
from infra.host_access_leases import get_lease
import tools.shell_sandbox as shell_sandbox
from tools.unix_socket_policy import corsia_temp_root, corsia_temp_root_for_bind
from tools.shell_envelope import (
    execution_envelope_for_consumed_action,
    prepare_execution_envelope,
)


#: S8: a command that would use a saved item doesn't run when the values to hide can't be read.
UNCHECKED = ("The command didn't run: it uses a saved item, and CORSIA couldn't read the saved values it hides "
             "from the command's output.")
_CLIENT = Path(__file__).resolve().parents[1] / "cli_github.py"


@asynccontextmanager
async def _item_socket(
    names: tuple[str, ...], consumed: Any, *, thread_id: str, env: dict[str, str],
) -> AsyncIterator[dict[str, str]]:
    """The command's environment, naming its given-items socket and client, for as long as it runs."""
    try:
        lease = await asyncio.to_thread(get_lease, consumed.lease_id)
        labels = {entry["name"]: entry["label"] for entry in lease["saved_items"]}
    except LeaseError:
        # Ended since its permit (whose gate checked the list): every name is answered as no longer available.
        labels = {name: name for name in names}
    run = RunItems(
        owner=thread_id, script_id=None,
        uses=tuple(ItemUse(name, None, labels[name], None) for name in names if name in labels),
        lease_id=consumed.lease_id, lease_revision=consumed.lease_revision,
    )
    async with AsyncExitStack() as stack:
        socket_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="r", dir=corsia_temp_root())))
        socket_path = socket_dir / "v"
        await stack.enter_async_context(given_items(socket_path, run, peer=in_command(consumed.permit_id)))
        client_dir = Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix="command-client-", dir=corsia_temp_root_for_bind(thread_id))))
        client = client_dir / "corsia"
        client.write_bytes(_CLIENT.read_bytes())
        client.chmod(0o700)
        yield {**env, GIVEN_SOCKET_ENV: str(socket_path), "PATH": os.pathsep.join(
            part for part in (str(client_dir), env.get("PATH", "")) if part)}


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
    names = command_items.substitutions(command) if getattr(consumed, "permit_id", None) else ()
    if not names:
        return await _spawn(
            command, canonical_cwd, consumed, owner=owner, leased=leased, thread_id=thread_id, turn_id=turn_id,
            grant_policies=grant_policies, policies=policies, agent_account=agent_account, env=env, cwd_fd=cwd_fd,
            timeout_seconds=timeout_seconds, background=background, long_call=long_call,
            build_profile=build_profile, build_argv=build_argv, output_filter=None,
        )
    try:
        values = await asyncio.to_thread(script_blanking.saved_values)
    except script_blanking.Unchecked:
        return UNCHECKED
    async with _item_socket(names, consumed, thread_id=thread_id, env=env) as item_env:
        return await _spawn(
            command, canonical_cwd, consumed, owner=owner, leased=leased, thread_id=thread_id, turn_id=turn_id,
            grant_policies=grant_policies, policies=policies, agent_account=agent_account, env=item_env,
            cwd_fd=cwd_fd, timeout_seconds=timeout_seconds, background=background, long_call=long_call,
            build_profile=build_profile, build_argv=build_argv,
            output_filter=lambda output: script_blanking.data(output, values),
        )


async def _spawn(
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
    output_filter: Callable[[bytes], bytes] | None,
) -> str | tuple[ForegroundProcessResult, int]:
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
            **({"output_filter": output_filter} if output_filter is not None else {}),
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
