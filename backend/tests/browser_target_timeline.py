"""Chrome's own target events and a test's steps, in arrival order, for real-Chrome tests that chase a stall (#3776).

Temporary: delete with the #3776 diagnostics in the site-clear tests that use it.
"""
import asyncio
import json
import time

import websockets

from host_access import browser_cdp

_EVENTS = ("Target.targetCreated", "Target.targetDestroyed", "Target.targetInfoChanged", "Target.targetCrashed")


class Timeline:
    """Chrome's target events and the test's own steps, in arrival order, with seconds since the start."""

    def __init__(self) -> None:
        self.start = time.monotonic()
        self.rows: list[str] = []
        self._reader: asyncio.Task | None = None

    def mark(self, text: str) -> None:
        self.rows.append(f"{time.monotonic() - self.start:8.3f} {text}")

    async def record(self, endpoint: str) -> None:
        """Start recording; returns once Chrome has acknowledged discovery, so the test's next step is covered."""
        # The websockets default message limit (1 MiB, also CdpClient's default) is ample: each target event is
        # a few hundred bytes.
        socket = await websockets.connect(endpoint)
        try:
            # A browser-wide call: bounded like every other one in this area, so a recorder that never starts
            # fails the test instead of hanging it.
            await asyncio.wait_for(self._subscribe(socket), browser_cdp.BROWSER_CALL_TIMEOUT)
        except BaseException:
            await socket.close()
            raise
        self._reader = asyncio.create_task(self._read(socket))

    async def _subscribe(self, socket) -> None:
        await socket.send(json.dumps({"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}}))
        async for raw in socket:
            message = json.loads(raw)
            self._event(message)
            if message.get("id") == 1:
                return
        raise RuntimeError("Chrome closed the connection before acknowledging Target.setDiscoverTargets")

    def stop(self) -> None:
        if self._reader is not None:
            self._reader.cancel()

    async def _read(self, socket) -> None:
        try:
            async for raw in socket:
                self._event(json.loads(raw))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # diagnostics only: a dead recorder must not read as "no events"
            self.mark(f"recorder stopped: {type(exc).__name__}: {exc}")
        else:
            self.mark("recorder stopped: Chrome closed the connection")
        finally:
            await socket.close()

    def _event(self, message: dict) -> None:
        if message.get("method") not in _EVENTS:
            return
        params = message.get("params", {})
        info = params.get("targetInfo", params)
        self.mark(f"chrome {message['method'].split('.')[1]} {info.get('type')} {str(info.get('targetId'))[:8]}"
                  f" attached={info.get('attached')} opener={str(info.get('openerId'))[:8]} {info.get('url')}")
