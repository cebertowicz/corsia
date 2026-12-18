"""Orphan ``ask_places`` rows: marked by the nightly retention run, removed after 30 days as orphans.

Each pass reads Activity as the full unscoped read does, on the real store; asks are raised and
placed by their real producers. The Activity read itself never writes.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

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
    return ask_place_retention.remove_orphans(db, now=NOW + timedelta(days=days))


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
    assert not _kept(db, key)
