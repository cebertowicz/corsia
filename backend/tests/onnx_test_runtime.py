"""Disposable classifier dependencies for subprocess tests."""
from __future__ import annotations

import shlex
import sys


def install_fake_runtime(monkeypatch, tmp_path):
    root = tmp_path / "classifier-python"
    binary = root / "bin" / "python"
    packages = root / "classifier-packages"
    binary.parent.mkdir(parents=True)
    packages.mkdir()
    binary.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + ' "$@"\n')
    binary.chmod(0o755)
    (packages / "onnxruntime.py").write_text('''\
import os
from pathlib import Path
class SessionOptions: pass
class ExecutionMode:
    ORT_SEQUENTIAL = 0
def disable_telemetry_events(): pass
class InferenceSession:
    def __init__(self, *args, **kwargs):
        if os.environ.get("TEST_ONNX_ERROR"):
            raise ValueError("session detail")
        with Path(os.environ["TEST_ONNX_MARKER"]).open("a") as marker:
            marker.write("started\\n")
    def run(self, *args, **kwargs):
        return [[[0.0, 0.0]]]
    def __del__(self):
        if not os.environ.get("TEST_ONNX_ERROR"):
            with Path(os.environ["TEST_ONNX_MARKER"]).open("a") as marker:
                marker.write("released\\n")
''')
    (packages / "tokenizers.py").write_text('''\
from types import SimpleNamespace
class Tokenizer:
    @staticmethod
    def from_file(path): return Tokenizer()
    def encode(self, text, add_special_tokens=False): return SimpleNamespace(ids=[1, 2])
    def no_padding(self): pass
    def no_truncation(self): pass
    def enable_truncation(self, *args, **kwargs): pass
    def num_special_tokens_to_add(self, pair): return 2
''')
    (packages / "test_onnx_support.py").write_text('''\
def other_score(session, np, tokenizer, request):
    return 0.25, False, 2

def hold_open(connection, manifest_path, spec):
    import os
    os.write(1, b"native stdout noise\\n")
    connection.send({"ready": True})
    connection.poll(30)

def exit_before_reply(connection, manifest_path, spec):
    pass

def stuck_in_load(connection, manifest_path, spec):
    import time
    from pathlib import Path
    Path(manifest_path).with_name("in-load").touch()
    time.sleep(120)

def stuck_in_call(connection, manifest_path, spec):
    import time
    from pathlib import Path
    connection.send({"ready": True})
    connection.recv()
    Path(manifest_path).with_name("in-call").touch()
    time.sleep(120)
''')
    marker = tmp_path / "session-marker"
    monkeypatch.setenv("CORSIA_ONNX_PYTHON", str(binary))
    monkeypatch.setenv("TEST_ONNX_MARKER", str(marker))
    return marker
