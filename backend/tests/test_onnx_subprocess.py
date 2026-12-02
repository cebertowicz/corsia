"""Cross-interpreter classifier process contract."""
# When running the free-threaded parent with -I, use -X gil=0: -I ignores PYTHON_GIL.
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


def test_close_after_child_exit_tolerates_buffered_pipe_flush():
    from core.onnx_subprocess import FrameConnection

    process = subprocess.Popen([sys.executable, "-I", "-c", "pass"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None
    connection = FrameConnection(process.stdout, process.stdin)
    process.stdin.write(b"pending")  # Remains buffered until close.
    assert process.wait() == 0
    connection.close()
    assert process.stdin.closed and process.stdout.closed


def test_close_tolerates_connection_reset_only_on_writer_close():
    from io import BytesIO
    from unittest.mock import Mock
    from core.onnx_subprocess import FrameConnection

    writer = Mock()
    writer.close.side_effect = ConnectionResetError()
    reader = BytesIO()
    FrameConnection(reader, writer).close()
    assert reader.closed
    writer.close.assert_called_once()


def test_send_after_child_exit_still_reports_broken_pipe():
    from core.onnx_subprocess import FrameConnection

    process = subprocess.Popen([sys.executable, "-I", "-c", "pass"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None
    connection = FrameConnection(process.stdout, process.stdin)
    assert process.wait() == 0
    try:
        with pytest.raises(BrokenPipeError):
            connection.send({"op": "score"})
    finally:
        connection.close()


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


def test_real_child_loads_package_from_parent_bundle_path(monkeypatch, tmp_path):
    import importlib
    from dataclasses import replace

    from core.corrections_classifier import CORRECTIONS_SPEC
    from core.onnx_subprocess import start

    packages = tmp_path / "Resources" / "python" / "backend-packages"
    packages.mkdir(parents=True)
    (packages / "bundle_child_probe.py").write_text(
        "def score(*args): return 0, False, 0\n"
        "def run(connection, path, spec):\n"
        "    connection.send({'loaded_from': __file__})\n"
    )
    monkeypatch.syspath_prepend(str(packages))
    module = importlib.import_module("bundle_child_probe")
    monkeypatch.delitem(sys.modules, "bundle_child_probe")
    spec = replace(CORRECTIONS_SPEC, score=module.score)
    child, connection = start(sys.executable, "serve", str(tmp_path), spec, target=module.run)
    try:
        assert connection.recv() == {"loaded_from": str(packages / "bundle_child_probe.py")}
    finally:
        child.join()
        connection.close()


def test_packaged_parent_passes_external_backend_packages_to_child(tmp_path):
    import os
    import loguru

    resources = tmp_path / "Resources"
    python_root = resources / "python"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(python_root)], check=True)
    python = python_root / "bin" / "python"
    packages = python_root / "backend-packages"
    packages.mkdir()
    (packages / "loguru").symlink_to(Path(loguru.__file__).parent, target_is_directory=True)
    backend = str(Path(__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((backend, str(packages)))}
    code = (
        "import sys; from pathlib import Path; "
        "from core.corrections_classifier import CORRECTIONS_SPEC; "
        "from core.onnx_asset import AssetError; from core.onnx_subprocess import self_test; "
        "\ntry: self_test(sys.executable, Path(sys.argv[1]), CORRECTIONS_SPEC)\n"
        "except AssetError as e: assert str(e) == 'asset is absent', str(e)\n"
        "else: raise AssertionError('expected absent asset')\n"
    )
    subprocess.run([str(python), "-c", code, str(tmp_path)], env=env, check=True)


def test_self_test_hides_manifest_detail_when_reader_missing(monkeypatch, tmp_path):
    from core import onnx_subprocess
    from core.corrections_classifier import CORRECTIONS_SPEC
    from core.onnx_asset import AssetError, run_self_test

    class Child:
        def is_alive(self): return False
        def join(self): pass

    class Connection:
        def recv(self): return {"error": "manifest is missing required self-test vectors", "reader": None}
        def close(self): pass

    monkeypatch.setattr(onnx_subprocess, "start", lambda *_args, **_kwargs: (Child(), Connection()))
    with pytest.raises(AssetError) as error:
        run_self_test(tmp_path, CORRECTIONS_SPEC)
    assert "could not start on this computer" in str(error.value)
    assert "manifest" not in str(error.value)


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
