"""Isolated cross-interpreter transport for the existing ONNX child."""
from __future__ import annotations

import dataclasses
import importlib
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

class FrameConnection:
    """Uncapped length-prefixed JSON frames over the child's stdin and stdout."""

    def __init__(self, reader: Any, writer: Any) -> None:
        self.reader, self.writer = reader, writer
        self.buffer = bytearray()
        self.length: int | None = None
        self.header_end: int | None = None

    def send(self, value: dict[str, Any]) -> None:
        data = json.dumps(value, separators=(",", ":")).encode()
        self.writer.write(str(len(data)).encode() + b"\n" + data)
        self.writer.flush()

    def poll(self, timeout: float | None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.length is None and b"\n" in self.buffer:
                self.header_end = self.buffer.index(b"\n") + 1
                self.length = int(self.buffer[:self.header_end - 1])
                if self.length <= 0:
                    raise ValueError("invalid frame size")
            if self.length is not None and self.header_end is not None and len(self.buffer) >= self.header_end + self.length:
                return True
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([self.reader], [], [], remaining)
            if not ready:
                return False
            data = os.read(self.reader.fileno(), 65536)
            if not data:
                raise EOFError("child closed its output")
            self.buffer.extend(data)

    def recv(self) -> dict[str, Any]:
        if not self.poll(None):
            raise EOFError("missing frame")
        assert self.length is not None and self.header_end is not None
        end = self.header_end + self.length
        value = json.loads(self.buffer[self.header_end:end])
        del self.buffer[:end]
        self.length = self.header_end = None
        if not isinstance(value, dict):
            raise ValueError("frame must be an object")
        return value

    def close(self) -> None:
        self.reader.close()
        self.writer.close()


class ChildProcess:
    """Expose the lifecycle used by OnnxChild for a subprocess."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.pid = process.pid

    def is_alive(self) -> bool:
        return self.process.poll() is None

    def terminate(self) -> None:
        self.process.terminate()

    def kill(self) -> None:
        self.process.kill()

    def join(self, timeout: float | None = None) -> None:
        try:
            self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            pass


def _spec_data(spec: Any) -> dict[str, Any]:
    value = dataclasses.asdict(spec)
    value.pop("score")
    value["score_module"] = spec.score.__module__
    value["score_name"] = spec.score.__qualname__
    return value


def start(executable: str, mode: str, path: str, spec: Any, *, target: Any = None,
          target_args: tuple[Any, ...] = ()) -> tuple[ChildProcess, FrameConnection]:
    backend = Path(__file__).resolve().parent.parent
    packages = Path(executable).parent.parent / "classifier-packages"
    bootstrap = backend / "core" / "onnx_bootstrap.py"
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    process = subprocess.Popen(
        [executable, "-I", str(bootstrap), str(backend), str(packages)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
    )
    assert process.stdout is not None and process.stdin is not None
    child, connection = ChildProcess(process), FrameConnection(process.stdout, process.stdin)
    try:
        message = {"mode": mode, "path": path, "spec": _spec_data(spec), "target_args": target_args}
        if target is not None:
            message["target_module"] = target.__module__
            message["target_name"] = target.__qualname__
        connection.send(message)
    except Exception:
        process.kill()
        process.wait()
        connection.close()
        raise
    return child, connection


def self_test(executable: str, asset_dir: Path, spec: Any) -> None:
    from core.onnx_asset import AssetError

    child, connection = start(executable, "self_test", str(asset_dir), spec)
    try:
        reply = connection.recv()
        if "error" in reply:
            raise AssetError(reply["error"], reader=reply.get("reader") or reply["error"])
        if reply != {"ok": True}:
            raise AssetError("classifier self-test child returned an invalid result")
    except (EOFError, OSError, ValueError) as error:
        raise AssetError("classifier self-test child failed") from error
    finally:
        if child.is_alive():
            child.terminate()
        child.join()
        connection.close()


def _resolve(module_name: str, name: str) -> Any:
    value = importlib.import_module(module_name)
    for part in name.split("."):
        value = getattr(value, part)
    return value


def _read_spec(value: dict[str, Any]) -> Any:
    from core.onnx_asset import OnnxAssetSpec

    score = _resolve(value.pop("score_module"), value.pop("score_name"))
    return OnnxAssetSpec(score=score, **value)


def main() -> None:
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    connection = FrameConnection(sys.stdin.buffer, output)
    try:
        message = connection.recv()
        spec = _read_spec(message["spec"])
        if message["mode"] == "self_test":
            from core.onnx_asset import AssetError, run_self_test

            os.environ.pop("CORSIA_ONNX_PYTHON", None)
            try:
                run_self_test(Path(message["path"]), spec)
            except AssetError as error:
                connection.send({"error": str(error), "reader": error.reader})
            else:
                connection.send({"ok": True})
        else:
            target = _resolve(message["target_module"], message["target_name"])
            target(connection, message["path"], spec, *message["target_args"])
    finally:
        connection.close()


if __name__ == "__main__":
    main()
