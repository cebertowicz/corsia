"""cache_gaps: the installed-checkpoint test is exact, cheap and never guesses.

It looks up saved install times (``checkpoint_sizes``) inside the gap, once per
call, and never opens a checkpoint. Any installed checkpoint on the call's thread
counts, whenever it started. A window that reaches back before install times were
saved is refused, never read as holding none. Checkpoints are seeded through the
``infra.checkpoints`` writers (``tests.test_audit_cache_gaps``) with real
``started_at`` stamps.
"""

from __future__ import annotations

import json

import pytest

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


def test_the_checkpoint_test_looks_up_saved_install_times(cache_audit):
    """The window's installs are listed once, by time, and ``checkpoints`` is never read.

    A checkpoint row keeps ``installed_at`` after its large text, so a probe there
    walks the text of every checkpoint of the thread. As a plain block ``flagged``
    is merged into every block that names ``cp_inside`` and the probe is planned
    once per reference.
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
    assert plan.count("MATERIALIZE installs") == 1, joined
    reads = [line for line in plan if "checkpoint" in line]
    assert reads == ["SEARCH checkpoint_sizes USING INDEX checkpoint_sizes_installed "
                     "(installed_at>? AND installed_at<?)"], joined
    assert sum(line.startswith("SEARCH cp USING AUTOMATIC") for line in plan) == 1, joined


def _installed_before_times_were_saved(db, checkpoint_id, thread, at):
    """An upgraded install's older checkpoint: installed, with no saved row."""
    _install(db, checkpoint_id, thread, at, started_at=at)
    db.execute("DELETE FROM checkpoint_sizes WHERE generation_order="
               "(SELECT generation_order FROM checkpoints WHERE id=?)", (checkpoint_id,))


@pytest.mark.parametrize("since,answers", [
    ("2026-09-20T00:45:00Z", True),   # the first gap can start at 23:45, the first saved install
    ("2026-09-20T00:44:59Z", False),
])
def test_a_window_reaching_back_before_saved_install_times_is_refused(cache_audit, since, answers):
    from infra.audit_reads import AuditReadError

    path, read = cache_audit
    with _connect(path) as db:
        _installed_before_times_were_saved(db, "cp-unsaved", "caller", "2026-09-19T20:00:00")
        _install(db, "cp-first", "pz", "2026-09-19T23:45:00", started_at="2026-09-19T23:40:00")
        _call(db, "u-1", "caller", "2026-09-20T01:00:00", prompt=100, write=0, read=0)
    if answers:
        assert _row(read(since=since)["rows"], "top_level_agent")["calls"]["over_60_min"] == 1
        return
    with pytest.raises(AuditReadError) as refused:
        read(since=since)
    assert refused.value.category == "invalid_window"
    assert "start at 2026-09-20T00:45:00Z or later" in refused.value.detail


def test_no_install_since_times_were_saved_is_refused(cache_audit):
    from infra.audit_reads import AuditReadError

    path, read = cache_audit
    with _connect(path) as db:
        _installed_before_times_were_saved(db, "cp-unsaved", "caller", "2026-09-10T00:00:00")
    with pytest.raises(AuditReadError) as refused:
        read()
    assert refused.value.category == "invalid_window"
    assert "cannot answer yet" in refused.value.detail


def test_an_unsaved_install_that_started_after_a_saved_one_is_refused(cache_audit):
    """Start order says nothing about which installs have a row.

    ``cp-slow`` started first, was still unfinished when the install was updated and
    installed afterwards, so it has a row. ``cp-unsaved`` started later and installed
    before the update, inside the caller's gap. With the older chat deleted, nothing
    unsaved is left below ``cp-slow``.
    """
    from infra.audit_reads import AuditReadError
    from infra.checkpoint_entry_index import delete_thread_checkpoints

    path, read = cache_audit

    def checkpoints():
        _installed_before_times_were_saved(db, "cp-oldest", "pz", "2026-09-10T00:00:00")
        _install(db, "cp-slow", "wt", "2026-09-20T12:00:00", started_at="2026-09-19T23:00:00")
        _installed_before_times_were_saved(db, "cp-unsaved", "caller", "2026-09-19T23:45:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
        delete_thread_checkpoints(db, "pz")
    with pytest.raises(AuditReadError) as refused:
        read()
    assert refused.value.category == "invalid_window"
    assert "start at 2026-09-20T13:00:00Z or later" in refused.value.detail


def test_the_unsaved_install_walk_stops_at_the_first_saved_install(cache_audit):
    """The walk goes in start order and never reaches checkpoints started after that install.

    ``cp-late`` has no row, which cannot happen to an install that late: it is here
    only to show the walk ended before it.
    """
    from api.audit_cache_gaps import _UNSAVED_INSTALL_SQL

    path, read = cache_audit

    def checkpoints():
        _install(db, "cp-first", "pz", "2026-09-20T10:00:00", started_at="2026-09-20T09:55:00")
        _install(db, "cp-next", "wt", "2026-09-20T11:00:00", started_at="2026-09-20T10:55:00")
        _installed_before_times_were_saved(db, "cp-late", "caller", "2026-09-20T12:00:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
        plan = [str(row[-1]) for row in db.execute(
            "EXPLAIN QUERY PLAN " + _UNSAVED_INSTALL_SQL, {"first": "2026-09-20T10:00:00"})]
    assert _split(read) == {"inside": 0, "outside": 1}
    assert not any("TEMP B-TREE" in line for line in plan), plan


def test_every_install_saved_answers_windows_before_the_first(cache_audit):
    """A new install has a row for each checkpoint: before the first there were none."""
    path, read = cache_audit

    def checkpoints():
        _install(db, "cp-later", "caller", "2026-09-20T10:00:00", started_at="2026-09-20T09:55:00")

    with _connect(path) as db:
        _caller_gap(db, checkpoints)
    assert _split(read) == {"inside": 0, "outside": 1}
