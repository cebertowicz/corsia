"""Start one Claude Code subagent child process."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import partial

import subagents.cc_trust as cc_trust
from core.turn_core import BOOT_EPOCH
from infra.database import get_db
from infra.db_async import run_in_db, run_read
from infra.thread_driver import InputAdmission, admit_input, admit_within
from infra.thread_driver_types import InputWrite
from infra.thread_input_types import ClaimedBatch
from infra.time import utc_now_iso
from infra.turn_claim import run_claiming
from llm.resolution import ExecutionTarget
from registry.cc_session import notify_cc_session, persist_cc_session
from subagents.cc_accept import require_owned_accept_db
from subagents.cc_invocation import CONFINEMENT_NONE, permission_mode_for
from subagents.cc_runtime_events import _make_on_event
from subagents.cc_runtime_helpers import (
    _validate_working_dir,
)
from subagents.cc_runtime_lifecycle import (
    finalize,
    handle_process_exit,
    settle_and_finalize_retired_live,
)
from subagents.cc_runtime_markers import (
    broadcast_subagent_marker,
    persist_subagent_marker,
)
from subagents.cc_runtime_quiescence import cleanup_ephemeral_live
from subagents.cc_runtime_state import Broadcast, _LIVE
from subagents.cc_spawn_prepare import CCSpawnRequest, PreparedCCSpawn, prepare_spawn
from subagents.cc_git_snapshot import prepare_session_git_snapshot
from subagents.cc_shutdown import shutdown_one_live
from subagents.cc_stream import CCStreamSession

log = logging.getLogger("subagents.cc_runtime")
#: Records a rule-started worker's id on its start before its first turn can run.
RuleStart = Callable[[str], Awaitable[None]]


def _admit_initial_task(prepared: PreparedCCSpawn, within: InputWrite | None = None) -> InputAdmission:
    """Place a spawned child's initial task in the canonical FIFO and Turn.

    A stop or a restart hold claims no Turn: the task stays queued until the hold ends.
    ``within`` is the caller's own write the task is admitted in.
    """
    request = prepared.request
    admitted_at = utc_now_iso()
    write = admit_input if within is None else partial(admit_within, within)
    admission = write(
        prepared.child_id,
        role="user",
        content=request.task,
        intent="apply_now",
        message_id=str(uuid.uuid4()),
        turn_id=str(uuid.uuid4()),
        boot_epoch=BOOT_EPOCH,
        admitted_at=admitted_at,
        metadata={"cc": True, **prepared.parent_agent_metadata},
        delivery_options={
            "native_mode": "delegation",
            "attachments": [],
            "reasoning_effort": request.effort,
        },
    )
    if admission.batch is None and not admission.held_for_restart:
        raise RuntimeError("fresh Claude Code child did not admit its initial task")
    return admission


async def _deliver_initial_task(
    prepared: PreparedCCSpawn,
    admission: InputAdmission,
) -> None:
    from infra.thread_input_types import FailedInputBatch

    if isinstance(admission.batch, FailedInputBatch):
        from infra.turn_admission_driver import drive_turn_admission

        await drive_turn_admission(admission.batch)
        raise RuntimeError("fresh Claude Code child failed plan admission")
    row = get_db().execute(
        "SELECT * FROM threads WHERE id=?", (prepared.child_id,),
    ).fetchone()
    if row is None:
        raise RuntimeError("spawned Claude Code child disappeared before delivery")
    from infra.thread_execution import execute_claimed_batch

    await execute_claimed_batch(
        admission.batch,
        thread_row=dict(row),
        target=prepared.request.target,
    )


async def _mark_in_parent(prepared: PreparedCCSpawn, admission: InputAdmission) -> None:
    """Show the started child in its parent's chat."""
    parent_id = prepared.request.parent_thread_id
    try:
        marker_id = await run_in_db(
            persist_subagent_marker,
            parent_id,
            prepared.child_id,
            prepared.name,
            None,
        )
    except GeneratorExit:  # discarded, so no await can finish: startup recovery ends the Turn
        raise
    except BaseException as error:  # the process does not own the Turn yet: end it here
        if isinstance(admission.batch, ClaimedBatch):
            from infra.failed_child_admission import settle_failed_batch

            await settle_failed_batch(admission.batch, error)
        raise
    broadcast_subagent_marker(
        parent_id,
        prepared.child_id,
        prepared.name,
        prepared.bcast,
        marker_id,
        None,
    )


async def _start_process(prepared: PreparedCCSpawn, within: InputWrite | None) -> None:
    request = prepared.request
    live = prepared.live
    _validate_working_dir(prepared.working_dir, request.project_id)
    from subagents.harness_tool_bridge import configure_cc_tool_bridge

    mcp_config = configure_cc_tool_bridge(
        live,
        thread_id=prepared.child_id,
        working_dir=prepared.working_dir,
        registry=prepared.tool_registry,
    )
    on_event = _make_on_event(live, prepared.child_id, prepared.bcast, None)

    async def on_exit(code: int | None, stderr: str) -> None:
        await handle_process_exit(
            prepared.child_id, live, code, stderr, prepared.bcast, None,
            finalize_callback=finalize,
        )

    session = CCStreamSession(
        binary=request.binary,
        session_id=prepared.child_id,
        seed_file=live.seed_file,
        mcp_config=mcp_config,
        permission_mode=permission_mode_for(request.confinement),
        confinement=request.confinement,
        working_dir=prepared.working_dir,
        claude_dir=prepared.resolved_claude_dir,
        model=prepared.cc_alias,
        effort=request.effort,
        extra_args=["--max-turns", str(request.max_turns)] if request.max_turns else None,
        on_event=on_event,
        on_exit=on_exit,
        corsia_thread_id=prepared.child_id,
    )
    live.session = session
    await prepare_session_git_snapshot(session, prepared.working_dir)
    _previous_id, session_row = await run_in_db(
        persist_cc_session,
        prepared.child_id,
        prepared.child_id,
        title=prepared.name,
        cwd=prepared.working_dir,
        invocation=session.invocation(),
    )
    await run_read(notify_cc_session, prepared.child_id, prepared.child_id, session_row)
    lock = _LIVE.lock(prepared.child_id)
    async with lock:
        _LIVE.publish(prepared.child_id, live, held=lock)
        await session.start()
        admission = await run_claiming(
            _admit_initial_task, prepared, within, claim_of=lambda committed: committed.batch,
        )
        await _mark_in_parent(prepared, admission)
        if admission.held_for_restart:
            # The stop may already have ended the processes it knew of; the queued task starts its own.
            await shutdown_one_live(prepared.child_id, live)
            return
    await _deliver_initial_task(prepared, admission)


async def _cleanup_failed_start(prepared: PreparedCCSpawn, error: BaseException) -> None:
    live = prepared.live
    child_id = prepared.child_id
    cc_trust.distrust(live)
    cleanup_ephemeral_live(live, thread_id=child_id)
    try:
        if _LIVE.get(child_id) is not live:
            cleanup_ephemeral_live(live, thread_id=child_id)
            return
        terminate = getattr(live.session, "terminate", None)
        if terminate is None:
            log.error("CC %s cannot prove startup process death; retaining guard", child_id)
            return
        try:
            await terminate()
        except BaseException:
            log.exception(
                "CC %s terminate failed during startup cleanup; retaining guard",
                child_id,
            )
            raise
        settled = await settle_and_finalize_retired_live(
            child_id, live, prepared.bcast, None, emit_closed=False
        )
        if not settled and _LIVE.get(child_id) is live:
            log.error("CC %s startup cleanup retained an unsettled guard", child_id)
    except BaseException as cleanup_error:
        if isinstance(error, asyncio.CancelledError):
            log.error(
                "CC %s startup cleanup failed while preserving caller cancellation: %s",
                child_id,
                cleanup_error,
            )
            raise error from cleanup_error
        raise


async def spawn(
    parent_thread_id: str,
    task: str | None,
    *,
    binary: str,
    target: ExecutionTarget,
    working_dir: str | None = None,
    effort: str | None = None,
    title: str | None = None,
    project_id: str | None = None,
    claude_dir: str | None = None,
    broadcast: Broadcast | None = None,
    account_id: str | None = None,
    confinement: str = CONFINEMENT_NONE,
    read_dirs: tuple[str, ...] = (),
    rule_start: RuleStart | None = None,
    max_turns: int | None = None,
    within: InputWrite | None = None,
    db=None,
) -> str:
    """Spawn one Claude Code subagent child thread.

    An ``untrusted`` confinement runs it read-only over ``read_dirs`` from its own
    empty working directory; the caller has already checked those reads.
    ``rule_start(child_id)`` records a rule-started worker before its first turn can run.
    ``within`` is the caller's own write the task is admitted in.
    """
    require_owned_accept_db(db)
    if not task:
        raise ValueError("spawn requires a task")
    request = CCSpawnRequest(
        parent_thread_id, task, binary, target, working_dir, effort, title,
        project_id, claude_dir, broadcast, account_id,
        confinement=confinement, read_dirs=read_dirs, max_turns=max_turns,
    )
    prepared = await prepare_spawn(request, get_db())
    try:
        if rule_start is not None:
            await rule_start(prepared.child_id)
        await _start_process(prepared, within)
        log.info(
            "Spawned CC subagent child=%s from parent=%s",
            prepared.child_id,
            parent_thread_id,
        )
        return prepared.child_id
    except BaseException as error:
        await _cleanup_failed_start(prepared, error)
        raise
