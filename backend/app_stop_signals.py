"""Begin this process's shutdown when it is told to stop, not when its last request ends.

uvicorn runs ``lifespan``'s shutdown only after every open HTTP request has ended. A
Claude Code tool call is one, so a call nothing had cancelled yet held the whole shutdown
until its tool returned (#4622). The stop signal now ends those calls itself.
"""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Callable

import infra.app_loop as app_loop


def chain_stop_signals() -> Callable[[], None]:
    """Begin shutdown on SIGTERM or SIGINT, then run the server's own handler unchanged.

    Returns what puts the server's handlers back. Only the main thread can set a handler;
    an app started on any other thread keeps what it had.
    """
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    loop = asyncio.get_running_loop()
    installed = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    chained = {number: handler for number, handler in installed.items() if callable(handler)}

    def told_to_stop(number, frame) -> None:
        loop.call_soon_threadsafe(_begin_shutdown)
        chained[number](number, frame)

    def restore() -> None:
        for number, handler in chained.items():
            # A forced quit has already put back the handlers from before the server's own.
            if signal.getsignal(number) is told_to_stop:
                signal.signal(number, handler)

    for number in chained:
        signal.signal(number, told_to_stop)
    return restore


def _begin_shutdown() -> None:
    """Hold new Turns and end open tool calls; ``lifespan`` still does the whole cleanup."""
    if app_loop.shutting_down():
        return
    app_loop.begin_shutdown()
    app_loop.submit(_end_open_tool_calls())


async def _end_open_tool_calls() -> None:
    from core.fork_runtime import cancel_forks
    from subagents.cc_shutdown import end_open_tool_calls

    cancel_forks()
    await end_open_tool_calls()
