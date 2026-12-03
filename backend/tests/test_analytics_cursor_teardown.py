"""Cursor references from failed queries must die before releasing the DB lock."""
import weakref

import pytest

from api.system_perf import route_timing
from infra import analytics_db, request_timing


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
