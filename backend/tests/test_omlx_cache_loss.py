"""CORSIA's own oMLX server that can no longer see its disk cache is restarted once, after its calls finish."""

from __future__ import annotations

import asyncio
import json
import subprocess
from types import SimpleNamespace

import httpx
import pytest

from llm import managed_sweep, network_discovery, server_observation
from llm.providers import omlx_cache_loss, omlx_public_probe, omlx_restart, omlx_supervisor
from test_omlx_upgrade import _seat
from test_omlx_upgrade_startup_order import _finish

GB = 10**9


@pytest.fixture(autouse=True)
def _no_earlier_window(monkeypatch):
    monkeypatch.setattr(omlx_cache_loss, "_windows", {})


def _totals(requests: int, prompt: int, cached: int) -> dict:
    return {"total_requests": requests, "total_prompt_tokens": prompt, "total_cached_tokens": cached}


def _judge(payload: dict, *, process: str = "first", asked_at: float | None = None) -> bool:
    """A reading that arrives now, asked for now unless ``asked_at`` says earlier."""
    at = omlx_cache_loss.time.monotonic() if asked_at is None else asked_at
    return omlx_cache_loss.reuse_looks_lost("seat", payload, omlx_cache_loss.Asked(at, process))


@pytest.mark.parametrize(("later", "suspected"), [
    (_totals(120, 3_000_000, 1_060_000), True),  # 6% of the new prompt tokens reused
    (_totals(120, 3_000_000, 2_900_000), False),  # 95% reused
    (_totals(119, 3_000_000, 1_060_000), False),  # too few requests to say
    (_totals(120, 1_000_000, 1_000_000), False),  # requests that carried no prompt
    (_totals(30, 600_000, 0), False),  # counting from zero again
    ({"status": "ok"}, False),  # a server that reports no totals
])
def test_low_reuse_is_read_from_the_change_in_totals(later, suspected):
    assert not _judge(_totals(99, 990_000, 990_000))
    assert not _judge(_totals(100, 1_000_000, 1_000_000))
    assert _judge(later) is suspected


def test_each_window_is_read_once():
    _judge(_totals(0, 0, 0))
    assert _judge(_totals(20, 100_000, 0))
    assert not _judge(_totals(20, 100_000, 0))
    assert not _judge(_totals(39, 200_000, 0))
    assert _judge(_totals(40, 200_000, 0))


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(omlx_cache_loss, "time", SimpleNamespace(monotonic=lambda: now.seconds))
    return now


def _reading(requests: int, prompt: int, cached: int, *, running: int = 0) -> dict:
    return {**_totals(requests, prompt, cached), **_idle(active_requests=running)}


def test_the_first_request_after_an_idle_stretch_is_judged_by_itself(clock):
    assert not _judge(_reading(100, 1_000_000, 900_000))
    assert not _judge(_reading(101, 1_040_000, 936_000))  # settled: CORSIA has seen it answer
    clock.seconds += omlx_cache_loss.IDLE_SECONDS
    assert not _judge(_reading(101, 1_040_000, 936_000, running=1))  # still being answered
    clock.seconds += 10
    assert _judge(_reading(102, 1_080_000, 936_000))
    clock.seconds += 10
    assert not _judge(_reading(103, 1_120_000, 936_000))  # once for each idle stretch


def test_the_first_request_corsia_sees_answered_is_judged_by_itself(clock):
    """CORSIA's own restart forgets when the server was last used, and an app update is such a restart."""
    assert not _judge(_reading(100, 1_000_000, 900_000))
    assert _judge(_reading(101, 1_040_000, 900_000))


def test_a_first_request_that_reused_the_cache_raises_nothing(clock):
    assert not _judge(_reading(100, 1_000_000, 900_000))
    assert not _judge(_reading(101, 1_040_000, 936_000))


@pytest.mark.parametrize(("cached", "suspected"), [
    (980_000, True),  # the first read its 40,000 tokens again, the two after it came from memory
    (1_014_000, False),  # all three reused the cache, and read only what was new
])
def test_quick_followups_do_not_hide_a_first_request_that_read_everything_again(clock, cached, suspected):
    """One sweep can find several answers since the last, and the totals don't say which one reused what."""
    assert not _judge(_reading(100, 1_000_000, 900_000))
    assert _judge(_reading(103, 1_126_000, cached)) is suspected


def test_a_reading_that_overlapped_the_last_one_is_not_used(clock):
    """Several sweeps can run at once, so an older reading can arrive after a newer one."""
    assert not _judge(_reading(100, 1_000_000, 990_000))
    clock.seconds += omlx_cache_loss.IDLE_SECONDS
    assert _judge(_reading(120, 1_800_000, 1_000_000))
    assert not _judge(_reading(100, 1_000_000, 990_000), asked_at=clock.seconds - 1)
    assert not _judge(_reading(120, 1_800_000, 1_000_000))  # the same answers, already judged


def test_two_processes_are_not_compared(clock):
    """A replacement can pass its predecessor's count before a sweep reads it."""
    assert not _judge(_reading(2, 100_000, 80_000))
    assert not _judge(_reading(3, 3_000, 2_500), process="second")
    assert not _judge(_reading(4, 103_000, 2_500), process="second")  # a new process needs the 20
    assert _judge(_reading(23, 200_000, 2_500), process="second")


def test_totals_cleared_by_a_running_server_start_again(clock):
    assert not _judge(_reading(2, 100_000, 80_000))
    assert not _judge(_reading(3, 3_000, 2_500))
    assert not _judge(_reading(4, 103_000, 2_500))


def test_one_long_reply_is_not_an_idle_stretch(clock):
    _judge(_reading(100, 1_000_000, 900_000))
    _judge(_reading(101, 1_040_000, 936_000))
    for _sweep in range(3):
        clock.seconds += omlx_cache_loss.IDLE_SECONDS / 2
        assert not _judge(_reading(101, 1_040_000, 936_000, running=1))
    clock.seconds += 10
    assert not _judge(_reading(102, 1_080_000, 936_000))


def _server_says(monkeypatch, *, found: int, free: list[int], listed: int = 0, models: list[dict] | None = None,
                 size_ok: bool = True):
    """oMLX's two answers, and the free space CORSIA reads before and after the folder walk."""
    rows = [{"id": "model", "total_size_bytes": listed}] if models is None else models
    total = sum(row["total_size_bytes"] for row in rows)

    async def stats(_cfg):
        return {"ok": True, "runtime_cache": {"ssd_cache_dir": "/cache", "total_size_bytes": total, "models": rows}}

    async def settings(_cfg):
        if not size_ok:
            return {"ok": False, "message": "HTTP 500"}
        return {"ok": True, "settings": {"cache": {"ssd_cache_auto_size_bytes": (free[0] + found) // 2}}}

    readings = iter(free)
    monkeypatch.setattr("llm.providers.omlx_cache.get_cache_stats", stats)
    monkeypatch.setattr("llm.providers.omlx_settings.get_settings", settings)
    monkeypatch.setattr(omlx_cache_loss.shutil, "disk_usage", lambda _folder: SimpleNamespace(free=next(readings)))


@pytest.mark.parametrize(("listed", "found", "free", "lost"), [
    (490 * GB, 0, [980 * GB, 980 * GB], True),  # lists files, finds none
    (490 * GB, 490 * GB, [980 * GB, 980 * GB], False),  # a cold prompt on a healthy server
    (0, 0, [980 * GB, 980 * GB], False),  # nothing cached yet, or cleared
    (1 * GB, 1 * GB, [980 * GB, 990 * GB], False),  # space freed during the walk
    (1 * GB, 1 * GB, [980 * GB, 970 * GB], False),  # space taken during the walk
    (490 * GB, 0, [980 * GB, 970 * GB], True),  # a loss, with space taken during the walk
    (490 * GB, 0, [980 * GB, 990 * GB], True),  # a loss, with space freed during the walk
    (6 * GB, 1 * GB, [980 * GB, 980 * GB], False),  # listed at once, still being written to a slow drive
])
async def test_loss_is_files_listed_but_not_found(monkeypatch, listed, found, free, lost):
    _server_says(monkeypatch, listed=listed, found=found, free=free)
    assert await omlx_cache_loss.cache_out_of_reach("seat") is lost


@pytest.mark.parametrize("found", [1 * GB, 0])
async def test_files_the_folder_walk_skips_are_not_missing(monkeypatch, found):
    """oMLX's total also counts its Splash engine's own folder, which the walk behind the found size leaves out."""
    splash = {"id": "splash", "cache_tier": "splash", "total_size_bytes": 4 * GB}
    blocks = [{"id": "model", "total_size_bytes": found}] if found else []
    _server_says(monkeypatch, models=[*blocks, splash], found=found, free=[980 * GB, 980 * GB])
    assert not await omlx_cache_loss.cache_out_of_reach("seat")


async def test_a_refused_cache_reading_is_logged(monkeypatch, caplog):
    async def refused(_cfg):
        return {"ok": False, "message": "HTTP 500"}

    monkeypatch.setattr("llm.providers.omlx_cache.get_cache_stats", refused)
    assert not await omlx_cache_loss.cache_out_of_reach("seat")
    assert "could not be read: HTTP 500" in caplog.text


async def test_a_size_that_cannot_be_read_is_not_a_loss(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB], size_ok=False)
    assert not await omlx_cache_loss.cache_out_of_reach("seat")
    assert "could not be read: HTTP 500" in caplog.text


async def test_a_missing_drive_is_not_restarted_for(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[])

    def gone(_folder):
        raise FileNotFoundError("no such folder")

    monkeypatch.setattr(omlx_cache_loss.shutil, "disk_usage", gone)
    assert not await omlx_cache_loss.cache_out_of_reach("seat")
    assert "folder can't be read" in caplog.text


def _models(monkeypatch, *, loading: bool = False, readable: bool = True) -> dict:
    """The server's one answer just before it would be stopped; change it to change what the next read finds."""
    status = {**_idle(models_loading=int(loading)), "loaded_models": ["B/second-mtp", "A/first-oQ4e-mtp"]}

    async def read(_server_id):
        return dict(status) if readable else {}

    monkeypatch.setattr("llm.providers.omlx_public_probe.read_status", read)
    return status


async def _held_call(entered: asyncio.Event | None = None, release: asyncio.Event | None = None) -> str:
    async with omlx_supervisor.request_slot("seat"):
        if entered and release:
            entered.set()
            await release.wait()
        return "answered"


async def test_restart_waits_for_running_calls_then_brings_the_models_back(isolated_db, monkeypatch):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    running = asyncio.create_task(_held_call(entered, release))
    await asyncio.wait_for(entered.wait(), 2)
    owner = omlx_supervisor.schedule_cache_restart("seat")
    later = asyncio.create_task(_held_call())
    try:
        await asyncio.sleep(0.05)
        assert calls == [] and not later.done()
        assert omlx_supervisor.schedule_cache_restart("seat") is None  # one restart at a time
        release.set()
        assert await asyncio.wait_for(running, 2) == "answered"
        assert await asyncio.wait_for(owner, 2) == {"restarted": True, "loaded": ["A/first-oQ4e-mtp", "B/second-mtp"]}
        assert await asyncio.wait_for(later, 2) == "answered"
        assert [name for name, *_ in calls] == ["loaded", "stop", "start", "reload", "loaded"]
    finally:
        release.set()
        await _finish(running, later, owner)


async def test_a_busy_server_is_kept_and_held_calls_go_on_to_it(isolated_db, monkeypatch):
    calls, _ = _seat(monkeypatch, recorded="same-build", quiet=False)
    owner = omlx_supervisor.schedule_cache_restart("seat")
    assert await asyncio.wait_for(_held_call(), 2) == "answered"
    assert (await owner)["reason"] == "busy"
    assert calls == []


@pytest.mark.parametrize(("models", "reason"), [({"loading": True}, "busy"), ({"readable": False}, "not_idle")])
async def test_a_model_that_is_loading_is_not_cut_off(isolated_db, monkeypatch, models, reason):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch, **models)
    owner = omlx_supervisor.schedule_cache_restart("seat")
    assert await asyncio.wait_for(_held_call(), 2) == "answered"
    assert (await owner)["reason"] == reason
    assert [name for name, *_ in calls] == ["loaded"]


def _idle(**totals) -> dict:
    return {"active_requests": 0, "waiting_requests": 0, "models_loading": 0, **totals}


async def _turned_away(monkeypatch) -> list:
    """A server whose loss was found while another client was using it: CORSIA left it running."""
    calls, _ = _seat(monkeypatch, recorded="same-build", quiet=False)
    _models(monkeypatch)
    assert (await omlx_supervisor.schedule_cache_restart("seat"))["reason"] == "busy"
    assert calls == []
    return calls


def _goes_quiet(monkeypatch, *then: str) -> list[int]:
    """Idle from now on, or what ``then`` says for the first checks; returns how many reads each check asked for."""
    asked: list[int] = []

    async def state(_server_id, *, reads):
        asked.append(reads)
        return then[len(asked) - 1] if len(asked) <= len(then) else "idle"

    monkeypatch.setattr("infra.carry_in_capacity.omlx_state", state)
    return asked


async def _sweep(payload: dict | None) -> None:
    await omlx_cache_loss.check_after_sweep("seat", payload, await omlx_cache_loss.about_to_ask("seat"))
    if owner := omlx_supervisor._life["seat"].restart:
        await asyncio.wait_for(owner, 2)


async def test_a_lost_cache_is_restarted_for_once_the_server_goes_quiet(isolated_db, monkeypatch):
    calls = await _turned_away(monkeypatch)
    asked = _goes_quiet(monkeypatch)
    for _ in range(3):  # no request is answered in between
        await _sweep(_idle(**_totals(20, 100_000, 0)))
    assert [name for name, *_ in calls] == ["loaded", "stop", "start", "reload", "loaded"]
    assert asked == [2]  # the restart proves idleness itself, with the two spaced reads the first try uses


async def test_a_request_that_arrives_during_the_last_checks_is_not_cut_off(isolated_db, monkeypatch):
    calls = await _turned_away(monkeypatch)
    _goes_quiet(monkeypatch)
    status = _models(monkeypatch)
    status["active_requests"] = 1
    await _sweep(_idle(**_totals(20, 100_000, 0)))
    assert [name for name, *_ in calls] == ["loaded"]
    status["active_requests"] = 0
    for _ in range(2):  # the loss is still on record
        await _sweep(_idle(**_totals(21, 105_000, 0)))
    assert [name for name, *_ in calls] == ["loaded", "loaded", "stop", "start", "reload", "loaded"]


async def test_a_model_that_finished_loading_during_the_checks_is_loaded_again(isolated_db, monkeypatch):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch)["loaded_models"].append("C/third")
    await omlx_supervisor.schedule_cache_restart("seat")
    assert calls[-2] == ("reload", "seat", ["A/first-oQ4e-mtp", "B/second-mtp", "C/third"])


@pytest.fixture
def _real_stop(isolated_db, monkeypatch, tmp_path):
    """CORSIA's real stop on a real process; ``during`` runs inside the lookups it makes before the signal."""
    stop = omlx_supervisor._stop_server
    calls, _ = _seat(monkeypatch, recorded="same-build")
    status, during = _models(monkeypatch), []
    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop)
    monkeypatch.setattr(omlx_supervisor, "RUNTIME_DIR", tmp_path)

    def lookup(_cfg):
        for step in during:
            step()
        return None, None

    monkeypatch.setattr(omlx_supervisor, "_resolve_endpoint", lookup)
    monkeypatch.setattr(omlx_supervisor, "_is_managed_omlx_server", lambda _server_id: True)
    process = subprocess.Popen(["sleep", "60"])
    omlx_supervisor._write_pid("seat", process.pid)
    yield SimpleNamespace(calls=calls, status=status, during=during, process=process)
    process.kill()
    process.wait(timeout=5)


@pytest.mark.parametrize("arrives", ["active_requests", "waiting_requests", "models_loading"])
async def test_work_that_arrives_while_the_stop_looks_up_the_server_is_not_cut_off(_real_stop, arrives):
    _real_stop.during.append(lambda: _real_stop.status.update({arrives: 1}))
    result = await asyncio.wait_for(omlx_supervisor.schedule_cache_restart("seat"), 5)
    assert result == {"restarted": False, "reason": "busy", "still_serving": True}
    assert _real_stop.process.poll() is None
    life = omlx_supervisor._life["seat"]
    assert life.cache_lost and not life.stopping  # asked again later, and a crash until then is still a crash


async def test_a_server_that_is_still_idle_after_the_lookups_is_stopped(_real_stop):
    result = await asyncio.wait_for(omlx_supervisor.schedule_cache_restart("seat"), 10)
    assert result["restarted"] is True
    assert _real_stop.process.poll() is not None


def _restart_for(reason: str) -> asyncio.Task | None:
    if reason == "update":
        return omlx_supervisor.schedule_startup_upgrade("seat", "an older build")
    return omlx_supervisor.schedule_cache_restart("seat")


def _during_the_last_question(monkeypatch, step) -> None:
    """Run ``step`` inside what a restart asks last: oMLX's status for a lost cache, the build for an update."""
    status = _models(monkeypatch)

    async def read(_server_id):
        step()
        await asyncio.sleep(0)
        return status

    def build(*_where):
        step()
        return "same-build"

    monkeypatch.setattr("llm.providers.omlx_public_probe.read_status", read)
    monkeypatch.setattr("llm.providers.omlx_process.recorded_omlx_version", build)


@pytest.mark.parametrize("reason", ["lost cache", "update"])
async def test_a_program_that_got_the_servers_number_during_the_last_question_is_not_signalled(
        _real_stop, monkeypatch, tmp_path, reason):
    stop, stopped = omlx_supervisor._stop_server, []
    record = tmp_path / "omlx-seat.pid"

    async def stop_server(cfg, keep_reason):
        stopped.append(await stop(cfg, keep_reason))
        return stopped[-1]

    def number_is_reused():
        record.write_text(json.dumps({**json.loads(record.read_text()), "started": "before this process"}))

    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop_server)
    _during_the_last_question(monkeypatch, number_is_reused)
    result = await asyncio.wait_for(_restart_for(reason), 10)
    assert _real_stop.process.poll() is None
    assert stopped == [{"ok": True, "already_stopped": True, "message": "Already stopped"}]
    assert result == {"restarted": True, "loaded": ["A/first-oQ4e-mtp", "B/second-mtp"]}
    assert [name for name, *_ in _real_stop.calls] == ["loaded", "start", "reload", "loaded"]


@pytest.mark.parametrize("left_for_the_stop", [100, 0.1])
@pytest.mark.parametrize("reason", ["lost cache", "update"])
async def test_the_last_question_has_its_own_time_and_the_stop_goes_on_with_what_it_had_left(
        isolated_db, monkeypatch, reason, left_for_the_stop):
    _seat(monkeypatch, recorded="same-build")
    full, loop = omlx_supervisor.MANAGED_HEALTH_STARTUP_CAP_S, asyncio.get_running_loop()
    timeout, limits, left = asyncio.timeout, [], {}

    def recorded_timeout(delay):
        limits.append(timeout(delay))
        return limits[-1]

    def use_up(limit, seconds):  # as a slow step does: only so many are left
        limit.reschedule(loop.time() + seconds)

    def ask():
        limit = limits[-1]
        left["question"] = limit.when() - loop.time()
        loop.call_soon_threadsafe(use_up, limit, 300)

    async def stop_server(_cfg, keep_reason):
        limit = limits[-1]
        use_up(limit, left_for_the_stop)  # the lookups
        assert await keep_reason() is None
        left["stop"] = limit.when() - loop.time()
        await asyncio.sleep(0.5)  # the server takes this long to end
        return {"ok": True}

    monkeypatch.setattr(asyncio, "timeout", recorded_timeout)
    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop_server)
    _during_the_last_question(monkeypatch, ask)
    restart = _restart_for(reason)
    await asyncio.wait({restart}, timeout=10)
    assert left == {"question": pytest.approx(full, abs=30), "stop": pytest.approx(left_for_the_stop, abs=30)}
    if left_for_the_stop > 0.5:
        assert restart.result()["restarted"] is True
    else:  # out of time, as when the lookups and the end of the server share one limit
        assert isinstance(restart.exception(), TimeoutError)
        assert not omlx_supervisor._life["seat"].stopping


async def test_a_crash_during_the_last_check_is_recovered(isolated_db, monkeypatch):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    monkeypatch.setattr(server_observation, "forget_loaded_on_exit", lambda _server_id: [])

    async def exits(_server_id):
        omlx_restart.on_exit("seat", omlx_supervisor._life["seat"], 1, None, None, ("killed by signal 9", False))
        return {}

    monkeypatch.setattr("llm.providers.omlx_public_probe.read_status", exits)
    result = await asyncio.wait_for(omlx_supervisor.schedule_cache_restart("seat"), 2)
    assert result == {"restarted": True, "loaded": ["A/first-oQ4e-mtp", "B/second-mtp"]}
    assert [name for name, *_ in calls] == ["loaded", "start", "reload", "loaded"]


@pytest.mark.parametrize("missing", ["active_requests", "waiting_requests", "models_loading", "loaded_models"])
async def test_an_answer_that_leaves_something_out_proves_nothing(isolated_db, monkeypatch, missing):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    del _models(monkeypatch)[missing]
    assert (await omlx_supervisor.schedule_cache_restart("seat"))["reason"] == "not_idle"
    assert [name for name, *_ in calls] == ["loaded"]


async def test_the_status_is_read_through_the_registered_address(isolated_db, monkeypatch):
    async def probed(_client, *where):
        return None if where[-1] == 2 else (where[1], 1, {"where": where})

    monkeypatch.setattr(omlx_public_probe, "probe_registered_status", probed)
    for address, answer in (((None, None), {}), (("h", 1), {"where": ("seat", "h", 1)}), (("h", 2), {})):
        monkeypatch.setattr(omlx_public_probe, "_resolve_endpoint", lambda _cfg, found=address: found)
        assert await omlx_public_probe.read_status("seat") == answer


@pytest.mark.parametrize("later", [
    _idle(active_requests=1, **_totals(20, 100_000, 0)),
    _idle(waiting_requests=1, **_totals(20, 100_000, 0)),
    _idle(models_loading=1, **_totals(20, 100_000, 0)),  # a load is no request
    _totals(20, 100_000, 0),  # a server that doesn't say how busy it is
])
async def test_a_server_that_stays_in_use_is_left_running(isolated_db, monkeypatch, later):
    calls = await _turned_away(monkeypatch)
    _goes_quiet(monkeypatch)
    await _sweep(later)
    assert calls == []


async def test_a_quiet_server_that_lost_nothing_is_left_alone(isolated_db, monkeypatch):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    for _ in range(3):
        await _sweep(_idle(**_totals(20, 100_000, 0)))
    assert calls == []


@pytest.mark.parametrize(("pid", "restarted"), [(1, True), (2, False)])
async def test_only_a_new_process_forgets_the_loss(isolated_db, monkeypatch, pid, restarted):
    """Start on a server that is already running watches the same process again."""
    monkeypatch.setattr(omlx_restart.process, "watch_exit", lambda _pid, _on_exit: lambda: None)
    calls, _ = _seat(monkeypatch, recorded="same-build", quiet=False)
    _models(monkeypatch)
    omlx_supervisor._life["seat"].watch(1, lambda _status: None)
    assert (await omlx_supervisor.schedule_cache_restart("seat"))["reason"] == "busy"
    _goes_quiet(monkeypatch)
    omlx_supervisor._life["seat"].watch(pid, lambda _status: None)
    for _ in range(3):
        await _sweep(_idle(**_totals(0, 0, 0)))
    assert bool(calls) is restarted


async def test_a_server_that_cannot_say_what_is_loaded_is_not_asked_over_and_over(isolated_db, monkeypatch):
    calls = await _turned_away(monkeypatch)
    _goes_quiet(monkeypatch)
    _models(monkeypatch, readable=False)
    for _ in range(5):
        await _sweep(_idle(**_totals(20, 100_000, 0)))
    assert [name for name, *_ in calls] == ["loaded"]


async def test_a_failed_stop_is_not_tried_again(isolated_db, monkeypatch):
    await _turned_away(monkeypatch)
    _goes_quiet(monkeypatch)
    stops: list[dict] = []

    async def stop(cfg, _keep_reason):
        stops.append(cfg)
        return {"ok": False, "message": "oMLX failed to stop (pid 1)"}

    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop)
    for _ in range(3):
        await _sweep(_idle(**_totals(20, 100_000, 0)))
    assert len(stops) == 1


async def _refused_call() -> str:
    with pytest.raises(omlx_restart.UpgradeAdmissionError) as refused:
        await asyncio.wait_for(_held_call(), 2)
    return str(refused.value)


async def test_a_failed_stop_does_not_send_held_calls_to_a_server_that_may_be_gone(isolated_db, monkeypatch):
    _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch)

    async def stop(_cfg, _keep_reason):
        return {"ok": False, "message": "oMLX failed to stop (pid 1)"}

    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop)
    omlx_supervisor.schedule_cache_restart("seat")
    assert await _refused_call() == (
        "Couldn’t restart the local model server because CORSIA couldn’t stop the server. Check the server in Settings.")


async def test_a_server_that_does_not_start_again_is_not_called_an_upgrade(isolated_db, monkeypatch):
    _seat(monkeypatch, recorded="same-build", start_ok=False)
    _models(monkeypatch)
    omlx_supervisor.schedule_cache_restart("seat")
    assert await _refused_call() == (
        "Couldn’t restart the local model server because CORSIA couldn’t start the server. Check the server in Settings.")


@pytest.mark.parametrize(("ending", "message"), [
    ("cancelled", "The local model server’s restart was cancelled. Check the server and loaded models in Settings."),
    (TimeoutError(), "The local model server wasn’t ready in time. Check the server and loaded models in Settings."),
    (ValueError("boom"), "CORSIA couldn’t get the local model server ready. Check the server and loaded models in Settings."),
])
async def test_a_restart_that_ends_early_is_not_called_an_update(isolated_db, monkeypatch, ending, message):
    _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch)
    stopping, release = asyncio.Event(), asyncio.Event()

    async def stop(_cfg, _keep_reason):
        stopping.set()
        await release.wait()
        raise ending

    monkeypatch.setattr(omlx_supervisor, "_stop_server", stop)
    owner = omlx_supervisor.schedule_cache_restart("seat")
    refused = asyncio.create_task(_refused_call())
    await asyncio.wait_for(stopping.wait(), 2)
    await asyncio.sleep(0)  # the call is held before the restart ends
    if ending == "cancelled":
        owner.cancel()
    else:
        release.set()
    assert await refused == message


async def test_a_server_being_stopped_or_not_run_by_corsia_is_left_alone(isolated_db, monkeypatch):
    _seat(monkeypatch, recorded="same-build")
    assert omlx_supervisor.schedule_cache_restart("someone-elses") is None
    omlx_supervisor._life["seat"] = omlx_restart.Life(stopping=True)
    assert omlx_supervisor.schedule_cache_restart("seat") is None


def _real_sweeps(monkeypatch, answer, *, managed: bool = True):
    """The sweep as it runs, with ``answer`` as the server: one pass for each call. Also the restarts asked for."""
    asked: list[str] = []
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB] * 4)

    async def db(fn, *args, **kwargs):
        return [{"host": "test"}] if fn is network_discovery.get_endpoints else None

    async def headers(*args, **kwargs):
        return {}

    async def reachable(*args, **kwargs):
        pass

    async def respond(_request):
        return httpx.Response(200, json={"status": "ok", "loaded_models": [], **await answer()})

    monkeypatch.setattr(network_discovery, "run_in_db", db)
    monkeypatch.setattr(server_observation, "run_in_db", db)
    monkeypatch.setattr(managed_sweep, "record_reachable", reachable)
    monkeypatch.setattr("llm.providers.omlx_public_probe.public_headers", headers)
    monkeypatch.setattr("llm.managed_omlx_binary.is_corsia_managed_server", lambda _server: managed)
    monkeypatch.setattr(omlx_supervisor, "schedule_cache_restart", asked.append)

    async def sweep() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await network_discovery._sweep_managed(client, {"id": "seat", "port": 1234, "status": "online"})

    return sweep, asked


@pytest.mark.parametrize(("managed", "restarts"), [(True, ["seat"]), (False, [])])
async def test_the_sweep_restarts_only_corsias_own_server(isolated_db, monkeypatch, managed, restarts):
    readings = iter([_totals(100, 1_000_000, 1_000_000), _totals(120, 3_000_000, 1_060_000)])

    async def answer():
        return next(readings)

    sweep, asked = _real_sweeps(monkeypatch, answer, managed=managed)
    for _ in range(2):
        await sweep()
    assert asked == restarts


async def test_a_sweep_overtaken_by_another_changes_nothing(isolated_db, monkeypatch):
    held, release = asyncio.Event(), asyncio.Event()
    readings = iter([_totals(80, 900_000, 890_000), _totals(100, 1_000_000, 990_000),
                     _totals(120, 1_800_000, 1_000_000), _totals(120, 1_800_000, 1_000_000)])

    async def answer():
        reading = next(readings)
        if reading["total_requests"] == 100:
            held.set()
            await release.wait()
        return reading

    sweep, asked = _real_sweeps(monkeypatch, answer)
    await sweep()
    slow = asyncio.create_task(sweep())
    await asyncio.wait_for(held.wait(), 2)
    await sweep()
    assert asked == ["seat"]
    release.set()
    await asyncio.wait_for(slow, 2)
    await sweep()
    assert asked == ["seat"]  # the same answers are not checked again


async def test_a_process_replaced_during_a_sweep_leaves_no_reading(isolated_db, monkeypatch, tmp_path):
    monkeypatch.setattr("infra.config.RUNTIME_DIR", tmp_path)

    def spawned(pid: int) -> None:
        (tmp_path / "omlx-seat.pid").write_text(json.dumps({"pid": pid, "create_time": 1767225600.0 + pid}))

    readings = iter([_totals(100, 1_000_000, 990_000), _totals(101, 1_100_000, 990_000), _totals(102, 1_200_000, 990_000)])

    async def answer():
        reading = next(readings)
        if reading["total_requests"] == 101:
            spawned(2)
        return reading

    spawned(1)
    sweep, asked = _real_sweeps(monkeypatch, answer)
    for _ in range(3):
        await sweep()
    assert asked == []
    window = omlx_cache_loss._windows["seat"]
    assert window.start[0] == 102 and window.needed == omlx_cache_loss.WINDOW_REQUESTS
