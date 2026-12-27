"""CORSIA's own oMLX server that can no longer see its disk cache is restarted once, after its calls finish."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from llm import managed_sweep, network_discovery, server_observation
from llm.providers import omlx_cache_loss, omlx_restart, omlx_supervisor
from test_omlx_upgrade import _seat
from test_omlx_upgrade_startup_order import _finish

GB = 10**9


@pytest.fixture(autouse=True)
def _no_earlier_window(monkeypatch):
    monkeypatch.setattr(omlx_cache_loss, "_window_start", {})


def _totals(requests: int, prompt: int, cached: int) -> dict:
    return {"total_requests": requests, "total_prompt_tokens": prompt, "total_cached_tokens": cached}


@pytest.mark.parametrize(("later", "suspected"), [
    (_totals(120, 3_000_000, 1_060_000), True),  # 6% of the new prompt tokens reused
    (_totals(120, 3_000_000, 2_900_000), False),  # 95% reused
    (_totals(119, 3_000_000, 1_060_000), False),  # too few requests to say
    (_totals(120, 1_000_000, 1_000_000), False),  # requests that carried no prompt
    (_totals(30, 600_000, 0), False),  # a new process, counting from zero
    ({"status": "ok"}, False),  # a server that reports no totals
])
def test_low_reuse_is_read_from_the_change_in_totals(later, suspected):
    assert not omlx_cache_loss.reuse_looks_lost("seat", _totals(100, 1_000_000, 1_000_000))
    assert omlx_cache_loss.reuse_looks_lost("seat", later) is suspected


def test_each_window_is_read_once():
    omlx_cache_loss.reuse_looks_lost("seat", _totals(0, 0, 0))
    assert omlx_cache_loss.reuse_looks_lost("seat", _totals(20, 100_000, 0))
    assert not omlx_cache_loss.reuse_looks_lost("seat", _totals(20, 100_000, 0))
    assert not omlx_cache_loss.reuse_looks_lost("seat", _totals(39, 200_000, 0))
    assert omlx_cache_loss.reuse_looks_lost("seat", _totals(40, 200_000, 0))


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


def _models(monkeypatch, *, loading: bool = False, readable: bool = True) -> None:
    """What the server says about its models just before it would be stopped."""
    async def status(_cfg):
        return [{"id": "A/first-oQ4e-mtp", "loaded": True, "is_loading": False},
                {"id": "C/third", "loaded": False, "is_loading": loading}] if readable else None

    monkeypatch.setattr("llm.providers.omlx_lifecycle.read_models_status", status)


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


@pytest.mark.parametrize(("models", "reason"), [({"loading": True}, "busy"), ({"readable": False}, "loaded_unknown")])
async def test_a_model_that_is_loading_is_not_cut_off(isolated_db, monkeypatch, models, reason):
    calls, _ = _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch, **models)
    owner = omlx_supervisor.schedule_cache_restart("seat")
    assert await asyncio.wait_for(_held_call(), 2) == "answered"
    assert (await owner)["reason"] == reason
    assert [name for name, *_ in calls] == ["loaded"]


async def _refused_call() -> str:
    with pytest.raises(omlx_restart.UpgradeAdmissionError) as refused:
        await asyncio.wait_for(_held_call(), 2)
    return str(refused.value)


async def test_a_failed_stop_does_not_send_held_calls_to_a_server_that_may_be_gone(isolated_db, monkeypatch):
    _seat(monkeypatch, recorded="same-build")
    _models(monkeypatch)

    async def stop(_cfg):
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

    async def stop(_cfg):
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


@pytest.mark.parametrize(("managed", "restarts"), [(True, ["seat"]), (False, [])])
async def test_the_sweep_restarts_only_corsias_own_server(isolated_db, monkeypatch, managed, restarts):
    asked: list[str] = []
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    readings = iter([_totals(100, 1_000_000, 1_000_000), _totals(120, 3_000_000, 1_060_000)])

    async def db(fn, *args, **kwargs):
        return [{"host": "test"}] if fn is network_discovery.get_endpoints else None

    async def headers(*args, **kwargs):
        return {}

    async def reachable(*args, **kwargs):
        pass

    monkeypatch.setattr(network_discovery, "run_in_db", db)
    monkeypatch.setattr(server_observation, "run_in_db", db)
    monkeypatch.setattr(managed_sweep, "record_reachable", reachable)
    monkeypatch.setattr("llm.providers.omlx_public_probe.public_headers", headers)
    monkeypatch.setattr("llm.managed_omlx_binary.is_corsia_managed_server", lambda _server: managed)
    monkeypatch.setattr(omlx_supervisor, "schedule_cache_restart", asked.append)
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"status": "ok", "loaded_models": [], **next(readings)}))
    async with httpx.AsyncClient(transport=transport) as client:
        for _ in range(2):
            await network_discovery._sweep_managed(client, {"id": "seat", "port": 1234, "status": "online"})
    assert asked == restarts
