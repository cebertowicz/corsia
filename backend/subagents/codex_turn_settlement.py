"""Codex turn terminal settlement: starting, ending and settling one live turn, and its exit paths."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from core import turn_core
from core.plan_turn_end import ending_with_turn_end
from core.stop_causes import PlanLimitStop
from subagents import completed_tool_terminal as _tool_terminal
from core.turn_core import (
    TerminalSettlement, TurnIdentity, TurnTerminalResult, bind_preadmitted_turn,
    commit_turn_terminal, persist_turn_start_bound,
)
from core.turn_activity import turn_activity_frame
from infra.failed_child_admission import failed_child_hook
from subagents.codex_runtime_support import require_owned_accept_db, async_method as _async_method
from subagents.codex_runtime_events import record_terminal_marker, settle_missing_tool_results
from subagents.codex_runtime_event_delivery import (
    await_delivery_settlement as _await_delivery_settlement,
    fail_delivery_event_barrier as _fail_delivery_event_barrier,
    release_delivery_event_barrier as _release_delivery_event_barrier,
)
from subagents.codex_runtime_terminal import (
    UNSETTLED_AT_TERMINAL as _UNSETTLED_AT_TERMINAL, CommittedTerminalFailure,
    claim_live_terminal as _claim_live_terminal, preserve_committed_terminal,
    publish_claimed_terminal as _publish_claimed_terminal,
)
from subagents.codex_runtime_state import (
    _LIVE, _LiveCodex, dead_generation_ready_for_settlement, mark_provider_context_untrusted,
    retire_exited_generation as _retire_exited_generation,
)
from subagents.codex_runtime_broadcast import _default_broadcast, _surface_exit_error

_UNVERIFIED_INPUT_DELIVERY_DETAIL = (
    "Codex input delivery could not be verified; provider output was discarded."
)

_DYNAMIC_TOOL_DRAIN_TIMEOUT_S = 30.0


async def _start_live_turn(
    thread_id: str,
    live: _LiveCodex,
    text: str,
    *,
    successor_turn_id: str,
    bcast,
    db=None,
    preadmitted_turn: TurnIdentity | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
) -> TurnIdentity:
    require_owned_accept_db(db)

    def _bind_turn(identity: TurnIdentity) -> None:
        live.last_assistant_message_id = live.open_tool_step_id = None
        live.reset_step_text()
        live.thinking_provenance = None
        live.last_text = ""
        live.turn_has_assistant_row = False
        live.dropped_line_this_turn = False
        live.corsia_turn = identity
        if live.session is not None:
            setattr(live.session, "corsia_turn_identity", identity)

    def _unbind_turn(identity: TurnIdentity) -> None:
        if live.corsia_turn == identity:
            live.corsia_turn = None
        if (
            live.session is not None
            and getattr(live.session, "corsia_turn_identity", None) == identity
        ):
            setattr(live.session, "corsia_turn_identity", None)

    if preadmitted_turn is not None:
        if preadmitted_turn.turn_id != successor_turn_id:
            raise ValueError("preadmitted Codex Turn does not match successor_turn_id")
        identity = preadmitted_turn
        await bind_preadmitted_turn(thread_id, identity, _bind_turn, _unbind_turn)
    else:
        identity = await persist_turn_start_bound(
            successor_turn_id, thread_id, live.model or "codex", text,
            _bind_turn, _unbind_turn,
        )
    if transfer_delivery_to_turn is not None:
        transfer_delivery_to_turn()
    bcast(thread_id, await turn_activity_frame(thread_id, identity))
    return identity


async def _end_owned_turn(
    thread_id: str,
    live: _LiveCodex,
    identity: TurnIdentity | None,
    outcome: str,
    *,
    bcast,
    source: str | None = None,
    error: str | BaseException | None = None,
    marker: Callable[[], Awaitable[str | None]] | None = None,
    marker_is_context_owner: bool = False,
    terminal_type: str = "turn_complete",
    db=None,
    defer_drive: bool = False,
    failed_start: bool = False,  # with defer_drive: tell a delegated worker's owner
) -> TurnTerminalResult | TerminalSettlement:
    """Settle tool results, commit this exact Turn, then publish its terminal."""
    if identity is None:
        if live.tool_step_ids:
            raise RuntimeError(
                f"Codex live {thread_id!r} owes tool results with no Turn to end"
            )
        return TurnTerminalResult.CONFLICTING_TERMINAL
    await _tool_terminal.settle_codex_results(thread_id, live, identity, error, bcast, db)
    await _settle_live_tool_debt(thread_id, live, bcast)
    if not defer_drive:
        terminal = await _claim_live_terminal(
            live, outcome, error, db,
            identity=identity,
        )
    else:
        assert db is None, "deferred Codex terminal requires its own transaction"

        terminal = await commit_turn_terminal(
            identity.turn_id, outcome, error,
            quarantine=_UNSETTLED_AT_TERMINAL if (
                outcome != "cancelled" or live.input_delivery_unproven
            ) else None,
            admission_failure_hook=failed_child_hook(error) if (
                failed_start and outcome == "error" and not live.input_delivery_unproven) else None,
        )
    result = terminal.result if isinstance(terminal, TerminalSettlement) else terminal
    if result is not TurnTerminalResult.APPLIED:
        return terminal
    with preserve_committed_terminal(terminal):
        marker_id = await marker() if marker is not None else None
        if source is not None:
            await _publish_claimed_terminal(
                thread_id=thread_id, live=live, identity=identity, bcast=bcast,
                source=source, marker_id=marker_id,
                marker_is_context_owner=marker_is_context_owner,
                terminal_type=terminal_type, db=db, stop_error=error,
            )
    return terminal


async def _finish_rejected_input(
    thread_id: str,
    live: _LiveCodex,
    identity: TurnIdentity | None,
    error: str,
    bcast,
) -> TurnTerminalResult:
    """Terminalize and publish one definitively rejected provider input."""
    return await _end_owned_turn(
        thread_id,
        live,
        identity,
        "error",
        error=error,
        bcast=bcast,
        source="codex-app-server:input-rejected",
    )


async def _finish_unverified_input_delivery(
    thread_id: str,
    live: _LiveCodex,
    identity: TurnIdentity | None,
    bcast,
) -> TurnTerminalResult:
    """Close a turn whose provider write cannot be causally proved.

    The provider may still emit late events, but its triggering user row stays
    undelivered.  Those events cannot become CORSIA history; leaving the turn
    active while waiting for them would strand the thread if they never arrive.
    """
    if identity is None:
        return TurnTerminalResult.CONFLICTING_TERMINAL
    if live.tool_step_ids:
        session = live.session
        revoke = getattr(session, "revoke_dynamic_tool_admission", None)
        wait_idle = _async_method(session, "wait_dynamic_tool_requests_idle")
        if not callable(revoke) or wait_idle is None:
            raise RuntimeError(
                f"Codex unverified terminal for {thread_id} cannot fence tool debt"
            )
        revoke()
        await asyncio.wait_for(
            wait_idle(),
            timeout=_DYNAMIC_TOOL_DRAIN_TIMEOUT_S,
        )
        await asyncio.wait_for(
            live.tools_settled.wait(),
            timeout=_DYNAMIC_TOOL_DRAIN_TIMEOUT_S,
        )
        if _LIVE.get(thread_id) is not live or live.corsia_turn != identity:
            raise RuntimeError(
                f"Codex unverified terminal for {thread_id} lost exact ownership"
            )
        if live.tool_step_ids:
            raise RuntimeError(
                f"Codex unverified terminal for {thread_id} retained tool debt"
            )
    return await _end_owned_turn(
        thread_id,
        live,
        identity,
        "error",
        error=_UNVERIFIED_INPUT_DELIVERY_DETAIL,
        bcast=bcast,
        source="codex-app-server:input-delivery-unverified",
    )


async def _finish_process_exit(
    thread_id: str,
    live: _LiveCodex,
    code: int | None,
    stderr: str | BaseException,
    bcast,
    db=None,
    *,
    defer_drive: bool = False,
) -> TurnTerminalResult | TerminalSettlement:
    identity = live.corsia_turn
    detail = _tool_terminal.exit_detail(
        stderr, code, "Codex", live.tool_boundary_violation_recorded,
    )
    async def marker() -> str | None:
        """The exit's user-visible record, unless a boundary marker owns it."""
        if live.tool_boundary_marker_id is not None:
            return live.tool_boundary_marker_id
        return _surface_exit_error(
            thread_id,
            code,
            detail,
            bcast,
            db,
            identity,
            terminal_applied=True,
            emit_terminal=False,
        )

    retained = _tool_terminal.retained_error(stderr, detail)
    return await ending_with_turn_end(_end_owned_turn(
        thread_id, live, identity, "error",
        error=retained, bcast=bcast,
        source="codex-app-server:transport-exit",
        marker=marker,
        # cc_error rows are WS anchors, not eligible context owners.
        marker_is_context_owner=False,
        db=db,
        defer_drive=defer_drive,
    ), CommittedTerminalFailure, thread_id, identity, str(retained), db)


async def _settle_exited_generation(
    thread_id: str, live: _LiveCodex, session, code: int | None,
    stderr: str | BaseException, bcast,
) -> tuple[TerminalSettlement | None, BaseException | None]:
    try:
        terminal = await _finish_process_exit(
            thread_id, live, code, stderr, bcast, defer_drive=True,
        )
        publication_error = None
    except CommittedTerminalFailure as failure:
        terminal, publication_error = failure.settlement, failure.publication_error
    _retire_exited_generation(thread_id, live, session)
    return terminal if isinstance(terminal, TerminalSettlement) else None, publication_error


async def settle_dead_live_generation_if_observed(
    thread_id: str, *, retiring: _LiveCodex | None = None, error: str | BaseException = "",
) -> bool:
    """Terminalize one exact dead app-server owner outside its transition lock."""
    async with _LIVE.lock(thread_id):
        if (observed := dead_generation_ready_for_settlement(thread_id, retiring=retiring)) is None:
            return False
        live, session, returncode = observed
        settlement, publication_error = await _settle_exited_generation(
            thread_id, live, session, returncode, error, _default_broadcast)
    if settlement is not None: await turn_core.drive_turn_settlement(settlement)
    if publication_error is not None: raise publication_error
    return True


async def _finish_interrupted_turn(
    thread_id: str,
    live: _LiveCodex,
    cause: str,
    bcast, db=None,
    *,
    create_marker: bool = True,
    defer_drive: bool = False,
    stop_error: PlanLimitStop | None = None,
) -> TurnTerminalResult | TerminalSettlement:
    async def marker(identity: TurnIdentity | None = live.corsia_turn) -> str | None:
        assert identity is not None
        return await record_terminal_marker(
            thread_id,
            "",
            {
                "codex": True,
                "type": "result",
                "is_error": False,
                "stop_reason": "interrupted",
                "interrupted": True, "cause": cause, "turn_id": identity.turn_id,
            },
            bcast,
            db,
        )
    terminal_source = "codex-app-server:hard-interrupt" if create_marker else f"codex-app-server:lifecycle-{cause}"
    terminal_type = "turn_cancelled" if cause == "stop_requested" else "turn_complete"
    return await _end_owned_turn(
        thread_id,
        live,
        live.corsia_turn, "cancelled", error=stop_error,
        bcast=bcast,
        source=terminal_source,
        marker=marker if create_marker else None,
        marker_is_context_owner=True,
        terminal_type=terminal_type,
        db=db,
        defer_drive=defer_drive,
    )


async def _settle_and_release_delivery_event_barrier(
    thread_id: str,
    live: _LiveCodex,
    settle_delivery: Callable[[], Awaitable[None]] | None,
) -> None:
    """Settle input proof, then release any early app-server notifications."""
    try:
        if settle_delivery is not None:
            await _await_delivery_settlement(settle_delivery)
    except BaseException:
        _fail_delivery_event_barrier(thread_id, live)
        raise
    await _release_delivery_event_barrier(live)


async def _quarantine_provider_context(
    thread_id: str,
    live: _LiveCodex,
) -> bool:
    """Quarantine reuse handles only while this exact live still owns them."""
    if _LIVE.get(thread_id) is not live:
        return False
    live.provider_context_untrusted = True
    mark_provider_context_untrusted(thread_id)
    return True


async def _settle_live_tool_debt(
    thread_id: str,
    live: _LiveCodex,
    bcast,
) -> None:
    """Settle one live turn's exact durable tool debt before terminalization."""
    if not live.tool_step_ids:
        live.tools_settled.set()
        return
    identity = live.corsia_turn
    if identity is None:
        raise RuntimeError(
            f"Codex live {thread_id!r} has tools without a turn identity"
        )

    await settle_missing_tool_results(
        live=live,
        thread_id=thread_id,
        identity=identity,
        bcast=bcast,
    )
    if live.tool_step_ids or not live.tools_settled.is_set():
        raise RuntimeError(
            f"Codex live {thread_id!r} retained tool debt after settlement"
        )


async def _finish_transport_exit(
    thread_id: str,
    live: _LiveCodex,
    session,
    code: int | None,
    stderr: str | BaseException,
    bcast,
) -> None:
    if live.tool_step_ids and _LIVE.get(thread_id) is live:
        await _quarantine_provider_context(thread_id, live)
    settlement, publication_error = await _settle_exited_generation(
        thread_id, live, session, code, stderr, bcast,
    )
    if settlement is not None: await turn_core.drive_turn_settlement(settlement)
    if publication_error is not None: raise publication_error
