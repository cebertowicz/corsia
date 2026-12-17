"""The free-threaded overlay retains the lock while separating the ONNX child."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "backend" / "requirements_314t.py"


def output(component: str) -> set[str]:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), component], check=True, capture_output=True, text=True,
    )
    return set(result.stdout.splitlines())


def test_overlay_preserves_locked_dependencies_and_separates_child() -> None:
    locked = set((ROOT / "backend" / "requirements.lock").read_text().splitlines())
    litellm = output("litellm")
    assert len(litellm) == 1
    assert next(iter(litellm)).startswith("litellm @ git+")
    onnx = {line for line in locked if line.startswith("onnxruntime==")}
    tokenizers = {line for line in locked if line.startswith("tokenizers==")}
    assert len(onnx) == len(tokenizers) == 1
    assert output("backend") == (locked - litellm - onnx - tokenizers) | {"tokenizers==0.23.3"}
    assert output("source-builds") == {
        line for line in locked
        if line.split("==", 1)[0] in {"duckdb", "fastuuid", "pycrdt", "zstandard"}
    }


def test_changed_tokenizer_lock_requires_override_review(tmp_path: Path) -> None:
    script = tmp_path / SCRIPT.name
    script.write_text(SCRIPT.read_text())
    lock = (ROOT / "backend" / "requirements.lock").read_text()
    (tmp_path / "requirements.lock").write_text(lock.replace("tokenizers==0.23.1", "tokenizers==0.23.2"))
    result = subprocess.run([sys.executable, str(script), "backend"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "review the 3.14t override" in result.stderr
