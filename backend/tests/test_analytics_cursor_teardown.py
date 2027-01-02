"""Cursor references from failed queries must die before releasing the DB lock."""
import weakref

import pytest

from api.system_perf import route_timing
from infra import analytics_db, request_timing, worker_wait_timing


def test_failed_query_releases_cursor_under_lock(monkeypatch):
    released = []

    class Cursor:
        def __init__(self):
            weakref.finalize(self, lambda: released.append(analytics_db._connection_lock._is_owned()))

        def close(self):
            pass

    class Connection:
        def cursor(self):
            return Cursor()

    def inner(conn):
        raise RuntimeError("native error")

    def fail_with_cursor(conn, days):
        try:
            inner(conn)
        except RuntimeError as exc:
            raise ValueError("query failed") from exc

    monkeypatch.setattr(analytics_db, "get_db", lambda: Connection())
    monkeypatch.setattr(request_timing, "query_route_timing", fail_with_cursor)
    with pytest.raises(ValueError, match="query failed"):
        route_timing(days=7, user={})
    assert released == [True]


@pytest.mark.parametrize("failure", ["BEGIN TRANSACTION", "INSERT", "COMMIT"])
def test_worker_wait_failure_releases_cursor_under_lock(monkeypatch, failure):
    released = []
    closed = []

    class Cursor:
        def __init__(self):
            weakref.finalize(self, lambda: released.append(analytics_db._connection_lock._is_owned()))

        def sql(self, statement):
            if statement == failure:
                raise RuntimeError("write failed")

        def execute(self, statement, params):
            if failure == "INSERT":
                raise RuntimeError("write failed")

        def close(self):
            closed.append(analytics_db._connection_lock._is_owned())

    class Connection:
        def cursor(self):
            return Cursor()

    monkeypatch.setattr(analytics_db, "get_db", lambda: Connection())
    with pytest.raises(RuntimeError, match="write failed"):
        worker_wait_timing._write_prepared("(?, ?, ?, ?, ?, ?)", [], True)
    assert closed == [True]
    assert released == [True]
