"""Importing llm.* or reading the CORSIA agent designation does not load litellm.

A helper child pays for every module its first call imports; litellm alone is
about two seconds. Callers import ``chat_completion`` from ``llm.router``
directly; the package does not re-export it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _modules_after(code: str) -> str:
    env = {**os.environ, "PYTHONPATH": str(BACKEND)}
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return result.stdout.strip()


def test_designation_and_resolution_do_not_load_litellm_or_fastapi():
    out = _modules_after(
        "import sys, infra.corsia_agent, llm.resolution; "
        "print('litellm' in sys.modules, 'fastapi' in sys.modules, 'llm.router' in sys.modules)"
    )
    assert out == "False False False"


def test_package_import_does_not_load_router_or_reexport_chat_completion():
    out = _modules_after(
        "import sys, llm; "
        "print('llm.router' in sys.modules, 'litellm' in sys.modules, "
        "hasattr(llm, 'chat_completion'))"
    )
    assert out == "False False False"
