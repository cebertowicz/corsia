"""A connection's finalizer can run inside any pool step, in any thread, and never blocks it (#5706)."""

import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from infra import database

BACKEND = Path(__file__).resolve().parents[1]

# Python runs a finalizer between any two bytecodes of whichever thread it interrupts. This list puts
# one at an exact point: it drops the last reference to a connection's lifetime just before its next use.
_FINALIZER_INSIDE = '''
import sqlite3, sys
from infra import database
from infra.db_connection import ThreadConnectionLifetime

class FinalizerInside(list):
    waiting = []

def finalize_first(name):
    def method(self, *args):
        self.waiting.clear()
        return getattr(list, name)(self, *args)
    return method

for name in ("append", "remove", "__contains__", "__iter__", "__len__"):
    setattr(FinalizerInside, name, finalize_first(name))

def connect():
    return sqlite3.connect(":memory:", check_same_thread=False)

def closed(connection):
    try:
        connection.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False

step, path = sys.argv[1:]
ended, closing = connect(), connect()
pool = database._all_connections = FinalizerInside([ended, closing])
pool.waiting.append(ThreadConnectionLifetime(ended, database._release_connection))
if step == "open":
    assert database._make_connection(path) in list(pool)
elif step == "close":
    database._release_connection(closing)
    assert closed(closing) and closing not in list(pool)
elif step == "close the same connection":
    database._release_connection(ended)
else:
    database.shutdown_pool()
assert not pool.waiting and closed(ended) and ended not in list(pool)
print("finished")
'''


@pytest.mark.parametrize("step", ["open", "close", "close the same connection", "pool close"])
def test_a_finalizer_inside_a_pool_step_lets_it_finish(tmp_path, step):
    """In its own process: a deadlocked pool would also hang this one's clean-up, for as long as CI lets it."""
    command = [sys.executable, "-c", _FINALIZER_INSIDE, step, str(tmp_path / "pool.db")]
    try:
        child = subprocess.run(command, cwd=BACKEND, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{step}: never finished, because a finalizer inside it waits for its own thread")
    assert child.stdout.split() == ["finished"], child.stderr


def test_threads_racing_to_close_a_connection_close_it_once(monkeypatch):
    class Counted(sqlite3.Connection):
        closes = 0

        def close(self):
            self.closes += 1
            super().close()

    connections = [sqlite3.connect(":memory:", check_same_thread=False, factory=Counted) for _ in range(200)]
    monkeypatch.setattr(database, "_all_connections", list(connections))
    start = threading.Barrier(8)

    def close_all():
        start.wait(timeout=10)
        for connection in connections:
            database._release_connection(connection)

    threads = [threading.Thread(target=close_all, daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive()

    assert [connection.closes for connection in connections] == [1] * len(connections)
    assert database._all_connections == []
