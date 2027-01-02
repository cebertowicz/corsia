"""A KPI on an install-wide cleanup event counts it (cebertowicz/corsia#5694).

The nightly file cleanup records four events that belong to the whole install, so their rows
name no project and no agent: ``document.file_cleanup.started``, ``.start_stopped``,
``.needed`` and ``.attempted``. A row of one of those names that names nothing is kept for
every agent's read (T1-T3); the name set is explicit, so another install-wide event outside
it still reads nothing (T4), and a row of one of the names that names a project or agent
follows the ordinary rule (T5). Every name has an entry in the attribute allowlists (T6).

Rows are recorded with ``record_outcome_event`` the way the cleanup does, and read through
the HTTP client fixture where the case is a KPI value.
"""
from __future__ import annotations

import pytest

from core.agent_kpi_read import facts, history_events
from infra.database import get_db
from infra.outcome_events import record_outcome_event
from tests.test_agent_kpi_bounded_read import (EARLIEST, IN_WINDOW, PRE_WINDOW, _seed_thread,
                                               client, declare, item, read)  # noqa: F401

ATTEMPTED = "document.file_cleanup.attempted"
STARTED = "document.file_cleanup.started"
FOUR = (STARTED, "document.file_cleanup.start_stopped", "document.file_cleanup.needed", ATTEMPTED)

FAILED_KPI = {"title": "t", "unit": "count", "better": "lower", "formula": "count", "min_n": 1,
              "num": {"event": ATTEMPTED, "where": {"result": ["failed"]}}}


def _record(db, name: str, ts: str, attrs: dict, key: str, **scope) -> None:
    result = record_outcome_event(db, dedupe_key=key, event_name=name, source="corsia",
                                  provenance="instrumented", ts=ts, attributes=attrs, **scope)
    assert result.inserted, result


def _week(http, kpi_name: str) -> dict:
    periods = item(read(http), kpi_name)["periods"]
    return next(row for row in periods if row["period"] == "2026-01-05")


def test_one_failed_attempt_with_no_project_or_agent_counts(client):  # T1
    http, tmp = client
    db = get_db()
    declare(db, tmp, {}, {"cleanup_failed": dict(FAILED_KPI)})
    _record(db, ATTEMPTED, IN_WINDOW, {"result": "failed", "attempt": 1}, "a:1")
    db.commit()
    db.close()
    assert _week(http, "cleanup_failed")["value"] == 1, \
        "one failed attempt naming no project and no agent counts in its week"


@pytest.mark.parametrize("name", FOUR)
def test_each_install_wide_name_counts(client, name):  # T2
    http, tmp = client
    db = get_db()
    declare(db, tmp, {}, {"seen": {"title": "t", "unit": "count", "better": "lower",
                                   "formula": "count", "min_n": 1, "num": {"event": name}}})
    _record(db, name, IN_WINDOW, {}, f"{name}:1")
    db.commit()
    db.close()
    assert _week(http, "seen")["value"] == 1, f"one {name} row naming no project and no agent counts"


def test_an_agent_in_no_project_reads_them_too(isolated_db):  # T3
    db = get_db()
    _seed_thread(db, "loner", project_id=None, agent=True)
    _record(db, ATTEMPTED, IN_WINDOW, {"result": "failed", "attempt": 1}, "a:1")
    _record(db, STARTED, PRE_WINDOW, {}, "s:1")
    db.commit()
    db.close()

    conn = get_db()
    in_window = facts(conn, "loner", None, [], {ATTEMPTED}, set())
    older = history_events(conn, "loner", None, {STARTED}, set(), {STARTED}, EARLIEST)
    conn.close()
    assert [event.name for event in in_window] == [ATTEMPTED], \
        "an agent outside any project still reads the install-wide rows"
    assert [event.name for event in older] == [STARTED], \
        "and the history walk reads them for a row older than the earliest period"


def test_an_install_wide_event_outside_the_set_reads_nothing(client):  # T4
    http, tmp = client
    db = get_db()
    declare(db, tmp, {}, {"usage_seen": {"title": "t", "unit": "count", "better": "lower",
                                         "formula": "count", "min_n": 1,
                                         "num": {"event": "corsia.usage.install_week"}}})
    _record(db, "corsia.usage.install_week", IN_WINDOW, {}, "u:1")
    db.commit()
    db.close()
    assert _week(http, "usage_seen")["value"] is None, \
        "corsia.usage.install_week is not in the set, so its unnamed row is still out of scope"


def test_a_row_of_the_set_naming_another_project_is_not_counted(client):  # T5
    http, tmp = client
    db = get_db()
    declare(db, tmp, {}, {"cleanup_failed": dict(FAILED_KPI)})
    _record(db, ATTEMPTED, IN_WINDOW, {"result": "failed", "attempt": 1}, "a:1", project_id="other")
    db.commit()
    db.close()
    assert _week(http, "cleanup_failed")["value"] is None, \
        "a row of one of the four names that names another project follows the ordinary rule"


def test_every_name_in_the_set_has_an_allowlist_entry():  # T6
    from infra.outcome_event_attributes import ATTRIBUTE_ALLOWLISTS, INSTALL_WIDE_EVENTS
    assert INSTALL_WIDE_EVENTS, "the set is not empty"
    for name in sorted(INSTALL_WIDE_EVENTS):
        assert name in ATTRIBUTE_ALLOWLISTS, f"{name} has no entry in ATTRIBUTE_ALLOWLISTS"
