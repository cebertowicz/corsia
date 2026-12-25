"""Codex CLI/runtime bridge for CORSIA chat threads."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from core import turn_core
from llm.resolution import ExecutionTarget
from core.turn_core import (
    TurnIdentity,
    persist_turn_terminal as persist_turn_terminal,
)
from subagents.codex_runtime_errors import (
    CodexLiveTurnBusy,
    CodexPreparedContextStale,
)
from subagents.codex_runtime_support import require_owned_accept_db
from subagents.codex_retirement import retire_if_current as retire_if_current
from subagents.codex_runtime_event_delivery import (
    arm_delivery_event_barrier as _arm_delivery_event_barrier,
    await_delivery_settlement as _await_delivery_settlement,
    discard_delivery_event_barrier as _discard_delivery_event_barrier,
    fail_delivery_event_barrier as _fail_delivery_event_barrier,
    release_delivery_event_barrier as _release_delivery_event_barrier,  # noqa: F401 — seam: codex_turn_transitions reads runtime._release_delivery_event_barrier at call time
)
from subagents.codex_runtime_terminal import (
    CommittedTerminalFailure,
    finish_interrupted_if_still_owned as _finish_interrupted_if_still_owned,  # noqa: F401 — seam: codex_turn_transitions reads runtime._finish_interrupted_if_still_owned at call time
)
from subagents.codex_destination import (
    resolve_prepared_codex_context as _resolve_prepared_codex_context,
)
from subagents.codex_runtime_config import (
    CodexConnectionUnavailable as CodexConnectionUnavailable,
    ensure_connection_available as ensure_connection_available,
)
from subagents.codex_turn_transitions import (
    resume_same_turn_after_checkpoint as resume_same_turn_after_checkpoint,
    stop as stop,
)
from subagents.codex_runtime_state import (
    _APP_SESSIONS,
    _CODEX_THREADS,
    _DEAD,
    _LIVE,
    _PROVIDER_CONTEXT_UNTRUSTED,
    _LiveCodex,
    current_handle_fingerprint,
)
from subagents.codex_runtime_spawn import (
    causal_app_server_request as _causal_app_server_request,
    capture_app_server_request as _capture_app_server_request,
)
from subagents.codex_runtime_support import (
    async_method as _async_method,
    exact_stop_live as _exact_stop_live,  # noqa: F401 — seam: codex_turn_transitions reads runtime._exact_stop_live at call time
    has_prior_messages as has_prior_messages,
    is_stale_stop_live as _is_stale_stop_live,  # noqa: F401 — seam: codex_turn_transitions reads runtime._is_stale_stop_live at call time
    request_exact_stop as _request_exact_stop,  # noqa: F401 — seam: codex_turn_transitions reads runtime._request_exact_stop at call time
    restore_thread_id as _restore_thread_id,
    set_aside_closing_session as _set_aside_closing_session,
    working_dir_for_reconstruction as _working_dir_for_reconstruction,
)
from subagents.codex_runtime_broadcast import _default_broadcast
from subagents.codex_turn_settlement import (
    _finish_unverified_input_delivery, _settle_and_release_delivery_event_barrier,
)
from subagents.codex_runtime_retire import (
    _mark_dead_locked, _retire_locked,
    _shutdown_idle_app_owner, _shutdown_live_owner, _shutdown_set_aside_sessions,
)
from subagents.codex_turn_spawn import _spawn_turn

if TYPE_CHECKING:
    from core.context_payload import PreparedContextPayload

_PreparedRefresh = Callable[[], Awaitable["PreparedContextPayload"]]
_InputTerminalSettlement = Callable[[str, str | BaseException | None], Awaitable[None]]

log = logging.getLogger(__name__)


async def steer_restart_pending(
    thread_id: str,
    expected_turn_id: str,
    message: str,
) -> bool:
    """Steer one exact live Codex turn with restart control."""
    async with _LIVE.lock(thread_id):
        live = _LIVE.get(thread_id)
        if (
            live is None
            or live.corsia_turn is None
            or live.corsia_turn.turn_id != expected_turn_id
        ):
            return False
        steer = _async_method(live.session, "steer")
        if steer is None:
            return False
        return bool(await steer(message))


async def capture_retirement_owner(thread_id: str):
    """Freeze the exact reusable Codex owner under its transition lock."""
    lock = _LIVE.lock(thread_id)
    async with lock:
        owner = current_handle_fingerprint(thread_id)
        if owner is None:
            await _restore_thread_id(
                thread_id,
                None,
                validate_tool_surface=False,
            )
            owner = current_handle_fingerprint(thread_id)
        return owner


async def retarget_if_current(
    thread_id: str,
    *,
    expected_owner,
    target: ExecutionTarget,
    runtime_context_epoch: int,
) -> bool:
    """Keep the captured Codex thread and select its next-turn model."""
    if target.harness != "codex":
        raise ValueError("Codex continuation cannot target another harness")
    lock = _LIVE.lock(thread_id)
    async with lock:
        current_owner = current_handle_fingerprint(thread_id)
        if expected_owner is None or current_owner != expected_owner:
            return False
        live = _LIVE.get(thread_id)
        session = live.session if live is not None else _APP_SESSIONS.get(thread_id)
        if session is not None:
            session.model = target.transport_model
            session.catalog_model_id = target.catalog_id
            session.expected_reported_model = target.expected_reported_model
            session.provider_reported_model = None
            session.runtime_context_epoch = runtime_context_epoch
        if live is not None:
            live.model = target.transport_model
            live.catalog_model_id = target.catalog_id
            live.harness = target.harness
            live.expected_reported_model = target.expected_reported_model
            live.provider_reported_model = None
            live.runtime_context_epoch = runtime_context_epoch
        return True


def is_live(thread_id: str) -> bool:
    return thread_id in _LIVE


def has_pending_or_live(thread_id: str) -> bool:
    """Return whether a Codex transition or callback-capable handle exists."""
    lock = _LIVE.existing_lock(thread_id)
    return (
        thread_id in _LIVE
        or thread_id in _APP_SESSIONS
        or (lock is not None and lock.locked())
    )


async def has_thread_id(thread_id: str, db=None) -> bool:
    """Return whether Codex has a live or persisted provider thread.

    The untrusted flag describes OUR view of the local process, not the
    existence of the provider's thread. Returning False for it reported "no
    handle" for a thread that was resumable, which is what forced a cold
    rebuild on every send after a provider compaction.
    """
    session = _APP_SESSIONS.get(thread_id)
    codex_thread_id = _CODEX_THREADS.get(thread_id) or getattr(session, "codex_thread_id", None)
    if codex_thread_id:
        _CODEX_THREADS[thread_id] = str(codex_thread_id)
        return True
    return bool(await _restore_thread_id(thread_id, db))


async def _live_provider_text(
    thread_id: str,
    text: str,
    live: _LiveCodex,
    *,
    catalog_model_id: str | None,
    prepared_context: PreparedContextPayload | None,
    refresh_prepared_context: _PreparedRefresh | None,
) -> str:
    prepared_context, destination = await _resolve_prepared_codex_context(
        thread_id,
        target_catalog_id=catalog_model_id or "",
        current_user_text=text,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
    )
    if prepared_context is not None:
        live.runtime_context_epoch = prepared_context.runtime_context_epoch
        if live.session is not None:
            live.session.runtime_context_epoch = live.runtime_context_epoch
    return destination.provider_text if destination is not None else text


def _live_model_switch_requested(
    live: _LiveCodex,
    *,
    model: str | None,
    expected_reported_model: str | None,
    preadmitted_turn: TurnIdentity | None,
) -> bool:
    return bool(
        preadmitted_turn is not None
        or (model and live.model != model)
        or (
            expected_reported_model is not None
            and live.expected_reported_model not in (None, expected_reported_model)
        )
        or (
            expected_reported_model is not None
            and live.provider_reported_model not in (None, expected_reported_model)
        )
    )


def _accept_ambiguous_live_steer(
    thread_id: str,
    live: _LiveCodex,
    session,
    state: dict[str, bool],
    mark_ambiguous: Callable[[], None] | None,
    _drain_confirmed: bool,
) -> None:
    state["ambiguous"] = True
    live.provider_context_untrusted = True
    if _LIVE.get(thread_id) is not live:
        _PROVIDER_CONTEXT_UNTRUSTED.add(thread_id)
    _capture_app_server_request(live, session)
    if mark_ambiguous is not None:
        mark_ambiguous()
    _fail_delivery_event_barrier(thread_id, live)


async def _steer_live_input(
    thread_id: str,
    live: _LiveCodex,
    provider_text: str,
    *,
    media_projection,
    bind_input_turn: Callable[[str, str | None], Awaitable[None]],
    mark_accepted: Callable[[], None] | None,
    mark_ambiguous: Callable[[], None] | None,
    settle_delivery: Callable[[], Awaitable[None]] | None,
    bcast,
    client_message_id: str | None = None,
) -> bool:
    from functools import partial
    from subagents.codex_app_server import CodexAppServerError

    session = live.session
    steer = _async_method(session, "steer")
    if steer is None:
        log.warning(
            "codex_runtime: thread %s has a live turn without steer support", thread_id,
        )
        return False
    await bind_input_turn(live.corsia_turn.turn_id, None)
    state = {"ambiguous": False}
    _arm_delivery_event_barrier(live)

    async def steer_input(on_write, on_drain):
        kwargs = {"on_write_observed": on_write, "on_drain_confirmed": on_drain}
        optional = {"media_projection": media_projection, "client_message_id": client_message_id}
        kwargs.update({key: value for key, value in optional.items() if value is not None})
        return await steer(provider_text, **kwargs)

    try:
        steered = await _causal_app_server_request(
            steer_input,
            on_ambiguous=partial(
                _accept_ambiguous_live_steer,
                thread_id,
                live,
                session,
                state,
                mark_ambiguous,
            ),
        )
        if steered is True:
            if mark_accepted is not None:
                mark_accepted()
            await _settle_and_release_delivery_event_barrier(
                thread_id, live, settle_delivery,
            )
            return True
        _discard_delivery_event_barrier(live)
    except BaseException as exc:
        if state["ambiguous"] or live.input_delivery_unproven:
            if state["ambiguous"] and settle_delivery is not None:
                await _await_delivery_settlement(settle_delivery)
            await _finish_unverified_input_delivery(
                thread_id,
                live,
                live.corsia_turn,
                bcast,
            )
            raise
        _discard_delivery_event_barrier(live)
        if isinstance(exc, asyncio.CancelledError):
            raise
        if not isinstance(exc, CodexAppServerError) or not exc.is_not_steerable:
            raise
        log.warning(
            "codex_runtime: live turn for %s rejected steer as stale/not steerable: %s",
            thread_id, exc,
        )
    return False


# A declined steer preserves the live turn; terminal promotion owns its successor.
# Explicit Stop is destructive, so surface busy instead of a misleading ``None``.
async def _feed_live(
    thread_id: str,
    text: str,
    *,
    successor_turn_id: str,
    media_projection=None,
    current_input_message_id: str | None = None,
    bind_input_turn: Callable[[str, str | None], Awaitable[None]],
    project_id: str | None = None,
    binary: str | None = None,
    model: str | None = None,
    catalog_model_id: str | None = None,
    expected_reported_model: str | None = None,
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    effort: str | None = None,
    broadcast=None,
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    db=None,
) -> TurnIdentity | None:
    require_owned_accept_db(db)
    bcast = broadcast or _default_broadcast
    live = _LIVE.get(thread_id)
    if live is not None and live.provider_context_untrusted:
        log.warning(
            "codex_runtime: refusing input for quarantined runtime %s",
            thread_id,
        )
        return None
    if live is None or live.corsia_turn is None:
        log.error(
            "codex_runtime: refusing live input without a bound CORSIA Turn %s",
            thread_id,
        )
        return None
    provider_text = await _live_provider_text(
        thread_id,
        text,
        live,
        catalog_model_id=catalog_model_id,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
    )
    if _async_method(live.session, "steer") is None:
        log.warning("codex_runtime: live thread %s has no steer support", thread_id)
        return None
    switching_model = _live_model_switch_requested(
        live,
        model=model,
        expected_reported_model=expected_reported_model,
        preadmitted_turn=preadmitted_turn,
    )
    if not switching_model and await _steer_live_input(
        thread_id,
        live,
        provider_text,
        media_projection=media_projection,
        bind_input_turn=bind_input_turn,
        mark_accepted=mark_accepted,
        mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        bcast=bcast,
        client_message_id=current_input_message_id,
    ):
        return live.corsia_turn
    if switching_model:
        log.info(
            "codex_runtime: deferring live model switch %s -> %s until the "
            "current turn relinquishes ownership",
            live.model,
            model,
        )
    raise CodexLiveTurnBusy(
        "Codex still owns the previous Turn; the input remains in the message FIFO"
    )


async def _retire_compacted_provider_context(
    thread_id: str,
    lock: asyncio.Lock,
    *,
    db,
    broadcast,
) -> None:
    if thread_id not in _PROVIDER_CONTEXT_UNTRUSTED:
        return
    async with lock:
        if thread_id not in _PROVIDER_CONTEXT_UNTRUSTED:
            return
        log.warning(
            "codex_runtime: %s provider-local context compacted; retiring "
            "the local process and resuming its provider thread",
            thread_id,
        )
        _set_aside_closing_session(thread_id)  # Its stop has begun: a second one can hang or fail this turn.
        await _retire_locked(
            thread_id, held_lock=lock, db=db, broadcast=broadcast,
            keep_resume_handle=True,
        )
        if _LIVE.holds(thread_id, lock):  # Otherwise the mark can be a newer turn's.
            _PROVIDER_CONTEXT_UNTRUSTED.discard(thread_id)


async def _feed_existing_codex(
    thread_id: str,
    text: str,
    *,
    target: ExecutionTarget,
    successor_turn_id: str,
    media_projection,
    current_input_message_id: str | None,
    bind_input_turn,
    project_id: str | None,
    binary: str | None,
    effort: str | None,
    prepared_context: PreparedContextPayload | None,
    refresh_prepared_context,
    broadcast,
    mark_accepted,
    mark_ambiguous,
    settle_delivery,
    preadmitted_turn,
    db,
) -> TurnIdentity | None:
    if effort:
        log.info(
            "codex_runtime: effort=%r ignored for live thread %s; applies on "
            "next respawn",
            effort,
            thread_id,
        )
    return await _feed_live(
        thread_id,
        text,
        successor_turn_id=successor_turn_id,
        media_projection=media_projection,
        current_input_message_id=current_input_message_id,
        bind_input_turn=bind_input_turn,
        project_id=project_id,
        binary=binary,
        model=target.transport_model,
        catalog_model_id=target.catalog_id,
        expected_reported_model=target.expected_reported_model,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
        effort=effort,
        broadcast=broadcast,
        db=db,
        mark_accepted=mark_accepted,
        mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        preadmitted_turn=preadmitted_turn,
    )


async def _spawn_missing_codex(
    thread_id: str,
    text: str,
    *,
    allow_fresh: bool,
    target: ExecutionTarget,
    successor_turn_id: str,
    current_input_message_id: str | None,
    bind_input_turn,
    project_id: str | None,
    binary: str | None,
    effort: str | None,
    prepared_context: PreparedContextPayload | None,
    refresh_prepared_context,
    broadcast,
    mark_accepted,
    mark_ambiguous,
    settle_delivery,
    transfer_delivery_to_turn,
    settle_delivery_terminal,
    preadmitted_turn,
    media_projection,
    db,
    held_lock: asyncio.Lock,
) -> TurnIdentity | None:
    codex_thread_id = _CODEX_THREADS.get(thread_id) or await _restore_thread_id(
        thread_id,
        db,
    )
    if not codex_thread_id and not allow_fresh:
        log.warning(
            "codex_runtime: no Codex thread_id for thread %s and a fresh start is "
            "not allowed",
            thread_id,
        )
        return None
    working_dir = _working_dir_for_reconstruction(project_id, db=db)
    await bind_input_turn(successor_turn_id, None)
    return await _spawn_turn(
        thread_id, text, successor_turn_id=successor_turn_id,
        current_input_message_id=current_input_message_id,
        codex_thread_id=codex_thread_id, binary=binary, model=target.transport_model,
        catalog_model_id=target.catalog_id, harness=target.harness, windows=target.windows,
        effort=effort, prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context, broadcast=broadcast,
        working_dir=working_dir, expected_reported_model=target.expected_reported_model,
        project_id=project_id, mark_accepted=mark_accepted,
        mark_ambiguous=mark_ambiguous, settle_delivery=settle_delivery,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        preadmitted_turn=preadmitted_turn, media_projection=media_projection,
        db=db, held_lock=held_lock,
    )


async def _prepare_dispatch_context(
    thread_id: str,
    text: str,
    *,
    catalog_model_id: str,
    prepared_context: PreparedContextPayload | None,
    refresh_prepared_context,
    broadcast,
    db,
    held_lock: asyncio.Lock,
) -> tuple[PreparedContextPayload | None, bool]:
    """Return the prepared payload and its canonical cold-start decision."""
    prepared_context, destination = await _resolve_prepared_codex_context(
        thread_id,
        target_catalog_id=catalog_model_id,
        current_user_text=text,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
        allow_cold_with_handle=True,
        refresh_admission_boundary=True,
    )
    cold_start = (
        destination is not None and destination.delivery_mode != "provider_resume"
    )
    if not cold_start:
        return prepared_context, False
    if thread_id in _LIVE:
        raise CodexLiveTurnBusy(
            "Codex still owns the previous Turn; the input remains in the message FIFO"
        )
    has_resume_handle = thread_id in _APP_SESSIONS or thread_id in _CODEX_THREADS
    set_aside = _set_aside_closing_session(thread_id)
    if has_resume_handle and not await _retire_locked(
        thread_id, held_lock=held_lock, db=db, broadcast=broadcast,
    ) and not set_aside:
        raise CodexPreparedContextStale(
            "Codex could not retire the prior handle for its admitted cold payload"
        )
    return prepared_context, True


async def _dispatch_prepared_codex(
    thread_id: str,
    text: str,
    *,
    allow_fresh: bool,
    target: ExecutionTarget,
    successor_turn_id: str,
    media_projection,
    current_input_message_id: str | None,
    bind_input_turn,
    project_id: str | None,
    binary: str | None,
    effort: str | None,
    prepared_context: PreparedContextPayload | None,
    refresh_prepared_context,
    broadcast,
    mark_accepted,
    mark_ambiguous,
    settle_delivery,
    transfer_delivery_to_turn,
    settle_delivery_terminal,
    preadmitted_turn,
    db,
    held_lock: asyncio.Lock,
) -> TurnIdentity | None:
    if thread_id in _LIVE:
        return await _feed_existing_codex(
            thread_id,
            text,
            target=target,
            successor_turn_id=successor_turn_id,
            media_projection=media_projection,
            current_input_message_id=current_input_message_id,
            bind_input_turn=bind_input_turn,
            project_id=project_id,
            binary=binary,
            effort=effort,
            prepared_context=prepared_context,
            refresh_prepared_context=refresh_prepared_context,
            broadcast=broadcast,
            mark_accepted=mark_accepted,
            mark_ambiguous=mark_ambiguous,
            settle_delivery=settle_delivery,
            preadmitted_turn=preadmitted_turn,
            db=db,
        )
    return await _spawn_missing_codex(
        thread_id, text, allow_fresh=allow_fresh, target=target,
        successor_turn_id=successor_turn_id, media_projection=media_projection,
        current_input_message_id=current_input_message_id,
        bind_input_turn=bind_input_turn, project_id=project_id, binary=binary,
        effort=effort, prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context, broadcast=broadcast,
        mark_accepted=mark_accepted, mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        preadmitted_turn=preadmitted_turn, db=db, held_lock=held_lock,
    )


async def ensure_live_then_feed(
    thread_id: str,
    text: str,
    *,
    allow_fresh: bool,
    target: ExecutionTarget,
    media_projection=None,
    successor_turn_id: str,
    current_input_message_id: str | None = None,
    bind_input_turn: Callable[[str, str | None], Awaitable[None]],
    project_id: str | None = None,
    binary: str | None = None,
    effort: str | None = None,
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    broadcast=None,
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    db=None,
) -> TurnIdentity | None:
    """Steer, resume, or start one Codex turn under its transition lock."""
    require_owned_accept_db(db)
    if target.harness != "codex":
        raise ValueError("Codex runtime received a non-Codex execution target")
    lock = _LIVE.lock(thread_id)
    await _retire_compacted_provider_context(
        thread_id,
        lock,
        db=db,
        broadcast=broadcast,
    )
    try:
        async with lock:
            if thread_id in _DEAD:
                log.warning("codex_runtime: thread %s is dead/archived", thread_id)
                return None
            prepared_context, admitted_cold_start = await _prepare_dispatch_context(
                thread_id, text, catalog_model_id=target.catalog_id,
                prepared_context=prepared_context,
                refresh_prepared_context=refresh_prepared_context,
                broadcast=broadcast, db=db, held_lock=lock,
            )
            return await _dispatch_prepared_codex(
                thread_id, text, allow_fresh=allow_fresh or admitted_cold_start,
                target=target, successor_turn_id=successor_turn_id,
                current_input_message_id=current_input_message_id,
                bind_input_turn=bind_input_turn, project_id=project_id,
                binary=binary, effort=effort, prepared_context=prepared_context,
                refresh_prepared_context=refresh_prepared_context,
                broadcast=broadcast, mark_accepted=mark_accepted,
                mark_ambiguous=mark_ambiguous, settle_delivery=settle_delivery,
                transfer_delivery_to_turn=transfer_delivery_to_turn,
                settle_delivery_terminal=settle_delivery_terminal,
                preadmitted_turn=preadmitted_turn, media_projection=media_projection,
                db=db, held_lock=lock,
            )
    except CommittedTerminalFailure as failure:
        if failure.settlement is not None:
            await turn_core.drive_turn_settlement(failure.settlement)
        raise failure.publication_error


async def feed(
    thread_id: str,
    text: str,
    *,
    project_id: str | None = None,
    effort: str | None = None,
    target: ExecutionTarget,
    successor_turn_id: str,
    current_input_message_id: str | None = None,
    bind_input_turn: Callable[[str, str | None], Awaitable[None]],
    broadcast=None,
    db=None,
    agent_meta: dict | None = None,
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    media_projection=None,
) -> TurnIdentity | None:
    """Continue an existing Codex thread (resume only; no fresh start)."""
    return await ensure_live_then_feed(
        thread_id,
        text,
        allow_fresh=False,
        project_id=project_id,
        effort=effort,
        successor_turn_id=successor_turn_id,
        current_input_message_id=current_input_message_id,
        bind_input_turn=bind_input_turn,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
        broadcast=broadcast,
        db=db,
        target=target,
        mark_accepted=mark_accepted,
        mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        preadmitted_turn=preadmitted_turn,
        media_projection=media_projection,
    )


async def feed_main(
    thread_id: str,
    text: str,
    *,
    target: ExecutionTarget,
    successor_turn_id: str,
    current_input_message_id: str | None = None,
    bind_input_turn: Callable[[str, str | None], Awaitable[None]],
    project_id: str | None = None,
    binary: str | None = None,
    effort: str | None = None,
    broadcast=None,
    db=None,
    prepared_context: PreparedContextPayload | None = None,
    refresh_prepared_context: _PreparedRefresh | None = None,
    mark_accepted: Callable[[], None] | None = None,
    mark_ambiguous: Callable[[], None] | None = None,
    settle_delivery: Callable[[], Awaitable[None]] | None = None,
    transfer_delivery_to_turn: Callable[[], None] | None = None,
    settle_delivery_terminal: _InputTerminalSettlement | None = None,
    preadmitted_turn: TurnIdentity | None = None,
    media_projection=None,
) -> TurnIdentity | None:
    """Start or resume the Codex thread for a main / fresh turn."""
    return await ensure_live_then_feed(
        thread_id,
        text,
        allow_fresh=True,
        project_id=project_id,
        successor_turn_id=successor_turn_id,
        current_input_message_id=current_input_message_id,
        bind_input_turn=bind_input_turn,
        prepared_context=prepared_context,
        refresh_prepared_context=refresh_prepared_context,
        target=target,
        binary=binary,
        effort=effort,
        broadcast=broadcast,
        db=db,
        mark_accepted=mark_accepted,
        mark_ambiguous=mark_ambiguous,
        settle_delivery=settle_delivery,
        transfer_delivery_to_turn=transfer_delivery_to_turn,
        settle_delivery_terminal=settle_delivery_terminal,
        preadmitted_turn=preadmitted_turn,
        media_projection=media_projection,
    )


async def retire(thread_id: str, *, db=None, broadcast=None) -> bool:
    """Clear Codex continuation state without permanently marking it dead.

    Used when CORSIA's source-of-truth context changes underneath a thread:
    model switch, role/scope assignment change, or message history truncation.
    A later send may start a reconstructed Codex provider thread from CORSIA
    DB truth, but it must not reuse the stale app-server session or captured
    thread id.
    """
    lock = _LIVE.lock(thread_id)
    async with lock:
        return await _retire_locked(
            thread_id, held_lock=lock, db=db, broadcast=broadcast,
        )


async def mark_dead(thread_id: str, *, broadcast=None) -> None:
    lock = _LIVE.lock(thread_id)
    async with lock:
        await _mark_dead_locked(thread_id, broadcast=broadcast)


async def shutdown_all() -> None:
    pending_cancel: asyncio.CancelledError | None = None
    failures: list[str] = []
    bcast = _default_broadcast
    live_snapshot = tuple((thread_id, _LIVE.get(thread_id)) for thread_id in _LIVE.ids())
    for thread_id, live in live_snapshot:
        if live is None or _LIVE.get(thread_id) is not live:
            continue
        try:
            await _shutdown_live_owner(thread_id, live, bcast)
        except asyncio.CancelledError as exc:
            pending_cancel = pending_cancel or exc
            log.warning(
                "codex_runtime: shutdown cleanup cancelled for %s; retaining "
                "the exact owner",
                thread_id,
            )
        except Exception as exc:
            failures.append(f"{thread_id}: {exc}")
            log.error(
                "codex_runtime: shutdown cleanup failed for %s; retaining "
                "the exact owner: %s",
                thread_id,
                exc,
            )
    for thread_id in list(_APP_SESSIONS):
        if thread_id in _LIVE:
            continue
        try:
            await _shutdown_idle_app_owner(thread_id)
        except asyncio.CancelledError as exc:
            pending_cancel = pending_cancel or exc
            log.warning(
                "codex_runtime: app-session shutdown cancelled for %s; "
                "retaining the exact owner",
                thread_id,
            )
        except Exception as exc:
            failures.append(f"{thread_id}: {exc}")
            log.error(
                "codex_runtime: app-session shutdown failed for %s; retaining "
                "the exact owner: %s",
                thread_id,
                exc,
            )
    pending_cancel = await _shutdown_set_aside_sessions(failures, pending_cancel)
    remaining_live = _LIVE.ids()
    remaining_app = tuple(_APP_SESSIONS)
    if remaining_live or remaining_app:
        failures.append(f"surviving owners: live={remaining_live!r}, app_sessions={remaining_app!r}")
    if pending_cancel is not None:
        raise pending_cancel
    if failures:
        raise RuntimeError("Codex shutdown incomplete: " + "; ".join(failures))
