"""cache_gaps: the installed-checkpoint test is exact and runs once per call.

A checkpoint row keeps ``installed_at`` after four large text columns, so each
probe walks overflow pages. ``flagged`` is MATERIALIZED so the test runs once per
call, not once per reference. The test is unchanged: any installed checkpoint on
the call's thread counts, whenever it started. Checkpoints are seeded through the
``infra.checkpoints`` writers (``tests.test_audit_cache_gaps``) with real
``started_at`` stamps.
"""

from __future__ import annotations

import json

from tests.test_audit_cache_gaps import (  # noqa: F401  (fixtures and helpers)
    MODEL, _call, _connect, _install, _row, cache_audit,
)


def _caller_gap(db, checkpoints):
    """One 32-minute gap on the caller (5-60 min bin) that starts before the window.

    c0 at 09-19T23:30 sits in the 60-minute lookback; c1 at 09-20T00:02 is the
    window's first call. An install at 09-19T23:45 falls inside the gap.
    """
    _call(db, "u-c0", "caller", "2026-09-19T23:30:00", prompt=1000, write=0, read=0)
    _call(db, "u-c1", "caller", "2026-09-20T00:02:00", prompt=2000, write=1800, read=0)
    checkpoints()


def _split(read):
    top = _row(read()["rows"], "top_level_agent")
    assert top["calls"]["5_to_60_min"] == 1
    return top["checkpoint_split_5_to_60"]


def test_install_just_before_the_window_splits_the_first_gap(cache_audit):
    """A checkpoint installed in the lookback gap, started before the window, counts."""
    path, read = cache_audit

    def checkpoints():
        _install(db, "cp-old", "pz", "2026-09-10T00:05:00", started_at="2026-09-10T00:00:00")
        _install(db, "cp-edge", "caller", "2026-09-19T23:45:00", started_at="2026-09-19T23:25:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
    assert _split(read) == {"inside": 1, "outside": 0}


def test_a_checkpoint_installed_long_after_it_started_still_counts(cache_audit):
    """Install time decides, not start time.

    ``reconcile_startup`` publishes a captured row after the server was down, so a
    checkpoint can be installed days after it started. It started on 09-17 and
    installed at 09-19T23:45, inside the first gap; a later checkpoint on another
    thread started inside the window. A bound taken from ``started_at`` (a
    generation_order floor a day before the window) would drop this checkpoint and
    move the call from "inside" to "outside".
    """
    path, read = cache_audit

    def checkpoints():
        _install(db, "cp-old", "pz", "2026-09-10T00:05:00", started_at="2026-09-10T00:00:00")
        _install(db, "cp-long", "caller", "2026-09-19T23:45:00", started_at="2026-09-17T08:00:00")
        _install(db, "cp-new", "wt", "2026-09-20T01:05:00", started_at="2026-09-20T01:00:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
    assert _split(read) == {"inside": 1, "outside": 0}


def test_a_checkpoint_outside_every_gap_changes_nothing(cache_audit):
    """An install before the gap and one after it leave the call in 'outside'."""
    path, read = cache_audit

    def checkpoints():
        _install(db, "cp-before", "caller", "2026-09-19T23:20:00", started_at="2026-09-19T23:10:00")
        _install(db, "cp-after", "pz", "2026-09-20T00:30:00", started_at="2026-09-20T00:20:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
    assert _split(read) == {"inside": 0, "outside": 1}


def test_the_checkpoint_test_is_planned_once(cache_audit):
    """The statement plans one checkpoint probe, inside a materialized ``flagged``.

    As a plain block ``flagged`` is merged into every block that names
    ``cp_inside``: the EXISTS was planned once per reference (14 copies on SQLite
    3.53.1), each a ``checkpoints_listing`` search that walked every checkpoint of
    the thread. This fails on that shape: more than one such search, or no
    MATERIALIZE of ``flagged``.
    """
    from api.audit_cache_gaps import _CANDIDATE_SOURCES, _MAIN_SQL

    path, _read = cache_audit
    params = {
        "user_id": "owner", "start": "2026-09-20T00:00:00", "until": "2026-09-21T00:00:00",
        "lookback": "2026-09-19T23:00:00", "terminal_ids": json.dumps([]),
        "claude_models": json.dumps([MODEL]), **_CANDIDATE_SOURCES,
    }
    with _connect(path) as db:
        plan = [str(row[-1]) for row in db.execute("EXPLAIN QUERY PLAN " + _MAIN_SQL, params)]
    joined = "\n".join(plan)
    assert "MATERIALIZE flagged" in joined, joined
    assert joined.count("checkpoints_listing") == 1, joined
