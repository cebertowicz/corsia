"""One disposable Claude Code fork over a frozen transcript prefix."""

from __future__ import annotations

import asyncio
import hashlib
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from history.types import HistoryBoundary
from llm.resolution import ExecutionTarget
from core import fork_cc_commands
from subagents.cc_invocation import CONFINEMENT_NONE, ClaudeInvocation

from core.fork_runtime import ForkKind, running_fork
from core.fork_failures import ForkBinaryResolutionError
from core.fork_types import (
    ProviderForkRejected,
    ProviderForkRequest,
    ProviderForkResult,
    WARM_PREFIX_CHANGED,
    WarmForkUnusable,
)
from core.fork_types import ColdInputCallback
from core.fork_capture import warm_capture_refused
from infra.db_async import run_in_db, run_off_db


@dataclass(frozen=True, slots=True)
class CCWarmSource:
    """A durable Claude transcript prefix and its ordinary launch settings."""

    thread_id: str
    boundary: HistoryBoundary
    provider_session_id: str
    transcript_path: str
    transcript_bytes: int
    transcript_sha256: str
    invocation: ClaudeInvocation
    claude_dir: str | None
    restored_seed_text: str | None = None
    vendor_account_receipt: object | None = None
    #: The live session's tool list, re-advertised so the resumed prefix stays cached.
    tool_definitions: tuple[dict[str, Any], ...] | None = None


def _transcript_path(provider_id: str, claude_dir: str) -> str | None:
    from subagents.cc_sessions import find_cc_session

    transcript = find_cc_session(provider_id, claude_dir=claude_dir)
    path = transcript.get("path") if transcript else None
    return path if isinstance(path, str) and path else None


def _identity_from_live(live: Any):
    session = getattr(live, "session", None)
    if session is None or not hasattr(session, "invocation"):
        return None
    invocation = session.invocation()
    provider_id = invocation.resume_session_id or invocation.session_id
    claude_dir = getattr(live, "claude_dir", None) or getattr(
        session, "claude_dir", None
    )
    transcript = _transcript_path(provider_id, claude_dir) if provider_id and claude_dir else None
    if transcript is None:
        return None
    definitions = getattr(live, "tool_definitions", None)
    return (provider_id, invocation, claude_dir, transcript, getattr(session, 'vendor_account_receipt', None),
            tuple(definitions) if definitions is not None else None, invocation.confinement)


async def _live_identity(thread_id: str):
    from subagents.cc_runtime_state import _LIVE

    async with _LIVE.lock(thread_id):
        return _identity_from_live(_LIVE.get(thread_id))


def _registered_identity(thread_id: str):
    from connections.account_runtime import thread_claude_dir
    from infra.database import get_db
    from infra.vendor_login import thread_login
    from subagents.cc_runtime_helpers import (
        _artifact_cc_session_id,
        _artifact_cc_session_invocation,
    )

    db = get_db()
    try:
        provider_id = _artifact_cc_session_id(thread_id, db)
        invocation = _artifact_cc_session_invocation(thread_id, db)
        if not provider_id or not isinstance(invocation, ClaudeInvocation):
            return None
        from subagents.cc_confinement import launch_confinement

        confinement = launch_confinement(thread_id, None, db)
        receipt = thread_login(thread_id, "claude-code", db=db)
        claude_dir = thread_claude_dir(thread_id, db=db)
    finally:
        db.close()
    transcript = _transcript_path(provider_id, claude_dir)
    if transcript is None:
        return None
    return provider_id, invocation, claude_dir, transcript, receipt, None, confinement.mode


def _read_prefix(path: Path, prefix_bytes: int | None) -> bytes:
    with path.open("rb") as stream:
        return stream.read(prefix_bytes)


async def capture_warm_source(
    thread_id: str,
    boundary: HistoryBoundary,
    *,
    target: ExecutionTarget,
    binary: str,
    live: Any | None = None,
    prefix_bytes: int | None = None,
) -> CCWarmSource | None:
    """Freeze exactly the transcript prefix present at the safe boundary."""
    source = await capture_or_refusal(
        thread_id, boundary, target=target, binary=binary, live=live, prefix_bytes=prefix_bytes,
    )
    return warm_capture_refused(thread_id, "claude-code", source) if isinstance(source, str) else source


async def capture_or_refusal(
    thread_id: str,
    boundary: HistoryBoundary,
    *,
    target: ExecutionTarget,
    binary: str,
    live: Any | None = None,
    prefix_bytes: int | None = None,
) -> CCWarmSource | str:
    """Like ``capture_warm_source``, returning the refusal's reason instead of logging it."""
    if target.harness != "claude-code" or boundary.thread_id != thread_id:
        return "target_mismatch"
    identity = _identity_from_live(live) if live is not None else await _live_identity(thread_id)
    if identity is None:
        identity = _registered_identity(thread_id)
    if identity is None:
        return "no_identity"
    provider_id, invocation, claude_dir, transcript_path = identity[:4]
    path = Path(transcript_path)
    if prefix_bytes is not None and (
        isinstance(prefix_bytes, bool)
        or not isinstance(prefix_bytes, int)
        or prefix_bytes <= 0
    ):
        return "prefix_past_transcript"
    try:
        prefix = await asyncio.to_thread(_read_prefix, path, prefix_bytes)
    except OSError:
        return "transcript_unreadable"
    if prefix_bytes is not None and len(prefix) != prefix_bytes:
        return "prefix_past_transcript"
    if not prefix:
        return "empty_prefix"
    if identity[6] != CONFINEMENT_NONE:
        # A confined launch has only CORSIA's confined read tools, and resuming
        # its session must never widen what it may read.
        return "confined_launch"
    from subagents.cc_git_snapshot import ensure_registered_git_snapshot

    disabled = await ensure_registered_git_snapshot(thread_id, provider_id, invocation)
    invocation = replace(invocation, binary=binary, disable_git_snapshot=disabled)
    from subagents.cc_runtime_quiescence import launch_file_present

    if not all(map(launch_file_present, (invocation.seed_file, invocation.mcp_config))):
        return "launch_files_missing"
    restored_seed_text = None
    return CCWarmSource(
        thread_id,
        boundary,
        provider_id,
        str(path),
        len(prefix),
        hashlib.sha256(prefix).hexdigest(),
        invocation,
        claude_dir,
        restored_seed_text,
        *identity[4:6],
    )


def _fork_env(source: CCWarmSource | None, request: ProviderForkRequest):
    from subagents.cc_env import apply_claude_config_dir, clean_claude_env

    env = clean_claude_env()
    env["CORSIA_THREAD_ID"] = request.thread_id
    env["CORSIA_FORK_ID"] = request.fork_id

    handle = running_fork(request.thread_id, request.fork_id)
    if handle is not None:
        env["CORSIA_FORK_TOOL_TOKEN"] = handle.tool_token
    env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] = "1"
    env["CLAUDE_CODE_DISABLE_TERMINAL_TITLE"] = "1"
    if source is None:
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(request.max_output_tokens)
    apply_claude_config_dir(env, request.vendor_launch.claude_dir if request.vendor_launch else (source.claude_dir if source else None))
    return env


async def _spawn_process(argv: list[str], *, cwd: str, env: dict[str, str]):
    from subagents.cc_stream import STDOUT_LIMIT

    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=STDOUT_LIMIT,
            env=env,
        )
    except (FileNotFoundError, PermissionError) as error:
        if error.filename != argv[0]:
            raise
        raise ForkBinaryResolutionError("Claude Code harness executable is unavailable") from error


def _snapshot(source: CCWarmSource) -> tuple[str, Path]:
    path = Path(source.transcript_path)
    with open(path, "rb") as stream:
        prefix = stream.read(source.transcript_bytes)
    if (
        len(prefix) != source.transcript_bytes
        or hashlib.sha256(prefix).hexdigest() != source.transcript_sha256
    ):
        # Raised before the process starts, so the fork has written nothing and can still start cold.
        raise WarmForkUnusable("Claude fork transcript prefix changed", reason=WARM_PREFIX_CHANGED)
    snapshot_id = str(uuid4())
    snapshot = path.with_name(f"{snapshot_id}.jsonl")
    with open(snapshot, "xb") as stream:
        stream.write(prefix)
    return snapshot_id, snapshot


def _warm_files(source: CCWarmSource, thread_id: str, made: list[Path]) -> tuple[CCWarmSource, str]:
    """Blocking. Write the fork's transcript copy, and its restored seed if it has one.

    Each file is added to ``made`` once written, for the caller to delete. Returns the source
    naming that seed, and the copy's session id.
    """
    from subagents.cc_runtime_helpers import _write_seed_file

    if source.restored_seed_text is not None:
        made.append(Path(_write_seed_file(thread_id, source.restored_seed_text)))
        source = replace(source, invocation=replace(source.invocation, seed_file=str(made[0])))
    snapshot_id, snapshot = _snapshot(source)
    made.append(snapshot)
    return source, snapshot_id


def _delete_files(made: list[Path]) -> None:
    """Blocking. Delete the files one fork wrote for itself."""
    for path in made:
        path.unlink(missing_ok=True)


from core import fork_cc_result


async def invoke_fork(request, cancel_event, *, kind: ForkKind,
                            on_cold_input=None, on_tool_executor=None):
    from core.fork_cc_bridge import bind_bridge

    kind.step_limit("claude-code", request)
    async with bind_bridge(request, kind, cancel_event) as (request, handle):
        async def bind_executor(executor):
            handle.tool_executor = executor
            if on_tool_executor is not None:
                await on_tool_executor(executor)

        return await _invoke_fork(
            request, cancel_event, kind=kind, on_cold_input=on_cold_input,
            on_tool_executor=bind_executor,
        )


async def _invoke_fork(
    request: ProviderForkRequest,
    cancel_event: asyncio.Event,
    *,
    kind: ForkKind,
    on_cold_input: ColdInputCallback | None = None,
    on_tool_executor=None,
) -> ProviderForkResult:
    """Run one disposable fork through the Claude Code process."""
    if request.target.harness != "claude-code":
        raise TypeError("Claude adapter requires a Claude Code target")
    from core.fork_account import admit_fork

    request = await run_in_db(admit_fork, request)
    source = request.warm_source
    if source is not None and not isinstance(source, CCWarmSource):
        raise TypeError(f"Claude {kind.name} received another harness's warm source")
    from core.fork_account import require_fork_write
    from connections.account_operation import require_same_operation_home

    require_same_operation_home(request, source.claude_dir if source else None)
    await run_in_db(require_fork_write, request)
    async with AsyncExitStack() as stack:
        if source is None:
            from subagents.managed_launch import workspace_git_snapshot_disabled

            disabled = await asyncio.to_thread(workspace_git_snapshot_disabled, request.working_dir)
            argv = fork_cc_commands.cold_command(request, kind, disable_git_snapshot=disabled)
            cwd = request.working_dir
        else:
            made: list[Path] = []
            stack.push_async_callback(run_off_db, _delete_files, made)
            source, snapshot_id = await run_off_db(_warm_files, source, request.thread_id, made)
            argv = fork_cc_commands.warm_command(source, request, kind, snapshot_id)
            cwd = source.invocation.working_dir or request.working_dir
        spawned_at = time.monotonic()
        process = await _spawn_process(
            argv, cwd=cwd, env=_fork_env(source, request)
        )
        from core.fork_cc_io import communicate_fork

        output = await communicate_fork(
            process,
            request,
            cancel_event,
            on_cold_input,
            on_tool_executor=on_tool_executor,
            kind=kind,
            spawned_at=spawned_at,
        )
        from core.fork_cc_limit import record_fork_limit

        # Recorded before the outcome is decided, so a held input finds its verdict.
        unrecorded = await record_fork_limit(output.stdout, request.vendor_account_receipt, request.target.catalog_id)
        try:
            if output.truncated:
                return fork_cc_result.result(output.stdout, truncated=True, kind=kind)
            diagnostic = output.failure or fork_cc_result.process_diagnostic(output.stderr, process.returncode, kind=kind)
            return fork_cc_result.result_after_process(
                output.stdout, diagnostic, process.returncode, kind=kind, input_note=output.input_note,
            )
        except ProviderForkRejected as error:
            if unrecorded is None or type(error) is not ProviderForkRejected:
                raise
            raise ProviderForkRejected(f"{error} ({unrecorded})") from error
