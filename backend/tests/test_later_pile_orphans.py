"""Orphan ``ask_places`` rows: marked by the nightly retention run, removed after 30 days as orphans.

Each pass reads Activity as the full unscoped read does, on the real store; asks are raised and
placed by their real producers. The Activity read itself never writes.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.thread_lifecycle_ask_places import activity_keys
from plans import ask_place, ask_place_retention, service
from tests.test_ask_pile_journeys import _asked
from tests.test_later_pile_places import _activity, _add_user_task, _client, db, person  # noqa: F401

NOW = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)


def _orphan(db, user: str, key: str = "task:gone-node") -> str:
    """A row whose ask left without its source calling ``end()``: Activity no longer lists the key."""
    db.execute("INSERT INTO ask_places (user_id,ask_key,person_place,person_set_at)"
               " VALUES (?,?,'later','2026-12-01T00:00:00+00:00')", (user, key))
    db.commit()
    return key


def _since(db, key: str) -> str | None:
    row = db.execute("SELECT orphan_since FROM ask_places WHERE ask_key=?", (key,)).fetchone()
    return None if row is None else row[0]


def _kept(db, key: str) -> bool:
    return db.execute("SELECT COUNT(*) FROM ask_places WHERE ask_key=?", (key,)).fetchone()[0] == 1


def _pass(db, days: float = 0) -> int:
    removed, errors = ask_place_retention.remove_orphans(db, activity_keys, now=NOW + timedelta(days=days))
    assert errors == 0
    return removed


def _placed_task(db) -> str:
    plan = service.ensure_plan("thread", "owner", db=db)
    key = f"task:{_add_user_task(db, plan.id)['node']['id']}"
    ask_place.person_move(db, "user", key, "later")
    db.commit()
    return key


def test_an_orphan_is_marked_then_removed_once_it_has_been_one_for_30_days(db, person):
    key = _orphan(db, person)

    assert _pass(db) == 0
    assert _since(db, key) == NOW.isoformat()
    assert _pass(db, 29.9) == 0 and _kept(db, key)  # a younger orphan stays
    assert _pass(db, 30) == 1 and not _kept(db, key)


def test_a_live_asks_row_is_never_marked_and_a_stale_mark_is_cleared(db, person):
    key = _placed_task(db)
    assert _pass(db) == 0 and _since(db, key) is None

    db.execute("UPDATE ask_places SET orphan_since=? WHERE ask_key=?", ((NOW - timedelta(days=60)).isoformat(), key))
    db.commit()
    assert _pass(db) == 0
    assert _kept(db, key) and _since(db, key) is None


def test_a_marked_row_whose_source_still_shows_it_open_is_kept(db, person, monkeypatch):
    from api import attention

    key = _placed_task(db)
    db.execute("UPDATE ask_places SET orphan_since=? WHERE ask_key=?", ((NOW - timedelta(days=60)).isoformat(), key))
    db.commit()
    # Activity's list misses the key (as a key changed at source would), but its own source says open.
    monkeypatch.setattr(attention, "activity_lists", lambda *_a, **_k: ([], [], None, None))

    assert _pass(db) == 0
    assert _kept(db, key) and _since(db, key) is not None


def test_a_row_from_an_earlier_instance_of_a_document_ask_is_an_orphan(db, person):
    _, _, artifact_id, hold = _asked(db)
    key = f"review:{artifact_id}"
    db.execute("INSERT INTO ask_places (user_id,ask_key,person_place,person_set_at,ask_instance)"
               " VALUES (?,?,'later','2026-12-01T00:00:00+00:00','earlier-hold')", (person, key))
    db.commit()

    assert _pass(db) == 0 and _since(db, key) == NOW.isoformat()  # the key is listed, the row's instance isn't
    assert _pass(db, 30) == 1 and not _kept(db, key)
    assert ask_place.probe(db, person, key).instance == hold  # the open review is untouched


def test_placing_the_current_instance_clears_the_mark(db, person):
    _, _, artifact_id, hold = _asked(db)
    key = f"review:{artifact_id}"
    db.execute("INSERT INTO ask_places (user_id,ask_key,person_place,person_set_at,ask_instance)"
               " VALUES (?,?,'later','2026-12-01T00:00:00+00:00','earlier-hold')", (person, key))
    db.commit()
    _pass(db)

    ask_place.person_move(db, person, key, "later")  # the person sets the current review aside
    db.commit()
    assert _since(db, key) is None
    assert _pass(db, 30) == 0
    row = db.execute("SELECT ask_instance, person_place FROM ask_places WHERE ask_key=?", (key,)).fetchone()
    assert tuple(row) == (hold, "later")


def test_the_activity_read_never_writes(db, person, monkeypatch):
    key = _orphan(db, person)
    client = _client(db, monkeypatch)
    before = db.total_changes

    _activity(client)

    assert db.total_changes == before and _since(db, key) is None


def test_the_nightly_retention_sweep_runs_the_pass(db, person, monkeypatch, tmp_path):
    from core import thread_lifecycle, thread_lifecycle_trims

    key = _orphan(db, person)
    for name in ("_trim_tool_payloads", "_trim_working_tmp"):  # the other trims have their own tests
        monkeypatch.setattr(thread_lifecycle_trims, name, lambda *_a, **_k: None)
    monkeypatch.setattr(thread_lifecycle, "_evaluate_candidate", lambda *_a, **_k: None)

    first = thread_lifecycle.run_retention_sweep(db, now=NOW, workspace=tmp_path)
    later = thread_lifecycle.run_retention_sweep(db, now=NOW + timedelta(days=31), workspace=tmp_path)

    assert (first.ask_places_removed, later.ask_places_removed) == (0, 1)
    assert (first.ask_places_trim_errors, later.ask_places_trim_errors) == (0, 0)
    assert not _kept(db, key)


def _other_trims_report(monkeypatch) -> None:
    """The other two trims leave known results, which a failed placement-row pass must not touch."""
    from core import thread_lifecycle, thread_lifecycle_trims

    def tool_trim(_db, _now, _cfg, report):
        report.tool_trimmed += 2

    def working_trim(_db, _now, _cfg, _workspace, report):
        report.working_files_trimmed += 3
        report.working_trim_errors += 1

    monkeypatch.setattr(thread_lifecycle_trims, "_trim_tool_payloads", tool_trim)
    monkeypatch.setattr(thread_lifecycle_trims, "_trim_working_tmp", working_trim)
    monkeypatch.setattr(thread_lifecycle, "_evaluate_candidate", lambda *_a, **_k: None)


def test_a_failed_placement_row_pass_is_counted_and_the_sweep_finishes(db, person, monkeypatch, tmp_path):
    import plans.public
    from core import thread_lifecycle

    _other_trims_report(monkeypatch)

    def broken(*_a, **_k):
        raise RuntimeError("the pass failed as a whole")

    monkeypatch.setattr(plans.public, "remove_orphan_ask_places", broken)

    report = thread_lifecycle.run_retention_sweep(db, now=NOW, workspace=tmp_path)

    assert (report.ask_places_removed, report.ask_places_trim_errors) == (0, 1)
    assert report.as_dict()["ask_places_trim_errors"] == 1
    assert (report.tool_trimmed, report.working_files_trimmed, report.working_trim_errors) == (2, 3, 1)


def test_one_persons_failed_orphan_pass_is_counted_and_the_others_go_on(db, person, monkeypatch, tmp_path):
    from core import thread_lifecycle

    _other_trims_report(monkeypatch)
    kept = _orphan(db, person)
    db.execute("INSERT INTO users (id, password_hash, created_at, password_changed_at) VALUES ('other','x','t','t')")
    db.commit()
    gone = _orphan(db, "other", "task:other-gone-node")
    sweep = ask_place_retention._sweep_person

    def failing_for_person(conn, user_id, now, list_keys):
        if user_id == person:
            raise RuntimeError("this person's read failed")
        return sweep(conn, user_id, now, list_keys)

    monkeypatch.setattr(ask_place_retention, "_sweep_person", failing_for_person)
    thread_lifecycle.run_retention_sweep(db, now=NOW, workspace=tmp_path)
    report = thread_lifecycle.run_retention_sweep(db, now=NOW + timedelta(days=31), workspace=tmp_path)

    assert (report.ask_places_removed, report.ask_places_trim_errors) == (1, 1)
    assert (report.tool_trimmed, report.working_files_trimmed, report.working_trim_errors) == (2, 3, 1)
    assert _kept(db, kept) and not _kept(db, gone)
