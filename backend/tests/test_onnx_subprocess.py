"""Cross-interpreter classifier process contract."""
# When running the free-threaded parent with -I, use -X gil=0: -I ignores PYTHON_GIL.
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


def test_frame_over_one_megabyte_round_trips_through_child():
    from core.onnx_subprocess import FrameConnection

    backend = str(Path(__file__).resolve().parents[1])
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from core.onnx_subprocess import FrameConnection; "
        "c = FrameConnection(sys.stdin.buffer, sys.stdout.buffer); c.send(c.recv())"
    )
    process = subprocess.Popen([sys.executable, "-I", "-c", code, backend], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None
    connection = FrameConnection(process.stdout, process.stdin)
    try:
        message = {"owner": "x" * (1024 * 1024 + 1)}
        connection.send(message)
        assert connection.recv() == message
    finally:
        connection.close()
        process.wait()
    assert process.returncode == 0


def test_subprocess_starts_without_importing_onnx_in_parent(monkeypatch, tmp_path):
    from core.corrections_classifier import CORRECTIONS_SPEC
    from core.onnx_asset import AssetManifest
    from core.onnx_child import OnnxChild, OnnxUnavailable

    monkeypatch.delenv("CORSIA_ONNX_PYTHON", raising=False)
    assert not (Path(sys.executable).parent.parent / "classifier-packages").exists()
    started = []
    real_popen = subprocess.Popen

    def record_popen(args, **kwargs):
        started.append(args)
        return real_popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record_popen)
    manifest = AssetManifest(tmp_path / "manifest.json", "corrections-classifier", "v1", {}, {}, "", ())
    child = OnnxChild(manifest, CORRECTIONS_SPEC)
    before = "onnxruntime" in sys.modules
    try:
        with pytest.raises(OnnxUnavailable):
            child.ensure_loaded()
        assert started and started[0][0:2] == [sys.executable, "-I"]
        assert ("onnxruntime" in sys.modules) == before
    finally:
        child.close()


def test_subprocess_self_test_reports_the_same_asset_error(monkeypatch, tmp_path):
    from core.corrections_classifier import CORRECTIONS_SPEC
    from core.onnx_asset import AssetError, run_self_test

    monkeypatch.delenv("CORSIA_ONNX_PYTHON", raising=False)
    with pytest.raises(AssetError) as original:
        run_self_test(tmp_path, CORRECTIONS_SPEC)
    monkeypatch.setenv("CORSIA_ONNX_PYTHON", sys.executable)
    before = "onnxruntime" in sys.modules
    with pytest.raises(AssetError) as isolated:
        run_self_test(tmp_path, CORRECTIONS_SPEC)
    assert str(isolated.value) == str(original.value)
    assert ("onnxruntime" in sys.modules) == before
