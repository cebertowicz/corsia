"""A discarded Turn driver exits without waiting on anything (#4429).

Python closes a suspended coroutine nobody will resume by raising
``GeneratorExit`` in it, from whatever thread the collector runs on. Cleanup
that awaits there can't be resumed, and a database job submitted there can wait
for a pool lock its own thread already holds. So a discarded driver settles
nothing: its Turn stays as a crash would leave it, and startup recovery ends it.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from tests.test_restart_recovery_owner_wake import seeded  # noqa: F401


def _admit(db, message_id: str, turn_id: str):
    from infra.thread_driver import admit_input

    admission = admit_input(
        "solo", role="user", content=message_id, intent="apply_now", message_id=message_id,
        turn_id=turn_id, boot_epoch="boot-1", admitted_at="t", db=db,
    )
    db.commit()
    return admission


def _input(db, message_id: str) -> tuple:
    return tuple(db.execute(
        "SELECT delivery_state,active_turn_id,input_order,write_outcome FROM messages WHERE id=?",
        (message_id,),
    ).fetchone())


def _turns(db) -> list[tuple]:
    return [tuple(row) for row in db.execute(
        "SELECT id,status FROM active_turns WHERE thread_id='solo' ORDER BY turn_order"
    )]


async def _park(*_args, **_kwargs):
    await asyncio.get_running_loop().create_future()


@pytest.fixture(params=[False, True], ids=["waiting", "cancelled-in-a-job"])
def job(request):
    """None, or the database job the driver is still joining after a cancel when it is discarded."""
    if not request.param:
        yield None
        return
    release = threading.Event()
    yield release
    release.set()


async def _suspend(coroutine, parked: asyncio.Event, job: threading.Event | None = None):
    """Run ``coroutine`` by hand until it waits on the parked step, as an abandoned task would."""
    loop = asyncio.get_running_loop()
    waiting = coroutine.send(None)
    while not parked.is_set():
        done = loop.create_future()
        waiting._asyncio_future_blocking = False
        waiting.add_done_callback(lambda _: done.set_result(None))
        await done
        waiting = coroutine.send(None)
    if job is not None:
        coroutine.throw(asyncio.CancelledError())


def _discard_while_submitting(coroutine, monkeypatch) -> None:
    """Close it on a loop thread already inside the pool's ``submit``, as the collector can.

    The pool is a throwaway one: if the driver does wait for its lock, only this
    daemon thread hangs, not every later test that needs the database.
    """
    from infra import db_async

    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(db_async, "_pool", pool)
    raised: list[BaseException] = []

    async def discard() -> None:
        with pool._shutdown_lock:
            coroutine.close()

    def close() -> None:
        try:
            asyncio.run(discard())
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=close, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "the discarded driver waited for the pool lock its thread holds"
    assert raised == []


def _driver(site: str, admission, row, monkeypatch, parked: asyncio.Event, job: threading.Event | None = None):
    """The coroutine under test, set to park at ``site``, inside ``job`` when there is one."""
    from infra import (
        failed_child_admission, send_post_admission, thread_execution, unavailable_model_recovery,
    )
    from infra.db_async import run_in_db

    async def park(*_args, **_kwargs):
        parked.set()
        await (_park() if job is None else run_in_db(job.wait))

    if site == "resolve":
        monkeypatch.setattr(unavailable_model_recovery, "resolve_or_hold", park)
        return thread_execution.drive_claimed_batch(admission.batch)
    if site == "sender":
        return send_post_admission.resolve_claimed_target(admission, park)
    if site == "prepare":
        monkeypatch.setattr(thread_execution, "_prepare_batch", park)
    elif site == "settle":  # already failed, and discarded while that failure is being saved
        async def failed(*_args, **_kwargs):
            raise ValueError("no prompt")

        monkeypatch.setattr(thread_execution, "_prepare_batch", failed)
        monkeypatch.setattr(failed_child_admission, "settle_failed_batch", park)
    else:
        async def prepared(*_args, **_kwargs):
            return SimpleNamespace(batch=None)

        monkeypatch.setattr(thread_execution, "_prepare_batch", prepared)
        monkeypatch.setattr(thread_execution, "_dispatch_prepared", park)
    return thread_execution.execute_claimed_batch(admission.batch, thread_row=row, target=object())


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["resolve", "sender", "prepare", "settle", "dispatch"])
async def test_a_driver_discarded_inside_submit_does_not_wait_for_the_pool(seeded, monkeypatch, site, job):
    admission = _admit(seeded, "first", "turn-1")
    row = dict(seeded.execute("SELECT * FROM threads WHERE id='solo'").fetchone())
    parked = asyncio.Event()
    driver = _driver(site, admission, row, monkeypatch, parked, job)
    await _suspend(driver, parked, job)

    _discard_while_submitting(driver, monkeypatch)

    assert _turns(seeded) == [("turn-1", "running")]


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["resolve", "sender", "prepare", "settle", "dispatch"])
async def test_a_discarded_driver_submits_no_database_job(seeded, monkeypatch, site, job):
    from infra import db_async

    admission = _admit(seeded, "first", "turn-1")
    row = dict(seeded.execute("SELECT * FROM threads WHERE id='solo'").fetchone())
    parked = asyncio.Event()
    driver = _driver(site, admission, row, monkeypatch, parked, job)
    await _suspend(driver, parked, job)
    jobs = []
    submit = db_async._pool.submit
    monkeypatch.setattr(db_async._pool, "submit", lambda fn, *a, **k: jobs.append(a) or submit(fn, *a, **k))

    driver.close()

    assert jobs == []
    assert _turns(seeded) == [("turn-1", "running")]


@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["resolve", "sender", "prepare"])
async def test_startup_recovery_keeps_the_discarded_turns_place_in_the_queue(seeded, monkeypatch, site):
    from infra.thread_recovery import recover_threads

    admission = _admit(seeded, "first", "turn-1")
    row = dict(seeded.execute("SELECT * FROM threads WHERE id='solo'").fetchone())
    parked = asyncio.Event()
    driver = _driver(site, admission, row, monkeypatch, parked)
    await _suspend(driver, parked)
    _admit(seeded, "second", "unused")
    places = {message_id: _input(seeded, message_id)[2] for message_id in ("first", "second")}
    assert places["first"] < places["second"]

    driver.close()
    recovered = recover_threads(
        boot_epoch="boot-2", recovered_at="t2", successor_id=lambda _: "turn-2", db=seeded,
    )

    assert _turns(seeded) == [("turn-1", "error"), ("turn-2", "running")]
    successor = recovered.settlements[0].successor
    claimed = [item.message_id for item in successor.items if item.message_id in places]
    assert claimed == ["first", "second"]
    for message_id, place in places.items():
        assert _input(seeded, message_id) == ("queued", "turn-2", place, None)


@pytest.mark.asyncio
async def test_startup_recovery_never_resends_a_discarded_dispatch(seeded, monkeypatch):
    """Past the write fence nobody can say whether the provider got the input."""
    from infra.thread_recovery import recover_threads

    admission = _admit(seeded, "first", "turn-1")
    row = dict(seeded.execute("SELECT * FROM threads WHERE id='solo'").fetchone())
    parked = asyncio.Event()
    driver = _driver("dispatch", admission, row, monkeypatch, parked)
    await _suspend(driver, parked)

    driver.close()
    recover_threads(
        boot_epoch="boot-2", recovered_at="t2", successor_id=lambda _: "turn-2", db=seeded,
    )

    assert _turns(seeded)[0] == ("turn-1", "error")
    state, turn_id, _place, outcome = _input(seeded, "first")
    assert (turn_id, outcome) == ("turn-1", "ambiguous")
    assert state != "queued"


@pytest.mark.asyncio
async def test_a_discarded_settlement_drives_no_parent(monkeypatch):
    """The settlement that drives a successor also drives the parents it woke, in a ``finally``."""
    from automation import turn_end_effects
    from core.turn_core import drive_turn_settlement
    from infra import thread_execution

    parked, driven = asyncio.Event(), []

    async def park(*_args, **_kwargs):
        parked.set()
        await _park()

    async def drive_thread(thread_id):
        driven.append(thread_id)

    monkeypatch.setattr(turn_end_effects, "deliver_turn_end_invalidations", lambda _: None)
    monkeypatch.setattr(thread_execution, "drive_terminal_settlement", park)
    monkeypatch.setattr(thread_execution, "drive_thread", drive_thread)
    settlement = SimpleNamespace(
        turn_end_effects=SimpleNamespace(drives=("woken",)),
        admission_failure_notice=(("failed-child-parent",), False), result=None,
    )
    driver = drive_turn_settlement(settlement)
    await _suspend(driver, parked)

    driver.close()

    assert driven == []
