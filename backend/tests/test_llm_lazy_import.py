"""Importing llm.* or reading the CORSIA agent designation does not load litellm.

A helper child pays for every module its first call imports; litellm alone is
about two seconds. The package binds ``chat_completion`` on first use instead.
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


def test_chat_completion_is_router_function_and_cached():
    out = _modules_after(
        "import llm, sys; before = 'llm.router' in sys.modules; "
        "from llm import chat_completion; import llm.router as router; "
        "print(before, chat_completion is router.chat_completion, "
        "llm.__dict__['chat_completion'] is chat_completion)"
    )
    assert out == "False True True"


def test_unknown_package_attribute_still_raises():
    import llm

    try:
        llm.not_a_real_name  # noqa: B018
    except AttributeError as error:
        assert "not_a_real_name" in str(error)
    else:
        raise AssertionError("expected AttributeError")
