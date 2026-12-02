"""TEMPORARY: capture 3.14t CI progress and stalled thread stacks; remove before merge."""

import datetime
import json
import os
import sys
import threading
import time
import traceback
from typing import Any

import pytest

_SHARD = os.environ["CORSIA_CI_SHARD"]
_LOG_FD = os.open(os.environ["CORSIA_CI_DIAGNOSTIC_LOG"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
_DUMP_PATH = os.environ["CORSIA_CI_STACK_DUMP"]
_INTERVAL = float(os.environ.get("CORSIA_CI_WATCHDOG_SECONDS", "300"))
_RESULTS: dict[str, dict[str, Any]] = {}
_STOP = threading.Event()
_LAST_PROGRESS = time.monotonic()
_CURRENT_NODE = "collection"


def _timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _emit(record):
    record["timestamp"] = _timestamp()
    os.write(_LOG_FD, ("CI314 " + json.dumps(record, ensure_ascii=True) + "\n").encode())


def _watchdog():
    last_dump = 0.0
    while not _STOP.wait(min(_INTERVAL, 5.0)):
        now = time.monotonic()
        if now - _LAST_PROGRESS < _INTERVAL or now - last_dump < _INTERVAL:
            continue
        with open(_DUMP_PATH, "a", encoding="utf-8") as dump:
            dump.write(f"\n{_timestamp()} shard={_SHARD} current={_CURRENT_NODE}\n")
            for ident, frame in sys._current_frames().items():
                dump.write(f"\n--- thread {ident} ---\n")
                dump.writelines(traceback.format_stack(frame))
            dump.flush()
        last_dump = now


def pytest_sessionstart(session):
    threading.Thread(target=_watchdog, name="ci314-watchdog", daemon=True).start()


def pytest_sessionfinish(session, exitstatus):
    _STOP.set()


def pytest_runtest_logstart(nodeid, location):
    global _LAST_PROGRESS, _CURRENT_NODE
    _CURRENT_NODE = nodeid
    _LAST_PROGRESS = time.monotonic()
    _RESULTS[nodeid] = {"duration": 0.0, "outcome": "passed", "failures": []}
    _emit({"shard": _SHARD, "event": "start", "nodeid": nodeid})


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    global _LAST_PROGRESS, _CURRENT_NODE
    result = _RESULTS.setdefault(report.nodeid, {"duration": 0.0, "outcome": "passed", "failures": []})
    result["duration"] += report.duration
    if report.failed:
        result["outcome"] = "failed"
        result["failures"].append(" ".join(str(report.longrepr).split())[-2500:])
    elif report.skipped and result["outcome"] != "failed":
        result["outcome"] = "skipped"
    if report.when == "teardown":
        _emit({"shard": _SHARD, "event": "finish", "nodeid": report.nodeid,
               "outcome": result["outcome"], "duration": round(result["duration"], 6),
               "failure": " | ".join(result["failures"])})
        del _RESULTS[report.nodeid]
        _CURRENT_NODE = "between tests"
        _LAST_PROGRESS = time.monotonic()
