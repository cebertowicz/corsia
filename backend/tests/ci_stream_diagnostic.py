"""TEMPORARY: stream 3.14t CI test results; remove before merge."""

import json
import os
from typing import Any

import pytest

_SHARD = os.environ["CORSIA_CI_SHARD"]
_LOG_FD = os.open(os.environ["CORSIA_CI_DIAGNOSTIC_LOG"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
_RESULTS: dict[str, dict[str, Any]] = {}


def _emit(record):
    # Each shard writes to its own regular file, never the shared job output pipe.
    os.write(_LOG_FD, ("CI314 " + json.dumps(record, ensure_ascii=True) + "\n").encode())


def pytest_runtest_logstart(nodeid, location):
    _RESULTS[nodeid] = {"duration": 0.0, "outcome": "passed", "failures": []}
    _emit({"shard": _SHARD, "event": "start", "nodeid": nodeid})


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    result = _RESULTS.setdefault(report.nodeid, {"duration": 0.0, "outcome": "passed", "failures": []})
    result["duration"] += report.duration
    if report.failed:
        result["outcome"] = "failed"
        # One compact paragraph survives interleaving and preserves the failure reason.
        result["failures"].append(" ".join(str(report.longrepr).split())[-2500:])
    elif report.skipped and result["outcome"] != "failed":
        result["outcome"] = "skipped"
    if report.when == "teardown":
        _emit({"shard": _SHARD, "event": "finish", "nodeid": report.nodeid,
               "outcome": result["outcome"], "duration": round(result["duration"], 6),
               "failure": " | ".join(result["failures"])})
        del _RESULTS[report.nodeid]
