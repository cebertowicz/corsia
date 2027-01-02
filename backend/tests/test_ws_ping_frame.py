"""A page back from the background asks over its socket whether it still carries frames (#3610).

The real frame reader answers a client ``ping`` with the heartbeat's own ``ping``
frame and never hands it to the Turn queue.
"""

from __future__ import annotations

import asyncio

from fastapi import WebSocketDisconnect

import ws as ws_endpoint


class _Socket:
    """A WebSocket that yields scripted frames, then disconnects."""

    def __init__(self, frames: list[dict]):
        self._frames = list(frames)
        self.sent: list[dict] = []

    async def receive_json(self) -> dict:
        if not self._frames:
            raise WebSocketDisconnect()
        return self._frames.pop(0)

    async def send_json(self, data: dict) -> None:
        self.sent.append(data)


def test_a_client_ping_is_answered_and_never_queued():
    socket = _Socket([{"type": "ping"}])
    queue: asyncio.Queue = asyncio.Queue()

    asyncio.run(ws_endpoint._receive_frames(socket, {"id": "user-ping"}, queue))

    assert socket.sent == [{"type": "ping"}]
    assert queue.get_nowait() is None  # only the disconnect sentinel
    assert queue.empty()
