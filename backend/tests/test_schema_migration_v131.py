"""Schema 130 -> 131: durable local-only thread scope."""

from __future__ import annotations


from tests.v041_database import assert_upgrade_matches_fresh, upgraded_v041


def test_an_upgraded_threads_table_has_the_local_only_column() -> None:
    columns = {row[1] for row in upgraded_v041().execute("PRAGMA table_info(threads)")}
    assert "local_only" in columns
    assert_upgrade_matches_fresh("threads")
