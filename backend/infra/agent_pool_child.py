"""Private subprocess entry point for the agent pool."""
from __future__ import annotations

import json
import logging
import os
import struct
import sys
import time

# 1 MiB follows the default connector request-body limit in events.connectors.receiver.
# This fixture-only bound is provisional until real worker payloads are measured.
MAX_FRAME = 1024 * 1024

# Operation -> "module:function" taking the payload and returning the result payload.
# Handlers import lazily, so their imports run after the priority change.
OPERATIONS = {
    "fixture.echo": None,
    "search_history": "infra.agent_pool_search:search",
    "continuation.read": "automation.continuation.helper_child:handle",
}


def _run(operation: str, payload):
    target = OPERATIONS[operation]
    if target is None:
        return payload
    import importlib
    module, function = target.split(":")
    return getattr(importlib.import_module(module), function)(payload)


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
        detail = str(exc).replace("\n", " ").replace("\r", " ")[:512]
        logging.getLogger(__name__).warning("Could not lower worker priority (errno=%s): %s", exc.errno, detail)
        return "permission_denied" if isinstance(exc, PermissionError) else "failed"
    except Exception as exc:
        detail = str(exc).replace("\n", " ").replace("\r", " ")[:512]
        logging.getLogger(__name__).warning("Could not lower worker priority: %s", detail)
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


def write_frame(stream, value):
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > MAX_FRAME:
        raise ValueError("frame too large")
    stream.write(struct.pack("!I", len(data)) + data)
    stream.flush()


def main() -> None:
    try:
        priority = lower_priority()
        # Keep work imports below the priority change; handlers import lazily in _run.
        write_frame(sys.stdout.buffer, {"version": 1, "type": "ready", "priority": priority})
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
            result = _run(operation, payload)
            write_frame(sys.stdout.buffer, {"version": 1, "type": "result", "identity": identity, "payload": result})
            # Wait for the next frame; the parent owns idle expiry.
    except (EOFError, OSError, ValueError, TypeError) as exc:
        # One bounded line, even if an exception contains newlines or large data.
        detail = str(exc).replace("\n", " ").replace("\r", " ")[:512]
        try:
            sys.stderr.write(f"worker error: {type(exc).__name__}: {detail}\n")
            sys.stderr.flush()
        except OSError:
            pass


if __name__ == "__main__":
    main()
