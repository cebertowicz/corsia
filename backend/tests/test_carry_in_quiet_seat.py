"""C1 carry-in on a shared seat: a busy reading never ends a claimed case while the seat goes quiet.

Every test drives the real ``ready_idle`` -> ``wait_until_quiet`` -> ``omlx_state`` path; only the
status feed (a scripted sequence of readings) and the one local row are stubbed.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from tests.test_carry_in_lifecycle import (  # noqa: F401 - c1 is the shared fixture
    ACTIONS, _admitting_turn, _arm, _events, _make_pending, _pending_fact, _save, _write_lesson, c1,
)
from tests.test_carry_in_retest_delivery import _read_turn_result

MODEL = "omlx@srv/model"
OWNER = {"user_id": "steve", "project_id": None}


class _Feed(list):
    """The status readings served so far; ``turns`` holds each local-Turn check's excluded thread."""

    turns: list


def _status_seat(monkeypatch, readings, *, timeout=None, running=(False,)):
    """The one local row, whether another local Turn runs on each check (``running``), and a status
    feed that serves ``readings`` in order. Each script repeats its last entry."""
    from infra import carry_in_capacity
    from llm import provider_overflow

    seen = _Feed()
    seen.turns = []

    async def row(_fn, exclude_thread):
        seen.turns.append(exclude_thread)
        return ((MODEL, "srv"), running[min(len(seen.turns) - 1, len(running) - 1)])

    async def probe(_client, _server_id, _host, _port):
        seen.append(readings[min(len(seen), len(readings) - 1)])
        return None if seen[-1] is None else ("srv", None, seen[-1])

    monkeypatch.setattr(carry_in_capacity, "run_off_db", row)
    monkeypatch.setattr(carry_in_capacity, "_status_address", lambda _server_id: ("127.0.0.1", 1))
    monkeypatch.setattr("llm.providers.omlx_public_probe.probe_registered_status", probe)
    monkeypatch.setattr(carry_in_capacity, "IDLE_GAP_SECONDS", 0)
    monkeypatch.setattr(provider_overflow, "GUARD_QUIET_INTERVAL_SECONDS", 0.01)
    if timeout is not None:
        monkeypatch.setattr(provider_overflow, "GUARD_QUIET_TIMEOUT_SECONDS", timeout)
    return seen


def _pinned_clock(monkeypatch):
    """One clock for the wait and the sample's deadline, moved only by the wait's sleeps, with one second
    between tries: how many tries fit the bound no longer depends on how fast the host runs one."""
    from infra import carry_in_capacity, carry_in_drain
    from llm import provider_overflow

    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    loop = SimpleNamespace(time=lambda: now[0])
    pinned = SimpleNamespace(sleep=sleep, get_running_loop=lambda: loop)
    monkeypatch.setattr(carry_in_capacity, "asyncio", pinned)
    monkeypatch.setattr(carry_in_drain, "asyncio", pinned)
    monkeypatch.setattr(provider_overflow, "GUARD_QUIET_INTERVAL_SECONDS", 1.0)


def _reading(active=0, waiting=0, total=5):
    return {"active_requests": active, "waiting_requests": waiting, "total_requests": total}


BUSY, QUIET = _reading(active=1), _reading()


async def _pending(c1):
    _write_lesson(c1)
    _save(c1, "rule v1\n")
    await _make_pending(c1)
    return _pending_fact()


@pytest.mark.asyncio
async def test_ready_idle_waits_through_busy_and_bursty_readings_with_one_proof_per_try(monkeypatch):
    from infra import carry_in_capacity

    # busy; quiet then a neighbour's new request (total moved); quiet, quiet: the third try passes.
    seen = _status_seat(monkeypatch, [BUSY, _reading(total=5), _reading(total=6), QUIET, QUIET])
    assert await carry_in_capacity.ready_idle(MODEL, wait=5.0) == MODEL
    assert len(seen) == 5


@pytest.mark.asyncio
async def test_ready_idle_without_a_wait_is_one_proof(monkeypatch):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, [BUSY])
    assert await carry_in_capacity.ready_idle(MODEL) is None
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_ready_idle_returns_at_the_bound_on_a_seat_that_stays_busy(monkeypatch):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, [BUSY])
    _pinned_clock(monkeypatch)
    assert await carry_in_capacity.ready_idle(MODEL, wait=3.0) is None
    assert len(seen) == 4  # at 0, 1, 2 and 3 seconds; the next try would pass the bound


@pytest.mark.asyncio
@pytest.mark.parametrize("readings", [[None], [{"status": "ok"}], [QUIET, {"active_requests": 0}]])
async def test_ready_idle_returns_at_once_when_the_status_is_unreadable(monkeypatch, readings):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, readings)
    started = time.monotonic()
    assert await carry_in_capacity.ready_idle(MODEL, wait=600.0) is None
    assert time.monotonic() - started < 5 and len(seen) <= 2


@pytest.mark.asyncio
async def test_ready_idle_waits_out_a_local_turn_without_reading_the_status_while_it_runs(monkeypatch):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, [QUIET], running=[True, True, False])
    assert await carry_in_capacity.ready_idle(MODEL, exclude_thread="own", wait=5.0) == MODEL
    assert seen.turns == ["own"] * 3 and len(seen) == 2  # the two-read proof ran once, after the Turn ended


@pytest.mark.asyncio
async def test_ready_idle_rechecks_the_local_turns_after_a_busy_status(monkeypatch):
    from infra import carry_in_capacity

    # The status is busy on try one; a local Turn starts before try two and ends before try three.
    seen = _status_seat(monkeypatch, [BUSY, QUIET], running=[False, True, False])
    assert await carry_in_capacity.ready_idle(MODEL, wait=5.0) == MODEL
    assert len(seen.turns) == 3 and len(seen) == 3


@pytest.mark.asyncio
async def test_ready_idle_returns_at_the_bound_on_a_local_turn_that_keeps_running(monkeypatch):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, [QUIET], running=[True])
    _pinned_clock(monkeypatch)
    assert await carry_in_capacity.ready_idle(MODEL, wait=3.0) is None
    assert len(seen.turns) == 4 and len(seen) == 0


@pytest.mark.asyncio
async def test_ready_idle_never_waits_for_a_row_it_will_not_use(monkeypatch):
    from infra import carry_in_capacity

    seen = _status_seat(monkeypatch, [BUSY])
    assert await carry_in_capacity.ready_idle("omlx@srv/other", wait=600.0) is None
    assert seen == []


@pytest.mark.asyncio
async def test_a_busy_seat_that_goes_quiet_lets_the_claim_run(c1, monkeypatch):
    from infra import carry_in_drain

    await _pending(c1)
    seen = _status_seat(monkeypatch, [BUSY, QUIET])
    models = []

    async def sample(fact, owner, model, actions, arm, label, created):
        models.append(model)
        return label[0] == "c"

    monkeypatch.setattr(carry_in_drain, "_sample", sample)
    assert await carry_in_drain.wake(c1.workspace) is True
    assert len(seen) == 3  # busy, then one two-read proof; no second check after the wait
    assert models and set(models) == {MODEL}
    assert (_events()[-1]["event"], _events()[-1]["verdict"]) == ("lesson.carry_in.result", "passed")


@pytest.mark.asyncio
async def test_a_local_turn_that_starts_during_the_claim_wait_is_not_claimed_over(c1, monkeypatch):
    from infra import carry_in_drain

    await _pending(c1)
    # Try one: the seat is busy. Try two: a local Turn started. Try three: it runs still. Try four: both clear.
    seen = _status_seat(monkeypatch, [BUSY, QUIET], running=[False, True, True, False])
    at_sample = []

    async def sample(fact, owner, model, actions, arm, label, created):
        at_sample.append(len(seen.turns))
        return label[0] == "c"

    monkeypatch.setattr(carry_in_drain, "_sample", sample)
    assert await carry_in_drain.wake(c1.workspace) is True
    assert len(seen.turns) == 4 and set(at_sample) == {4}  # no sample while the local Turn ran
    assert len(seen) == 3  # one busy read, then one two-read proof


@pytest.mark.asyncio
async def test_a_seat_busy_throughout_the_claim_leaves_the_case_waiting(c1, monkeypatch):
    from infra import carry_in_drain

    await _pending(c1)
    _status_seat(monkeypatch, [BUSY], timeout=0.05)
    monkeypatch.setattr(carry_in_drain, "_sample", lambda *a: pytest.fail("a sample ran"))

    assert await carry_in_drain.wake(c1.workspace) is False
    assert (_events()[-1]["event"], _events()[-1]["reason"]) == ("lesson.carry_in.waiting", "no_ready_local_model")
    assert _events("lesson.carry_in.coverage") == []


@pytest.mark.asyncio
async def test_an_unreadable_status_at_the_claim_waits_without_the_bound(c1, monkeypatch):
    from infra import carry_in_drain

    await _pending(c1)
    seen = _status_seat(monkeypatch, [None])
    monkeypatch.setattr(carry_in_drain, "_sample", lambda *a: pytest.fail("a sample ran"))
    started = time.monotonic()

    assert await carry_in_drain.wake(c1.workspace) is False
    assert time.monotonic() - started < 5 and len(seen) == 1
    assert _events()[-1]["reason"] == "no_ready_local_model"


@pytest.mark.asyncio
async def test_a_busy_reading_at_dispatch_reruns_the_sample_once_the_seat_goes_quiet(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    # Dispatch proof: quiet, then a short burst. The wait: quiet, quiet. The rerun's dispatch proof: quiet, quiet.
    seen = _status_seat(monkeypatch, [QUIET, BUSY, QUIET, QUIET, QUIET, QUIET])
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", _read_turn_result("b"))
    created: list = []
    prefix = f"eval-c1-{fact.identity[:16]}"

    passed = await carry_in_drain._sample(fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b1", created)

    assert passed is True and len(seen) == 6
    assert dispatched == [f"turn-{prefix}-b1r2"]  # the refused thread never reached the provider
    assert [thread for thread, _user in created] == [f"{prefix}-b1", f"{prefix}-b1r2"]


@pytest.mark.asyncio
async def test_a_local_turn_at_dispatch_that_ends_in_time_reruns_the_sample_once(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    prefix = f"eval-c1-{fact.identity[:16]}"
    # Dispatch check: a local Turn runs. The wait: it has ended. The rerun's dispatch check: none runs.
    seen = _status_seat(monkeypatch, [QUIET], running=[True, False, False])
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", _read_turn_result("b"))
    created: list = []

    passed = await carry_in_drain._sample(fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b1", created)

    assert passed is True
    assert dispatched == [f"turn-{prefix}-b1r2"]  # the refused thread never reached the provider
    assert [thread for thread, _user in created] == [f"{prefix}-b1", f"{prefix}-b1r2"]
    assert seen.turns == [f"{prefix}-b1", None, f"{prefix}-b1r2"]
    assert len(seen) == 4  # a two-read proof for the wait and one for the rerun; none while the Turn ran


@pytest.mark.asyncio
async def test_a_local_turn_still_running_past_the_bound_ends_the_sample_without_a_call(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    seen = _status_seat(monkeypatch, [QUIET], timeout=3.0, running=[True])
    _pinned_clock(monkeypatch)
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", lambda *_a: pytest.fail("read an undispatched turn"))

    with pytest.raises(carry_in_drain._Unavailable):
        await carry_in_drain._sample(fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b1", [])
    assert dispatched == [] and len(seen) == 0
    assert len(seen.turns) == 5  # the dispatch check, then the wait's tries at 0, 1, 2 and 3 seconds


@pytest.mark.asyncio
async def test_a_seat_that_never_quiets_ends_the_sample_at_the_bound_without_a_call(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    _status_seat(monkeypatch, [BUSY], timeout=0.05)
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", lambda *_a: pytest.fail("read an undispatched turn"))

    with pytest.raises(carry_in_drain._Unavailable):
        await carry_in_drain._sample(fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b1", [])
    assert dispatched == []


@pytest.mark.asyncio
async def test_an_unreadable_status_at_dispatch_ends_the_sample_at_once(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    seen = _status_seat(monkeypatch, [None])
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", lambda *_a: pytest.fail("read an undispatched turn"))
    started = time.monotonic()

    with pytest.raises(carry_in_drain._Unavailable):
        await carry_in_drain._sample(fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b1", [])
    assert time.monotonic() - started < 5 and len(seen) == 2 and dispatched == []


@pytest.mark.asyncio
async def test_a_busy_seat_that_goes_quiet_lets_each_sample_run_and_count(c1, monkeypatch):
    from eval import endpoint, turn_result
    from infra import carry_in_drain

    fact = await _pending(c1)
    seen = _status_seat(monkeypatch, [QUIET])
    dispatched: list = []
    monkeypatch.setattr(endpoint, "run_eval_turn", _admitting_turn(dispatched))
    monkeypatch.setattr(turn_result, "read_turn_result", _read_turn_result("b"))
    completed = [0]

    passes = await carry_in_drain._run_side(
        fact, OWNER, MODEL, ACTIONS, _arm(c1, fact, deliver=False), "b", [], completed,
    )
    assert (passes, completed[0]) == (2, 2) and len(dispatched) == 2
    assert len(seen) == 4  # one two-read proof inside each sample's Turn, no other check
