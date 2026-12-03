"""Private subprocess entry point for the agent pool."""
from __future__ import annotations

import json
import os
import struct
import sys
import time

from infra.transport_limits import DEFAULT_BODY_LIMIT as MAX_FRAME


def _search(payload):
    # Resolve configuration before importing the search dependencies.
    os.environ["CORSIA_WORKSPACE"] = payload["workspace"]
    os.environ["CORSIA_STATE_DIR"] = payload["state_root"]
    from infra.agent_pool_search import search

    return search(payload)


def _tool(operation):
    # Read-only server operations (infra.agent_pool_ops); each answers in one frame.
    def run(payload):
        from infra.agent_pool_ops import run as run_tool

        return run_tool(operation, payload)
    return run


def _keyless_search(payload):
    from tools.web_keyless_search import _run_search

    return _run_search(payload["query"], payload["count"], require_gil=True)


DISPATCH = {"fixture.echo": lambda payload: payload, "search_history": _search, "keyless_search": _keyless_search,
            **{name: _tool(name) for name in ("shared_write_scan", "lesson_report", "agent_kpis", "warm_boundary")}}
OPERATIONS = frozenset(DISPATCH)


def lower_priority() -> str:
    try:
        if os.name == "nt":
            import ctypes
            kernel = getattr(ctypes, "windll").kernel32
            if not kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x00004000):
                raise OSError("SetPriorityClass failed")
        else:
            # 10 is the conventional nice(1) increment for lower-priority work.
            os.nice(10)
        return "lowered"
    except OSError as exc:
        return "permission_denied" if isinstance(exc, PermissionError) else "failed"
    except Exception:
        return "failed"


def read_frame(stream):
    header = stream.read(4)
    if len(header) != 4:
        raise EOFError("incomplete frame header")
    length = struct.unpack("!I", header)[0]
    if length == 0 or length > MAX_FRAME:
        raise ValueError("invalid frame size")
    data = stream.read(length)
    if len(data) != length:
        raise EOFError("incomplete frame")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("frame must be an object")
    return value


def encode_frame(value) -> bytes:
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_FRAME:
        raise ValueError("frame too large")
    return data


def write_frame(stream, value, data: bytes | None = None):
    data = encode_frame(value) if data is None else data
    stream.write(struct.pack("!I", len(data)) + data)
    stream.flush()


def result_frame(identity, answer) -> bytes:
    """An answer's frame, or a decline when it cannot be one frame (the caller runs its own path)."""
    try:
        return encode_frame({"version": 1, "type": "result", "identity": identity, "payload": answer})
    except (TypeError, ValueError) as exc:  # too large, not a JSON type, or a value JSON cannot carry exactly
        reason = "result too large" if "frame too large" in str(exc) else "result not encodable"
        return encode_frame({"version": 1, "type": "result", "identity": identity,
                             "payload": {"declined": reason}})


def main() -> None:
    # Frames own the real stdout; anything an imported module prints goes to stderr instead.
    frames = sys.stdout.buffer
    sys.stdout = sys.stderr
    try:
        priority = lower_priority()
        # Keep operation imports below the priority change.
        write_frame(frames, {"version": 1, "type": "ready", "priority": priority})
        while True:
            message = read_frame(sys.stdin.buffer)
            if message.get("version") == 1 and message.get("type") == "cancel":
                return
            if message.get("version") != 1 or message.get("type") != "call":
                raise ValueError("invalid envelope")
            identity = message.get("identity")
            if not isinstance(identity, dict) or not all(isinstance(identity.get(k), str) and identity[k] for k in ("call_id", "agent_id", "thread_id")):
                raise ValueError("invalid identity")
            operation = message.get("operation")
            if operation not in OPERATIONS:
                raise ValueError("unknown operation")
            payload = message.get("payload")
            if os.environ.get("CORSIA_TEST_MODE") == "1" and isinstance(payload, dict):
                if payload.get("_test_crash"):
                    os._exit(7)
                if payload.get("_test_delay"):
                    time.sleep(float(payload["_test_delay"]))
            write_frame(frames, None, result_frame(identity, DISPATCH[operation](payload)))
            # Wait for the next frame; the parent owns idle expiry.
    except (EOFError, OSError, ValueError, TypeError) as exc:
        # UTF-8 uses at most four bytes per character; reuse the frame budget.
        prefix = f"worker error: {type(exc).__name__}: "
        detail = str(exc).replace("\n", " ").replace("\r", " ")[:(MAX_FRAME - len(prefix.encode()) - 1) // 4]
        try:
            sys.stderr.write(f"{prefix}{detail}\n")
            sys.stderr.flush()
        except OSError:
            pass


if __name__ == "__main__":
    main()
