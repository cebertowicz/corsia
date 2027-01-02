"""A backend shutdown that lands while Claude Code or Codex is still starting a Turn (#4418).

Nothing has reached the provider, so the next startup runs the message, wherever the start had got to. The
runtimes are shut down before the starts they interrupt are drained, as ``lifespan`` does: the runtime can end
the Turn first, with only the open write fence to go by, and the start proves afterwards that it wrote nothing.
"""

from __future__ import annotations

import asyncio

import pytest

import test_stop_while_starting as claude_code
import test_stop_while_starting_codex as codex_start
from cc_runtime_fixtures import fake_claude  # noqa: F401 - shared process fixture
from test_feed_account_check_off_event_loop import HANG_GUARD, _until, check  # noqa: F401 - shared check fixture
from test_stop_during_first_check_by_sender import first_check  # noqa: F401 - shared send fixture
from test_stop_while_starting import POINTS, _hello, _person_stop, _turn_ended
from test_stop_while_starting_codex import codex  # noqa: F401 - shared Codex chat
from tests.background_tasks_helpers import drained  # noqa: F401 - shared fixture


async def _shut_down_during_a_start(db, monkeypatch, start, point: str, *, person_stops: bool) -> None:
    from infra import app_loop
    from infra.background_tasks import drain
    from infra.thread_recovery import recover_threads
    from subagents import cc_runtime, codex_runtime, live_registry

    monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())  # the app sets this at startup
    monkeypatch.setattr(live_registry, "STOP_LOCK_TIMEOUT_S", 0.05)
    entered, release = start._hold(monkeypatch, point)
    tasks = [start._send_as_agent(db)]
    await asyncio.wait_for(entered.wait(), HANG_GUARD)
    turn_id = db.execute("SELECT id FROM active_turns WHERE thread_id='main-1'").fetchone()["id"]
    if person_stops:
        tasks.append(asyncio.create_task(_person_stop(turn_id)))
        await _until(lambda: _turn_ended(db, turn_id))

    app_loop.clear()
    await asyncio.wait_for(cc_runtime.shutdown_all(), HANG_GUARD)
    await asyncio.wait_for(codex_runtime.shutdown_all(), HANG_GUARD)
    for task in tasks:
        task.cancel()
    release.set()
    await asyncio.wait_for(drain(), HANG_GUARD)
    await asyncio.wait(tasks, timeout=HANG_GUARD)

    app_loop.capture(asyncio.get_running_loop())
    recover_threads(boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: "next-turn")


def _claimed_by(db) -> str | None:
    """The running Turn that holds the message, if one does."""
    row = db.execute(
        "SELECT t.id FROM messages AS m JOIN active_turns AS t ON t.id=m.active_turn_id "
        "WHERE m.thread_id='main-1' AND m.content LIKE '%hello%' AND t.status='running'").fetchone()
    return None if row is None else str(row[0])


def _check(db, *, person_stops: bool) -> None:
    if person_stops:
        assert (_hello(db)["delivery_state"], _claimed_by(db)) == ("cancelled", None)
    else:
        assert (_hello(db)["delivery_state"], _claimed_by(db)) == ("queued", "next-turn")


@pytest.mark.asyncio
@pytest.mark.parametrize("person_stops", [False, True], ids=["shutdown", "person-stop-then-shutdown"])
@pytest.mark.parametrize("point", POINTS)
async def test_claude_code(main_db, first_check, monkeypatch, drained, point, person_stops):  # noqa: F811
    first_check.held = False
    first_check.release.set()
    await _shut_down_during_a_start(main_db, monkeypatch, claude_code, point, person_stops=person_stops)
    _check(main_db, person_stops=person_stops)


@pytest.mark.asyncio
@pytest.mark.parametrize("person_stops", [False, True], ids=["shutdown", "person-stop-then-shutdown"])
@pytest.mark.parametrize("point", POINTS)
async def test_codex(main_db, codex, monkeypatch, drained, point, person_stops):  # noqa: F811
    await _shut_down_during_a_start(main_db, monkeypatch, codex_start, point, person_stops=person_stops)
    _check(main_db, person_stops=person_stops)
