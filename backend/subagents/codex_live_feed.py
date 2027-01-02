"""Codex live feed: steer one input into the turn a thread is already running."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from core.turn_core import TurnIdentity
from subagents.codex_runtime_errors import CodexLiveTurnBusy
from subagents.codex_runtime_support import require_owned_accept_db, async_method as _async_method
from subagents.codex_runtime_event_delivery import (
    arm_delivery_event_barrier as _arm_delivery_event_barrier,
    await_delivery_settlement as _await_delivery_settlement,
    discard_delivery_event_barrier as _discard_delivery_event_barrier,
    fail_delivery_event_barrier as _fail_delivery_event_barrier,
)
from subagents.codex_destination import (
    resolve_prepared_codex_context as _resolve_prepared_codex_context,
)
from subagents.codex_runtime_state import _LIVE, _PROVIDER_CONTEXT_UNTRUSTED, _LiveCodex
from subagents.codex_runtime_spawn import (
    causal_app_server_request as _causal_app_server_request,
    capture_app_server_request as _capture_app_server_request,
)
from subagents.codex_runtime_broadcast import _default_broadcast
from subagents.codex_turn_settlement import (
    _finish_unverified_input_delivery, _settle_and_release_delivery_event_barrier,
)

if TYPE_CHECKING:
    from core.context_payload import PreparedContextPayload
    from subagents.codex_runtime import _PreparedRefresh

log = logging.getLogger(__name__)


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
