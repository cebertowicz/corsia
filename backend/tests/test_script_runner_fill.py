"""A free run slot is filled when it frees, whichever script the oldest queued runs are for.

Through the real intake, evaluation, script runner, settlement and continuation loop; only
the sandboxed process is faked.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timezone

import pytest

from automation import public, script_runner, script_schedules
from automation.continuation import loop
from automation.script_sandbox import ScriptRun
from events import rule_runs
from infra.database import get_db
from plans import service
from tests.review_settle_helpers import AUTHOR, FINDINGS, TWO, build_done, hand, harvest, run, submit, thread
from tests.test_event_rules_run_script import (  # noqa: F401 - the fixtures and their helpers
    _emit, _outcomes, _rule, _script, runs, world,
)


def _drive_once() -> int:
    """One sweep's script phase, with the runs it started settled; how many it started.

    The runs are held until the pass returns: one that ended between two of the pass's claims
    would free its slot, and the later claim would rightly fill it.
    """
    process = script_runner.run_script  # the fake sandbox

    async def go():
        passed = asyncio.Event()

        async def held(*args, **kwargs):
            result = await process(*args, **kwargs)
            await passed.wait()
            return result

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(script_runner, "run_script", held)
            started = await script_runner.drive(datetime.now(timezone.utc).isoformat())
            passed.set()
            await asyncio.gather(*script_runner._in_flight.values())
        return started

    return asyncio.run(go())


def _two_scripts(runs) -> tuple[dict, dict]:
    """a.sh runs on ``qa.route`` and b.sh on ``qa.two``, so a test sets the queue's order."""
    return _rule(_script(runs, "a.sh")), _rule(_script(runs, "b.sh"), "two")


def _read_limits(monkeypatch) -> list[int]:
    limits: list[int] = []
    real = rule_runs.queued

    def spy(db, limit):
        limits.append(limit)
        return real(db, limit)

    monkeypatch.setattr(rule_runs, "queued", spy)
    return limits


def _codes(runs) -> list[str]:
    return [event["facts"]["code"] for _name, event in runs["calls"]]


def test_two_queued_runs_of_one_script_do_not_leave_the_other_slot_empty(runs, monkeypatch):
    first, _second = _two_scripts(runs)
    for code in ("a1", "a2", "a3"):
        _emit(code=code)
    for code in ("b1", "b2"):
        _emit("qa.two", code)  # behind three runs of a.sh
    limits = _read_limits(monkeypatch)

    assert _drive_once() == script_runner.SCRIPT_RUN_CAP == 2
    passes = [set(_codes(runs))]  # runs one pass starts run together, so they call in no set order
    assert passes == [{"a1", "b1"}]  # a2 waits for a1; the other slot goes to b.sh
    assert limits == [2]  # one read returns each rule's oldest run, so it fills both slots
    assert [outcome for outcome, _reason in _outcomes(first["id"])] == ["ran", "queued", "queued"]

    while _drive_once():
        passes.append(set(_codes(runs)) - set().union(*passes))
    assert passes == [{"a1", "b1"}, {"a2", "b2"}, {"a3"}]  # each script's own runs, oldest first


def test_two_rules_of_one_script_do_not_leave_the_other_slot_empty(runs, monkeypatch):
    shared = _script(runs, "a.sh")
    _rule(shared)
    _rule(shared)
    _rule(_script(runs, "b.sh"), "two")
    _emit(code="a1")  # one event, two rules of a.sh: the two oldest heads
    _emit("qa.two", "b1")
    limits = _read_limits(monkeypatch)

    assert _drive_once() == 2
    assert sorted(_codes(runs)) == ["a1", "b1"]
    assert limits == [2, 1]  # the second read asks only for the slot still free


def test_a_script_that_cannot_be_claimed_ends_the_pass(runs, monkeypatch):
    _two_scripts(runs)
    _emit(code="a1")
    _emit("qa.two", "b1")
    monkeypatch.setattr(script_schedules, "claim_for_rule", lambda *_args, **_kwargs: False)
    limits = _read_limits(monkeypatch)

    assert _drive_once() == 0
    assert limits == [2]  # a read that changes nothing ends the pass
    assert runs["calls"] == []


def test_a_settled_run_starts_the_next_queued_one_without_waiting_for_the_sweep_interval(runs, monkeypatch):
    rules = [_rule(_script(runs, f"many-{i}.sh")) for i in range(3)]
    _emit()  # one event, three rules: three runs queued for two slots
    monkeypatch.setattr(loop.restart_jitter, "RESTART_JITTER_SECONDS", 0)  # the 60-second interval from the start

    async def go():
        task = asyncio.create_task(loop.continuation_sweep_loop())
        try:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(10):
                    while len(runs["calls"]) < 3 or script_runner._in_flight:
                        await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert [_outcomes(rule["id"]) for rule in rules] == [[("ran", None)]] * 3


@pytest.fixture
def returned_review(runs, tmp_path, monkeypatch):
    """A script-settled review whose verdict has come back; ``harvest`` queues its step run."""
    monkeypatch.setattr("infra.conductor.get_scope_coordinator", lambda scope, db=None: "coordinator")
    monkeypatch.setattr(public, "get_scope_coordinator", lambda scope, db=None: "coordinator")
    monkeypatch.setattr(public, "_wake_sweep", lambda items: None)  # each test drives its own passes
    db = get_db()
    thread(db, AUTHOR, spawned_by=None)
    thread(db, "coordinator", spawned_by=None)
    path = tmp_path / "check.py"
    path.write_text("# the step's check\n")
    script_schedules.create_script(
        "coordinator", "project-1", script_path=path, script_sha256=script_schedules.file_sha256(path),
        cadence_seconds=None, series=[], timeout_seconds=30, now=datetime.now(timezone.utc).isoformat(),
        db=db, settle_name="check",
    )
    verdict = {"result": "pass", "findings": FINDINGS, "version": "v1"}
    runs["outputs"]["check.py"] = ScriptRun(0, json.dumps({"verdict": verdict}).encode(), b"", False)
    plan, _phase, steps = run(db, [TWO[0], {**TWO[1], "settle": "check"}])
    build_done(db, plan.id, steps["build"])
    hand(db, steps["review"], "reviewer", version="v1")
    submit(db, "reviewer", verdict="pass")
    yield db, steps["review"]
    db.close()


def _started(runs) -> list[str]:
    """A rule run by its event's code; any other run by its script's file name."""
    return [event["facts"]["code"] if name in ("a.sh", "b.sh") else name for name, event in runs["calls"]]


def test_a_queued_step_run_starts_ahead_of_due_runs_and_two_full_rule_queues(runs, returned_review):
    db, review = returned_review
    assert review in harvest(db)  # queued first: older than every rule run
    first, second = _two_scripts(runs)
    _script(runs, "due.sh", cadence=86400)  # due long ago
    for code in ("a1", "a2", "a3"):
        _emit(code=code)
    for code in ("b1", "b2", "b3"):
        _emit("qa.two", code)

    assert _drive_once() == 2
    passes = [set(_started(runs))]
    assert passes == [{"check.py", "due.sh"}]
    assert service._node_row(db, review)["state"] == "accepted"

    while _drive_once():
        passes.append(set(_started(runs)) - set().union(*passes))
    assert passes[1:] == [{"a1", "b1"}, {"a2", "b2"}, {"a3", "b3"}]  # each script's own runs, oldest first
    assert [_outcomes(rule["id"]) for rule in (first, second)] == [[("ran", None)] * 3] * 2


def test_a_step_run_queued_while_both_slots_are_busy_takes_the_next_one_that_frees(
        runs, returned_review, monkeypatch):
    db, review = returned_review
    first, second = _two_scripts(runs)
    for code in ("a1", "a2"):
        _emit(code=code)
    for code in ("b1", "b2"):
        _emit("qa.two", code)
    process = script_runner.run_script  # the fake sandbox, held open here until released

    async def go():
        gates = {name: asyncio.Event() for name in ("a.sh", "b.sh", "check.py")}
        reached = asyncio.Queue()

        async def held(thread_id, project_id, path, **kwargs):
            result = await process(thread_id, project_id, path, **kwargs)
            reached.put_nowait(path.name)
            if path.name in gates:
                await gates[path.name].wait()
            return result

        async def drive() -> int:
            started = await script_runner.drive(datetime.now(timezone.utc).isoformat())
            for _ in range(started):
                await reached.get()
            return started

        monkeypatch.setattr(script_runner, "run_script", held)
        async with asyncio.timeout(60):
            assert await drive() == 2
            assert review in harvest(db)
            assert await drive() == 0  # no slot is free

            gates["a.sh"].set()
            done, _busy = await asyncio.wait(
                list(script_runner._in_flight.values()), return_when=asyncio.FIRST_COMPLETED)
            assert len(done) == 1
            assert await drive() == 1
            assert _started(runs)[2:] == ["check.py"]  # not a2, which was queued first

            gates["b.sh"].set()
            gates["check.py"].set()  # held until here: ending inside the pass above would free a slot for a2
            while True:
                await asyncio.gather(*script_runner._in_flight.values())
                if not await drive():
                    break

    asyncio.run(go())
    order = _started(runs)
    assert sorted(order) == ["a1", "a2", "b1", "b2", "check.py"]
    assert order.index("a1") < order.index("a2") and order.index("b1") < order.index("b2")
    assert service._node_row(db, review)["state"] == "accepted"
    assert [_outcomes(rule["id"]) for rule in (first, second)] == [[("ran", None)] * 2] * 2
