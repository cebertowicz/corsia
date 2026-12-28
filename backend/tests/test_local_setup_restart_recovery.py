from __future__ import annotations

import asyncio
import itertools
import json
from types import SimpleNamespace

import pytest

from llm import local_setup, local_setup_download, local_setup_operation, local_setup_flow
from llm.local_model import LocalModel

MODEL = LocalModel("Jundot/Qwen3.8-27B-oQ4e-mtp", 16_971_681_558, 262_144)


@pytest.fixture(autouse=True)
def isolated_operation(monkeypatch, tmp_path):
    monkeypatch.setattr(local_setup, "_flight", local_setup._Flight())
    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path)
    monkeypatch.setattr(local_setup, "_emit", lambda *_args, **_kwargs: None)


def test_recovery_follows_the_recorded_task_without_posting_another_download(monkeypatch):
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "setup", "task-1"))
    calls: list[tuple[str, str]] = []

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"tasks": [{"task_id": "task-1", "status": "completed"}]}

    async def admin_request(_cfg, method, path, **_kwargs):
        calls.append((method, path))
        return Response()

    monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", admin_request)

    asyncio.run(local_setup._wait_for_download("server", lambda _stage: None, MODEL))

    assert calls == [("GET", "/hf/tasks")]


def test_restart_resumes_the_recorded_setup_model_under_the_operation_lock(monkeypatch):
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "setup", "task-1"))
    observed: dict[str, object] = {}
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda *_args: True)

    async def run_flight(*, model=None, on_stage=None):
        observed.update({"model": model, "locked": local_setup._flight.operation_lock})
        local_setup_operation.clear()
        local_setup._release_operation_lock()
        return {"ok": True}

    monkeypatch.setattr(local_setup_flow, "_run_flight", run_flight)

    async def scenario():
        assert await local_setup_flow.resume_pending_setup() is True
        # Welcome and the sources panel show the resumed model while it downloads.
        assert local_setup.flight_model() == MODEL
        await local_setup._flight.task

    asyncio.run(scenario())

    assert observed["model"] == MODEL
    assert observed["locked"] is not None


def test_restart_dispatches_a_settings_record_to_its_own_completion_path(monkeypatch):
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "settings", "task-1"))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda *_args: True)
    observed: list[LocalModel] = []

    async def resume_settings(model):
        observed.append(model)
        return {"ok": True}

    monkeypatch.setattr("llm.local_settings_download._run_flight", resume_settings)

    async def scenario():
        assert await local_setup_flow.resume_pending_setup() is True
        await local_setup._flight.task

    asyncio.run(scenario())
    assert observed == [MODEL]


def test_setup_during_a_settings_recovery_stays_in_progress_and_never_adopts_the_model(monkeypatch):
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "settings", "task-1"))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda *_args: True)
    recorded: list[LocalModel] = []

    async def resume_settings(_model):
        await release.wait()
        return {"ok": True}

    release = asyncio.Event()
    monkeypatch.setattr("llm.local_settings_download._run_flight", resume_settings)
    monkeypatch.setattr("llm.local_model.record_set_up", recorded.append)

    async def scenario():
        result = await local_setup_flow.begin_local_setup()
        assert result["in_progress"] is True
        assert local_setup._flight.kind == "settings"
        assert local_setup._flight.model == MODEL
        assert recorded == []
        release.set()
        await local_setup._flight.task

    asyncio.run(scenario())
    assert recorded == []


def test_a_record_on_a_mac_now_below_24_gib_is_discarded(monkeypatch):
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "setup", "task-1"))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda *_args: False)

    assert asyncio.run(local_setup_flow.resume_pending_setup()) is False
    assert local_setup_operation.read() is None and not local_setup_operation.record_path().exists()


def test_a_record_from_before_the_recommender_is_ignored_and_a_fresh_setup_starts(monkeypatch):
    # A record naming a profile id has no model to resume, so setup starts over and picks.
    local_setup_operation.record_path().write_text(
        json.dumps({"profile_id": "qwen-27b-oq4e", "kind": "setup", "task_id": "task-1"}))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda *_args: True)

    started: list[object] = []

    async def run_flight(*, model=None, **_kwargs):
        started.append(model)
        return {"ok": True}

    monkeypatch.setattr(local_setup_flow, "_run_flight", run_flight)

    async def scenario():
        assert await local_setup_flow.resume_pending_setup() is False
        result = await local_setup_flow.begin_local_setup()
        assert result["in_progress"] is True
        await local_setup._flight.task
        local_setup._release_operation_lock()

    asyncio.run(scenario())

    assert started == [None]


@pytest.mark.parametrize("onboarding", [True, False])
def test_restart_preserves_the_download_origin(monkeypatch, onboarding):
    local_setup_operation.write(local_setup_operation.Operation.for_model(
        MODEL, "setup", "task-origin", onboarding=onboarding,
    ))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda: True)
    observed = []

    async def resumed(*, model):
        observed.append((model, local_setup._flight.onboarding))
        local_setup.finish_flight({"ok": True})
        return {"ok": True}

    monkeypatch.setattr(local_setup_flow, "_run_flight", resumed)

    async def scenario():
        assert await local_setup_flow.resume_pending_setup()
        await local_setup.flight_task()

    asyncio.run(scenario())
    assert observed == [(MODEL, onboarding)]


def test_retired_starter_record_is_cleared_without_starting_a_managed_flight(monkeypatch):
    local_setup_operation.record_path().write_text(json.dumps({
        "model": {"repository": MODEL.repository, "download_size_bytes": MODEL.download_size_bytes,
                  "context_window": MODEL.context_window},
        "kind": "starter", "task_id": "task-1",
    }))
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda: True)
    monkeypatch.setattr(local_setup_flow, "_run_flight", lambda **_kwargs: pytest.fail("must not start managed setup"))

    assert asyncio.run(local_setup_flow.resume_pending_setup()) is False
    assert local_setup_operation.read() is None
    assert not local_setup_operation.record_path().exists()


class _Omlx:
    """oMLX's downloads. It refuses one it is already running, and a restart of it changes a running one's id."""

    def __init__(self, *tasks):
        self.tasks, self.calls = list(tasks), []

    async def __call__(self, _cfg, method, path, **_kwargs):
        self.calls.append((method, path))
        if path == "/hf/download":
            if any(task["status"] == "downloading" for task in self.tasks):
                return _answer({"detail": "already in progress"}, 400)
            self.tasks.append({"task_id": "asked-again", "repo_id": MODEL.repository, "status": "completed"})
            return _answer({"success": True, "task": self.tasks[-1]})
        listed = [dict(task) for task in self.tasks]
        for task in self.tasks:
            if task["repo_id"].casefold() == MODEL.repository.casefold() and task["status"] == "downloading":
                task["status"] = "completed"
        return _answer({"tasks": listed})


def _answer(body, status=200):
    return SimpleNamespace(status_code=status, json=lambda: body)


def _task(task_id, status="downloading", repository=MODEL.repository):
    return {"task_id": task_id, "repo_id": repository, "status": status}


@pytest.fixture
def restart(monkeypatch, tmp_path):
    """Restart CORSIA over a saved download, up to the first step after the download."""

    def run(kind, omlx):
        async def server(*_args, **_kwargs):
            return "server", 1, False

        async def managed(*_args):
            return "server", 1

        async def model_dir(_server):
            return tmp_path / "models"

        async def followed_to_the_end(*_args):
            reached.append(local_setup_operation.read().task_id)
            raise RuntimeError("stop here")

        reached: list[str | None] = []
        monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", omlx)
        monkeypatch.setattr("llm.local_sources.local_server_for_install", server)
        monkeypatch.setattr("llm.local_settings_download.start_managed_omlx", managed)
        monkeypatch.setattr("llm.local_setup_download.download_dir", model_dir)
        monkeypatch.setattr("llm.local_setup_download.DOWNLOAD_POLL_SECONDS", 0)
        monkeypatch.setattr(local_setup, "require_free_disk", lambda *_args: None)
        monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda: True)
        monkeypatch.setattr(local_setup_flow, "require_own_name", followed_to_the_end)
        monkeypatch.setattr("llm.local_settings_download.note_reachable", followed_to_the_end)
        local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, kind, "saved"))

        async def scenario():
            assert await local_setup_flow.resume_pending_setup()
            await asyncio.wait({local_setup.flight_task()})

        asyncio.run(scenario())
        return reached

    return run


@pytest.mark.parametrize("kind", ["setup", "settings"])
def test_a_restart_goes_on_following_the_download_omlx_still_runs(restart, kind):
    omlx = _Omlx(_task("saved"))

    assert restart(kind, omlx) == ["saved"]
    assert {method for method, _path in omlx.calls} == {"GET"}


@pytest.mark.parametrize("kind", ["setup", "settings"])
def test_a_restart_finds_the_download_again_when_omlx_restarted_too(restart, kind):
    omlx = _Omlx(_task("another-model", repository="Jundot/Other"), _task("earlier-try", "failed"),
                 _task("new-id", repository=MODEL.repository.lower()))

    assert restart(kind, omlx) == ["new-id"]
    assert {method for method, _path in omlx.calls} == {"GET"}


@pytest.mark.parametrize("kind", ["setup", "settings"])
def test_a_restart_asks_again_when_omlx_no_longer_lists_the_download(restart, kind):
    omlx = _Omlx()

    assert restart(kind, omlx) == ["asked-again"]
    assert omlx.calls.count(("POST", "/hf/download")) == 1


@pytest.mark.parametrize("kind", ["setup", "settings"])
def test_a_restart_reports_a_download_that_failed_or_was_cancelled_meanwhile(restart, kind):
    omlx = _Omlx(_task("saved", "cancelled"))

    assert restart(kind, omlx) == []
    assert local_setup._flight.result["ok"] is False
    assert {method for method, _path in omlx.calls} == {"GET"}


def test_a_download_that_omlx_never_lists_is_asked_for_once(restart, monkeypatch):
    omlx = _Omlx()
    monkeypatch.setattr(omlx, "tasks", type("Unlisted", (list,), {"__iter__": lambda _self: iter(())})())

    assert restart("setup", omlx) == []
    assert local_setup._flight.result["ok"] is False
    assert omlx.calls.count(("POST", "/hf/download")) == 1


@pytest.mark.parametrize("kind", ["setup", "settings"])
def test_a_download_is_followed_to_its_end_however_long_it_takes(restart, monkeypatch, kind):
    days = itertools.count()
    monkeypatch.setattr(local_setup_download, "time", SimpleNamespace(monotonic=lambda: next(days) * 86_400.0))
    monkeypatch.setattr(local_setup_download, "DOWNLOAD_BACKGROUND_POLL_SECONDS", 0)

    assert restart(kind, _Omlx(_task("saved"))) == ["saved"]
