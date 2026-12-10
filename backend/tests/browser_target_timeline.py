"""Chrome's own target events and a test's steps, in arrival order, for real-Chrome tests that chase a stall (#3776)."""
import json
import time

import websockets

_EVENTS = ("Target.targetCreated", "Target.targetDestroyed", "Target.targetInfoChanged", "Target.targetCrashed")


class Timeline:
    """Chrome's target events and the test's own steps, in arrival order, with seconds since the start."""

    def __init__(self):
        self.start = time.monotonic()
        self.rows: list[str] = []

    def mark(self, text: str) -> None:
        self.rows.append(f"{time.monotonic() - self.start:8.3f} {text}")

    async def record(self, endpoint: str) -> None:
        async with websockets.connect(endpoint, max_size=2**22) as socket:
            await socket.send(json.dumps({"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}}))
            async for raw in socket:
                message = json.loads(raw)
                if message.get("method") not in _EVENTS:
                    continue
                params = message.get("params", {})
                info = params.get("targetInfo", params)
                self.mark(f"chrome {message['method'].split('.')[1]} {info.get('type')} {str(info.get('targetId'))[:8]}"
                          f" attached={info.get('attached')} opener={str(info.get('openerId'))[:8]} {info.get('url')}")
