"""The startup resource observation is informative and cannot stop startup."""

import ctypes
import re
import sys

import pytest
from loguru import logger

from app_startup_runtime import log_darwin_resource_policy


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS resource APIs")
def test_resource_policy_and_failure(monkeypatch):
    lines = []
    sink = logger.add(lines.append, format="{level.name} {message}")
    try:
        log_darwin_resource_policy(logger)
        assert len(lines) == 1
        assert re.search(r"io_policy_process=\d+\(\w+\) io_policy_thread=\d+\(\w+\) "
                         r"task_role=-?\d+\(\w+\) task_role_default=[01]", str(lines.pop()))

        def broken(*args, **kwargs):
            raise OSError("probe failed")

        monkeypatch.setattr(ctypes, "CDLL", broken)
        log_darwin_resource_policy(logger)
        assert len(lines) == 1
        assert "WARNING startup resource policy unavailable: OSError: probe failed" in str(lines[0])
    finally:
        logger.remove(sink)
