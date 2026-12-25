"""The startup import builds every model response class, so no thread builds one on first use."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("operator_value", [None, "true"])
def test_startup_builds_the_response_classes(tmp_path, operator_value):
    env = os.environ.copy()
    env.pop("DEFER_PYDANTIC_BUILD", None)
    if operator_value is not None:
        env["DEFER_PYDANTIC_BUILD"] = operator_value
    env.update(
        CORSIA_WORKSPACE=str(tmp_path / "workspace"),
        CORSIA_STATE_DIR=str(tmp_path / "state"),
        CORSIA_TEST_MODE="1",
        CORSIA_ANALYTICS_DISABLE="1",
    )
    code = f"""
import os

import main
from litellm.types.utils import Message, ModelResponse
from openai._models import BaseModel

found = set()


def walk(cls):
    for subclass in cls.__subclasses__():
        if subclass in found:
            continue
        found.add(subclass)
        walk(subclass)


walk(BaseModel)
# An empty walk would satisfy the check below, so name the classes it has to find.
assert ModelResponse in found and Message in found, sorted(c.__name__ for c in found)
unbuilt = sorted(c.__name__ for c in found if not c.__dict__.get('__pydantic_complete__'))
assert not unbuilt, f'response classes left unbuilt by the startup import: {{unbuilt}}'
# CORSIA's own value lasts only for the import, so a process this backend starts
# inherits the operator's setting, never CORSIA's.
assert os.environ.get('DEFER_PYDANTIC_BUILD') == {operator_value!r}
"""
    # Ends a hung import. One import took 8 to 11 s on a Mac at load 85; the limit is the one
    # test_startup_litellm_cost_map.py gives two imports in a row.
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr