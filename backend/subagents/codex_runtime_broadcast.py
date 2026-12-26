"""Codex turn broadcast and exit-error surfacing, below codex_turn_settlement and codex_runtime."""

from __future__ import annotations

import logging

from infra.queries import insert_message
from core.turn_core import TurnIdentity
from subagents.codex_runtime_errors import surface_exit_error

log = logging.getLogger(__name__)


def _default_broadcast(thread_id: str, message: dict) -> None:
    from infra import state

    state.broadcast_to_thread(thread_id, message)


def _surface_exit_error(
    thread_id: str,
    code: int | None,
    stderr: str,
    bcast,
    db,
    turn_identity: TurnIdentity,
    *,
    terminal_applied: bool = False,
    emit_terminal: bool = True,
) -> str | None:
    return surface_exit_error(
        thread_id,
        code,
        stderr,
        bcast,
        db,
        turn_identity,
        terminal_applied=terminal_applied,
        emit_terminal=emit_terminal,
        insert_message_fn=insert_message,
        logger=log,
    )
