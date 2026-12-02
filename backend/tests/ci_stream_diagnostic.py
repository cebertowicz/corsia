"""TEMPORARY: capture 3.14t CI progress and stalled thread stacks; remove before merge."""

import datetime
import json
import os
import subprocess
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
_CHILDREN = {}
_POPEN_INIT = subprocess.Popen.__init__


def _track_child(self, *args, **kwargs):
    _POPEN_INIT(self, *args, **kwargs)
    _CHILDREN[self.pid] = (self, kwargs.get('start_new_session', False))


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


def _process_table():
    """Read Linux process ancestry; fail closed if it cannot be established."""
    table = {}
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            with open(f'/proc/{entry.name}/stat', encoding='utf-8') as stat:
                fields = stat.read().rsplit(')', 1)[1].split()
            table[int(entry.name)] = (int(fields[1]), int(fields[2]))
        except FileNotFoundError:
            continue
        except (IndexError, ValueError) as error:
            raise OSError('unreadable process table') from error
    return table


def _owned(pid, table):
    current = os.getpid()
    seen = set()
    while pid != current and pid in table and pid not in seen:
        seen.add(pid)
        pid = table[pid][0]
    return pid == current


def _target_details(pid):
    """Identify a target without publishing potentially secret command arguments."""
    try:
        with open(f'/proc/{pid}/comm', encoding='utf-8') as stream:
            comm = stream.read(256).strip()
        with open(f'/proc/{pid}/cmdline', 'rb') as stream:
            executable = stream.read(4096).split(b'\0', 1)[0].decode('utf-8', 'replace')
        with open(f'/proc/{pid}/stat', encoding='utf-8') as stream:
            fields = stream.read().rsplit(')', 1)[1].split()
        ppid, pgid, sid = map(int, fields[1:4])
        table = _process_table()
        current, depth, seen = os.getpid(), 0, set()
        ancestor_depth = None
        while current in table and current not in seen:
            seen.add(current)
            current = table[current][0]
            depth += 1
            if current == pid:
                ancestor_depth = depth
                break
        return {'comm': comm, 'cmdline': executable + ' [arguments redacted]',
                'ppid': ppid, 'pgid': pgid, 'sid': sid, 'ancestor_depth': ancestor_depth}
    except (OSError, ValueError, IndexError) as error:
        return {'comm': None, 'cmdline': None, 'read_error': type(error).__name__}


def _audit_signal(event, args):
    if event not in ('os.kill', 'os.killpg'):
        return
    target, sig = args
    allowed = event == 'os.kill' and target == os.getpid()
    if not allowed and target > 1:
        try:
            table = _process_table()
            if event == 'os.kill':
                allowed = _owned(target, table)
            else:
                members = [pid for pid, (_, pgid) in table.items() if pgid == target]
                allowed = bool(members) and all(_owned(pid, table) for pid in members)
        except OSError:
            # Local macOS only: Linux CI must not fall back if /proc fails.
            child = _CHILDREN.get(target) if sys.platform == 'darwin' else None
            if child is not None:
                process, new_session = child
                allowed = process.poll() is None and (event == 'os.kill' or new_session)
    if not allowed:
        frames = traceback.extract_stack()
        caller = frames[-2]
        record = {'shard': _SHARD, 'event': 'refused_signal', 'nodeid': _CURRENT_NODE,
                  'operation': event, 'target': target, 'signal': sig,
                  'callsite': f'{caller.filename}:{caller.lineno} in {caller.name}',
                  'spawn_recorded': abs(target) in _CHILDREN,
                  'target_process': _target_details(abs(target))}
        if event == 'os.killpg' or (event == 'os.kill' and target <= 0):
            try:
                table = _process_table()
                group = os.getpgrp() if target == 0 else abs(target)
                current, depth, ancestors = os.getpid(), 0, []
                seen = set()
                while current in table and current not in seen:
                    seen.add(current)
                    if table[current][1] == group:
                        ancestors.append({'pid': current, 'depth': depth})
                    current = table[current][0]
                    depth += 1
                record['group_ancestors'] = ancestors
            except OSError:
                record['group_ancestors'] = None
        live_fd = os.environ.get('CORSIA_CI_LIVE_FD')
        if live_fd is not None:
            os.write(int(live_fd), ('CI314-REFUSAL ' + json.dumps(record, ensure_ascii=True) + '\n').encode())
        _emit(record)
        raise PermissionError(f'CI314 refused {event}({target}, {sig}) outside pytest descendants')


def pytest_sessionstart(session):
    subprocess.Popen.__init__ = _track_child
    sys.addaudithook(_audit_signal)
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
