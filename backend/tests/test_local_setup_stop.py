"""A stop that promised it deletes this download's folder, and nothing else."""

from __future__ import annotations

import asyncio
import fcntl
import json
from dataclasses import replace
from pathlib import Path

import pytest

from llm import local_setup, local_setup_download, local_setup_flow, local_setup_operation, local_setup_stop
from llm.local_model import LocalModel

MODEL = LocalModel("Jundot/Qwen3.8-27B-oQ4e-mtp", 1_000, 262_144)
SHARDS = ("model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors")


@pytest.fixture
def models(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(local_setup, "_flight", local_setup._Flight())
    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path / "state")
    monkeypatch.setattr(local_setup, "_emit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(local_setup_stop, "STAYS_GONE_SECONDS", 0.05)
    monkeypatch.setattr(local_setup_stop, "POLL_SECONDS", 0.01)
    root = tmp_path / "models"
    root.mkdir()

    async def download_dir(_server_id):
        return root

    monkeypatch.setattr(local_setup_download, "download_dir", download_dir)
    return root


def _write(folder: Path, *names: str, index: bool = True) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"weights")
    if index:
        (folder / "config.json").write_text("{}")
        (folder / "model.safetensors.index.json").write_text(
            json.dumps({"weight_map": {str(number): name for number, name in enumerate(SHARDS)}}))
    return folder


def _partial(folder: Path) -> Path:
    staging = folder / ".cache" / "huggingface" / "download"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "part.incomplete").write_bytes(b"half")
    return staging


def _stop(monkeypatch, *, delete_files: bool, on_start=lambda: None, on_cancel=lambda: None,
          downloaded: bool = False) -> list[tuple[str, str]]:
    """Stop a real setup download of which only oMLX's answers are faked.

    ``on_start`` and ``on_cancel`` are what oMLX does in the folder once asked to download and to cancel.
    """
    calls: list[tuple[str, str]] = []

    class Response:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    async def admin_request(_cfg, method, path, **_kwargs):
        calls.append((method, path))
        if path == "/hf/download":
            on_start()
            return Response({"success": True, "task": {"task_id": "task-1"}})
        if path == "/hf/tasks":
            asked.set()
            return Response({"tasks": [{"task_id": "task-1", "status": "completed" if downloaded else "downloading"}]})
        on_cancel()
        return Response({})

    async def setup(report, _events, _model, **_kwargs):
        local_setup._record_model(MODEL)
        await local_setup._download("server", report, MODEL)
        local_setup.record_downloaded()
        await asyncio.Event().wait()

    async def scenario():
        assert local_setup._claim_operation("setup")
        local_setup.start_flight(local_setup_flow._run_flight(), "Installing")
        await asyncio.wait_for(asked.wait(), 5)
        await asyncio.sleep(0.01)
        assert await local_setup.cancel_local_setup(delete_files=delete_files) == {"ok": True, "cancelled": True}

    asked = asyncio.Event()
    monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", admin_request)
    monkeypatch.setattr(local_setup_flow, "_setup_new_omlx", setup)
    asyncio.run(scenario())
    assert local_setup._flight.operation_lock is None
    return calls


@pytest.mark.parametrize("index", [True, False], ids=["after config.json", "before config.json"])
def test_the_finished_and_the_partial_file_are_both_gone(monkeypatch, models, index):
    folder = _write(models / MODEL.repository, SHARDS[0], index=index)
    staging = _partial(folder)
    # Another owner's finished model with the same last name.
    other = _write(models / "someone" / MODEL.model, *SHARDS)

    calls = _stop(monkeypatch, delete_files=True, on_cancel=lambda: (staging / "part.incomplete").unlink())

    assert calls == [("POST", "/hf/download"), ("GET", "/hf/tasks"), ("POST", "/hf/cancel/task-1")]
    assert not folder.exists() and not folder.parent.exists()
    assert {path.name for path in other.iterdir()} == {*SHARDS, "config.json", "model.safetensors.index.json"}


def test_a_stop_that_promised_nothing_keeps_the_files(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    _stop(monkeypatch, delete_files=False)
    assert (folder / SHARDS[0]).exists()


def test_a_finished_copy_being_refreshed_to_a_new_index_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository, *SHARDS)

    def refresh():
        (folder / "model.safetensors.index.json").write_text(
            json.dumps({"weight_map": {"0": "model-00001-of-00003.safetensors"}}))

    _stop(monkeypatch, delete_files=True, on_start=refresh)
    assert all((folder / shard).exists() for shard in SHARDS)


def test_a_finished_copy_in_a_folder_chosen_mid_download_is_kept(monkeypatch, models, tmp_path):
    """What this download wrote goes, from the folder it was judged in."""
    finished = _write(tmp_path / "second" / MODEL.repository, *SHARDS)
    current = models

    async def download_dir(_server_id):
        return current

    def begin_then_choose_another_folder():
        nonlocal current
        _write(models / MODEL.repository, SHARDS[0])
        current = tmp_path / "second"

    monkeypatch.setattr(local_setup_download, "download_dir", download_dir)
    _stop(monkeypatch, delete_files=True, on_start=begin_then_choose_another_folder)
    assert all((finished / shard).exists() for shard in SHARDS)
    assert not (models / MODEL.repository).exists()


@pytest.mark.parametrize("names, index, whole", [
    ((), False, False),
    ((SHARDS[0],), False, False),
    ((SHARDS[0],), True, False),
    (SHARDS, True, True),
    (SHARDS, False, True),  # oMLX loads every part and never needs the index
    (("model-00001-of-00003.safetensors", "model-00002-of-00003.safetensors"), False, False),
    (("model-00001-of-00001.safetensors",), True, True),  # an index that names other parts
    (("model.safetensors",), True, True),
    (("model.safetensors",), False, True),
    (("model-Q4.gguf",), False, True),
])
def test_what_counts_as_a_whole_model(tmp_path, names, index, whole):
    assert local_setup_stop._holds_whole_model(tmp_path / "absent") is False
    assert local_setup_stop._holds_whole_model(_write(tmp_path / "model", *names, index=index)) is whole


def test_a_restart_keeps_the_note_and_an_older_record_never_allows_a_delete(models):
    for noted, kept in ((str(models), str(models)), ("", ""), (None, "")):
        operation = local_setup_operation.Operation.for_model(MODEL, "setup", "task-1")
        local_setup_operation.write(replace(operation, delete_from=noted))
        local_setup._record_model(MODEL)
        assert local_setup_operation.read().delete_from == kept


def test_a_note_about_one_model_says_nothing_about_another(models):
    operation = local_setup_operation.Operation.for_model(MODEL, "setup", "task-1")
    local_setup_operation.write(replace(operation, delete_from=str(models)))
    local_setup._record_model(LocalModel("someone/another-model", 1_000, 262_144))
    assert local_setup_operation.read().delete_from is None


def test_a_folder_whose_weights_cannot_be_read_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    (folder / "model.safetensors.index.json").write_text("not json")
    _stop(monkeypatch, delete_files=True)
    assert (folder / SHARDS[0]).exists()


def test_a_download_that_had_finished_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    _stop(monkeypatch, delete_files=True, downloaded=True)
    assert (folder / SHARDS[0]).exists()


@pytest.mark.parametrize("linked", ["model", "owner"])
def test_a_linked_folder_is_kept(monkeypatch, models, tmp_path, linked):
    real = tmp_path / "elsewhere"
    link = models / MODEL.repository
    if linked == "model":
        _write(real, SHARDS[0])
        link.parent.mkdir()
        link.symlink_to(real)
    else:
        _write(real / MODEL.model, SHARDS[0])
        link.parent.symlink_to(real)
    _stop(monkeypatch, delete_files=True)
    assert (link / SHARDS[0]).exists()


@pytest.mark.parametrize("repository", ["model", "a/b/c", "../model", "owner/..", "owner/", "/model"])
def test_a_name_that_is_not_one_owner_and_one_model_has_no_folder_to_delete(tmp_path, repository):
    assert local_setup_stop._own_folder(tmp_path, repository) is None


def test_nothing_is_deleted_when_the_model_folder_is_unknown(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])

    async def unknown(_server_id):
        return None

    monkeypatch.setattr(local_setup_download, "download_dir", unknown)
    _stop(monkeypatch, delete_files=True)
    assert (folder / SHARDS[0]).exists()


def test_it_waits_for_a_writer_that_is_still_finishing_a_file(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    staging = _partial(folder)
    lock = (staging / "part.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    seen: list[bool] = []

    def finish():
        seen.append(folder.exists())
        (staging / "part.incomplete").rename(folder / "tokenizer.json")
        lock.close()

    _stop(monkeypatch, delete_files=True, on_cancel=lambda: asyncio.get_running_loop().call_later(0.1, finish))
    assert seen == [True]
    assert not folder.exists()


def test_a_folder_the_writer_makes_again_is_deleted_too(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    made_again: list[bool] = []

    def late_write():
        made_again.append(not folder.exists())
        _write(folder, "late.json", index=False)

    monkeypatch.setattr(local_setup_stop, "STAYS_GONE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_cancel=lambda: asyncio.get_running_loop().call_later(0.1, late_write))
    assert made_again == [True]
    assert not folder.exists()


def test_a_writer_that_never_ends_leaves_the_files_and_the_stop_still_succeeds(monkeypatch, models, caplog):
    folder = _write(models / MODEL.repository, SHARDS[0])
    _partial(folder)
    monkeypatch.setattr(local_setup_stop, "WRITER_WAIT_SECONDS", 0.05)
    _stop(monkeypatch, delete_files=True)
    assert (folder / SHARDS[0]).exists()
    assert "couldn't delete stopped download" in caplog.text and "reference=" in caplog.text


def test_a_second_stop_waits_for_the_delete_and_no_download_can_start_meanwhile(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    staging = _partial(folder)

    async def scenario():
        async def flight():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await local_setup.end_stopped_flight()
                raise

        assert local_setup._claim_operation("setup", MODEL)
        await local_setup_stop.note_own_download(models, MODEL.repository)
        local_setup.start_flight(flight(), "Downloading")
        local_setup._flight.server_id = "server"
        await asyncio.sleep(0)
        first = asyncio.create_task(local_setup.cancel_local_setup(delete_files=True))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(local_setup.cancel_local_setup())
        await asyncio.sleep(0.05)
        assert not first.done() and not second.done()
        assert (await local_setup_flow.begin_local_setup())["in_progress"] is True
        (staging / "part.incomplete").unlink()
        assert [await first, await second] == [{"ok": True, "cancelled": True}] * 2

    asyncio.run(scenario())
    assert not folder.exists()
