"""Codex turn spawn: start one turn on an app-server, and clean up a spawn that failed."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from core import turn_core
from infra.db_async import run_in_db
from infra.queries import insert_message
from llm.context_window import WindowFacts
from llm.resolution import Harness
from core.turn_core import TerminalSettlement, TurnIdentity
from subagents.codex_runtime_errors import cache_error_marker
from subagents.codex_runtime_support import require_owned_accept_db
from subagents.codex_runtime_event_delivery import (
    arm_delivery_event_barrier as _arm_delivery_event_barrier,
    await_delivery_settlement as _await_delivery_settlement,
    discard_delivery_event_barrier as _discard_delivery_event_barrier,
    fail_delivery_event_barrier as _fail_delivery_event_barrier,
    runtime_event_handler as _make_on_event,
)
from subagents.codex_runtime_terminal import CommittedTerminalFailure, preserve_committed_terminal
from subagents.codex_turn_transitions import (
    configure_spec_app_server_input as _configure_spec_app_server_input,
    maintain_initial_boundary as _maintain_codex_initial_boundary,
    require_open_initial_boundary as _require_open_codex_initial_boundary,
)
from subagents.codex_runtime_state import (
    _APP_SESSIONS, _LIVE, _PROVIDER_CONTEXT_UNTRUSTED, _LiveCodex,
)
from subagents.codex_runtime_spawn import (
    AppServerTurnSpec as _AppServerTurnSpec, checkpoint_replay_id as _checkpoint_replay_id,
    causal_app_server_request as _causal_app_server_request,
    capture_app_server_request as _capture_app_server_request,
    new_app_server_live as _new_app_server_live,
    remember_spawned_turn as _remember_spawned_app_server_turn,
    resolve_app_server_tools as _resolve_app_server_tools,
    reusable_app_session as _reusable_app_session,
    stamp_app_server_context as _stamp_app_server_context,
)
from subagents.codex_spawn_preflight import (
    resolve_spawn_payload as _resolve_spawn_payload, spawn_binary as _spawn_binary,
    spawn_runtime_epoch as _spawn_runtime_epoch,
    validate_transport_model as _validate_codex_transport_model,
)
from subagents.codex_runtime_broadcast import _default_broadcast
from subagents.codex_turn_settlement import (
    _UNVERIFIED_INPUT_DELIVERY_DETAIL, _end_owned_turn, _finish_transport_exit,
    _settle_and_release_delivery_event_barrier, _start_live_turn,
)
from subagents.codex_live_fence import _fence_exact_live, _release_exact_live
from subagents.codex_runtime_retire import _retire_missing_rollout

if TYPE_CHECKING:
    from core.context_payload import PreparedContextPayload
    from subagents.codex_runtime import _InputTerminalSettlement, _PreparedRefresh

log = logging.getLogger(__name__)


async def _accept_app_server_input(
    thread_id: str,
    live: _LiveCodex,
    start_input: Callable[[Callable[[], None], Callable[[], None]], Awaitable[object]],
    *,
    mark_accepted: Callable[[], None] | None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    bcast,
) -> bool:
    """Accept one ``turn/start`` without erasing write-observed ambiguity."""
    ambiguous = False
    write_observed = asyncio.Event()
    _arm_delivery_event_barrier(live)
    def on_ambiguous(_drain_confirmed: bool) -> None:
        nonlocal ambiguous
        ambiguous = True
        live.provider_context_untrusted = True
        if _LIVE.get(thread_id) is not live:
            _PROVIDER_CONTEXT_UNTRUSTED.add(thread_id)
        if mark_ambiguous is not None:
            mark_ambiguous()
        _fail_delivery_event_barrier(thread_id, live)
    try:
        accepted = await _causal_app_server_request(
            start_input, on_ambiguous=on_ambiguous, on_write=write_observed.set,
        )
    except BaseException as exc:
        if not write_observed.is_set() and live.checkpoint_wait_scope.stop_requested:
            _discard_delivery_event_barrier(live)
            raise asyncio.CancelledError(
                "Codex Stop cancelled input before provider write"
            ) from exc
        if getattr(live.session, "_closing", False):
            _discard_delivery_event_barrier(live)
            raise
        if ambiguous:
            if settle_delivery is not None:
                await _await_delivery_settlement(settle_delivery)
            raise
        # A rejected request must not release a surprising pre-response event
        # from a provider that raced its own negative acknowledgement.
        _discard_delivery_event_barrier(live)
        raise
    if accepted is not True:
        if write_observed.is_set():
            on_ambiguous(False)
            if settle_delivery is not None:
                await _await_delivery_settlement(settle_delivery)
        _discard_delivery_event_barrier(live)
        if getattr(live.session, "_closing", False):
            raise RuntimeError("Codex app-server terminated during input acceptance")
        return False
    if mark_accepted is not None:
        mark_accepted()
    await _settle_and_release_delivery_event_barrier(thread_id, live, settle_delivery)
    return True


async def _spawn_turn(
    thread_id: str,
    text: str,
    *,
    successor_turn_id: str,
    current_input_message_id: str | None = None,
    codex_thread_id: str | None = None,
    binary: str | None = None,
    model: str | None = None,
    catalog_model_id: str | None = None,
    windows: WindowFacts = WindowFacts(None, None),
    expected_reported_model: str | None = None,
    harness: Harness = "codex",
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    working_dir: str | None = None,
    project_id: str | None = None,
    effort: str | None = None,
    broadcast=None,
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
    continuing_wait_scope: object | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    media_projection=None,
    db=None,
    held_lock: asyncio.Lock,
) -> TurnIdentity | None:
    require_owned_accept_db(db)
    binary = _spawn_binary(binary, db)
    payload = await run_in_db(_resolve_spawn_payload,
        thread_id=thread_id, text=text,
        current_input_message_id=current_input_message_id, codex_thread_id=codex_thread_id,
        catalog_model_id=catalog_model_id, transport_model=model,
        expected_reported_model=expected_reported_model, harness=harness,
        manifest_turn_id=successor_turn_id, context_window=windows.effective,
        prepared_context=prepared_context,
        working_dir=working_dir, project_id=project_id,
        db=None,
    )
    return await _spawn_app_server_turn(
        thread_id, payload.provider_text,
        current_user_text=text,
        successor_turn_id=successor_turn_id,
        codex_thread_id=codex_thread_id,
        binary=binary,
        working_dir=working_dir,
        project_id=project_id,
        effort=effort,
        broadcast=broadcast,
        context_snapshot=payload.reconstruction.snapshot.to_dict(),
        continuity_accounting=payload.continuity_accounting,
        history_items=payload.history_items,
        tool_registry=payload.tool_registry,
        dynamic_tools=payload.dynamic_tools,
        model=model,
        catalog_model_id=catalog_model_id,
        runtime_context_epoch=_spawn_runtime_epoch(prepared_context, thread_id, db),
        windows=windows,
        expected_reported_model=expected_reported_model,
        harness=harness,
        mark_accepted=mark_accepted, mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        continuing_wait_scope=continuing_wait_scope,
        preadmitted_turn=preadmitted_turn,
        media_projection=media_projection,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
        client_message_id=current_input_message_id, db=db, held_lock=held_lock,
    )


async def _finish_failed_app_server_spawn(
    thread_id: str,
    live: _LiveCodex,
    session,
    exc: BaseException,
    bcast,
    *,
    db,
    held_lock: asyncio.Lock,
    terminalize: bool,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
) -> None:
    """Settle admitted input and retire its exact runtime before successor drive."""
    from subagents.codex_app_server_errors import CodexAppServerError

    outcome = "cancelled" if isinstance(exc, asyncio.CancelledError) else "error"
    if settle_delivery_terminal is not None:
        await settle_delivery_terminal(outcome, turn_core.terminal_error_detail(exc) or None)
    if live.input_delivery_unproven:
        _capture_app_server_request(live, session)
        if _LIVE.get(thread_id) is live and session is not None:
            _APP_SESSIONS[thread_id] = session
    elif live.session is not None and not await _fence_exact_live(thread_id, live):
        raise RuntimeError("Codex failed admission could not fence its exact runtime") from exc
    _discard_delivery_event_barrier(live)
    terminal = None
    if terminalize:
        detail = _UNVERIFIED_INPUT_DELIVERY_DETAIL if live.input_delivery_unproven else turn_core.terminal_error_detail(exc)
        try:
            terminal = await _end_owned_turn(
                thread_id, live, live.corsia_turn, outcome,
                error=detail, bcast=bcast, source="codex-app-server:input-rejected",
                marker=cache_error_marker(exc, thread_id, live.corsia_turn, bcast, db, insert_message, log), defer_drive=True, failed_start=True,
            )
        except CommittedTerminalFailure:
            if not live.input_delivery_unproven:
                _release_exact_live(thread_id, live)
            raise
    with preserve_committed_terminal(terminal):
        if not live.input_delivery_unproven:
            _release_exact_live(thread_id, live)
        if isinstance(exc, CodexAppServerError) and exc.is_missing_thread_rollout:
            await _retire_missing_rollout(thread_id, live, db=db, held_lock=held_lock)
    if isinstance(terminal, TerminalSettlement):
        raise CommittedTerminalFailure(terminal, exc) from exc


async def _accept_spec_app_server_input(
    spec: _AppServerTurnSpec, live: _LiveCodex, start_input, bcast,
) -> bool:
    return await _accept_app_server_input(
        spec.thread_id, live, start_input,
        mark_accepted=spec.mark_accepted, mark_ambiguous=spec.mark_ambiguous,
        settle_delivery=spec.settle_delivery, bcast=bcast,
    )


async def _run_app_server_turn(spec: _AppServerTurnSpec) -> TurnIdentity | None:
    require_owned_accept_db(spec.db)
    bcast = spec.broadcast or _default_broadcast
    session = await _reusable_app_session(spec.thread_id)
    tool_registry, dynamic_tools = _resolve_app_server_tools(
        session, working_dir=spec.working_dir, tool_registry=spec.tool_registry,
        dynamic_tools=spec.dynamic_tools,
    )
    exact_model = _validate_codex_transport_model(spec.model)
    live = _new_app_server_live(
        session,
        codex_thread_id=spec.codex_thread_id,
        model=spec.model,
        catalog_model_id=spec.catalog_model_id,
        runtime_context_epoch=spec.runtime_context_epoch,
        windows=spec.windows,
        expected_reported_model=spec.expected_reported_model,
        context_snapshot=spec.context_snapshot,
        harness=spec.harness,
        continuity_accounting=spec.continuity_accounting,
        continuing_wait_scope=spec.continuing_wait_scope,
    )
    on_event = _make_on_event(
        live, spec.thread_id, bcast, _checkpoint_replay_id(spec.prepared_context))
    async def on_exit(code: int | None, stderr: str) -> None:
        await _finish_transport_exit(
            spec.thread_id, live, session, code, stderr, bcast,
        )
    _LIVE.publish(spec.thread_id, live, held=spec.held_lock)
    try:
        turn_id = await _start_live_turn(
            spec.thread_id, live, spec.text,
            successor_turn_id=spec.successor_turn_id,
            bcast=bcast,
            preadmitted_turn=spec.preadmitted_turn,
            transfer_delivery_to_turn=(
                spec.transfer_delivery_to_turn if spec.continuing_wait_scope is None else None
            ),
        )
        session, start_input = await _configure_spec_app_server_input(
            session, live, spec, exact_model=exact_model,
            tool_registry=tool_registry, dynamic_tools=dynamic_tools,
            on_event=on_event, on_exit=on_exit,
        )
        resumed = await _maintain_codex_initial_boundary(spec, live)
        _require_open_codex_initial_boundary(resumed, live)
        if resumed is not None:
            return resumed
        accepted = await _accept_spec_app_server_input(spec, live, start_input, bcast)
        if not accepted:
            raise RuntimeError("Codex did not confirm a provider turn")
        _stamp_app_server_context(session, spec)
        if _LIVE.get(spec.thread_id) is live:
            _APP_SESSIONS[spec.thread_id] = session
        _capture_app_server_request(live, session)
    except CommittedTerminalFailure:
        raise
    except BaseException as exc:
        if live.checkpoint_wait_scope.stop_requested:
            if spec.settle_delivery_terminal is not None:
                await spec.settle_delivery_terminal("cancelled", str(exc) or None)
            raise
        await _finish_failed_app_server_spawn(
            spec.thread_id,
            live,
            session,
            exc,
            bcast,
            db=spec.db, held_lock=spec.held_lock,
            terminalize=live.corsia_turn is not None,
            settle_delivery_terminal=spec.settle_delivery_terminal,
        )
        raise
    _remember_spawned_app_server_turn(spec, live, session)
    return turn_id


async def _spawn_app_server_turn(
    thread_id: str,
    provider_text: str,
    *,
    current_user_text: str,
    successor_turn_id: str,
    codex_thread_id: str | None,
    binary: str,
    working_dir: str | None,
    broadcast,
    project_id: str | None = None,
    effort: str | None = None,
    context_snapshot: dict | None = None,
    continuity_accounting=None,
    history_items: tuple[dict[str, object], ...] = (),
    tool_registry=None,
    dynamic_tools: tuple[dict[str, object], ...] | None = None,
    model: str | None = None,
    catalog_model_id: str | None = None,
    runtime_context_epoch: int = 0,
    windows: WindowFacts = WindowFacts(None, None),
    expected_reported_model: str | None = None,
    harness: Harness = "codex",
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
    continuing_wait_scope: object | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    media_projection=None,
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    client_message_id: str | None = None,
    db=None,
    held_lock: asyncio.Lock,
) -> TurnIdentity | None:
    spec = _AppServerTurnSpec(
        thread_id=thread_id, text=provider_text,
        current_user_text=current_user_text, successor_turn_id=successor_turn_id,
        codex_thread_id=codex_thread_id, binary=binary, working_dir=working_dir,
        broadcast=broadcast, project_id=project_id, effort=effort,
        context_snapshot=context_snapshot, continuity_accounting=continuity_accounting,
        history_items=history_items,
        tool_registry=tool_registry, dynamic_tools=dynamic_tools, model=model,
        catalog_model_id=catalog_model_id, runtime_context_epoch=runtime_context_epoch,
        windows=windows, expected_reported_model=expected_reported_model, harness=harness,
        mark_accepted=mark_accepted, mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery, client_message_id=client_message_id,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        continuing_wait_scope=continuing_wait_scope, preadmitted_turn=preadmitted_turn,
        media_projection=media_projection, prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context, db=db, held_lock=held_lock,
    )
    return await _run_app_server_turn(spec)
