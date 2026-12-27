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
    monkeypatch.setattr(local_setup_download, "DOWNLOAD_POLL_SECONDS", 0.01)
    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.05)
    monkeypatch.setattr(local_setup_stop, "_deletes", {})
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


def _writing(folder: Path):
    """A file of this download that oMLX is writing: its partial file, and the lock held for as long as it is written."""
    lock = (_partial(folder) / "part.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def _began_before(folder: Path) -> None:
    """An earlier download of CORSIA's began in ``folder``."""
    operation = local_setup_operation.Operation.for_model(MODEL, "setup")
    local_setup_operation.write(replace(operation, delete_from=str(folder), result={"ok": False}))


async def _deleted() -> None:
    if tasks := local_setup_stop.delete_tasks():
        await asyncio.wait_for(asyncio.wait(tasks), 5)


def _stop(monkeypatch, *, delete_files: bool, on_start=lambda: None, on_cancel=lambda: None,
          downloaded: bool = False, cancel_status: int = 200, ended_as: str = "cancelled",
          stops: int = 1, others: list[dict] | None = None) -> list[tuple[str, str]]:
    """Stop a real setup download of which only oMLX's answers are faked.

    ``on_start`` and ``on_cancel`` are what oMLX does in the folder once asked to download and to cancel.
    """
    calls: list[tuple[str, str]] = []
    cancelled: list[bool] = []
    answered: list[bool] = []

    class Response:
        def __init__(self, body, status_code=200):
            self.body, self.status_code = body, status_code

        def json(self):
            return self.body

    async def admin_request(_cfg, method, path, **_kwargs):
        calls.append((method, path))
        if path == "/hf/download":
            on_start()
            return Response({"success": True, "task": {"task_id": "task-1"}})
        if path == "/hf/tasks":
            asked.set()
            status = "completed" if downloaded else ended_as if answered else "downloading"
            ours = {"task_id": "task-1", "repo_id": MODEL.repository, "status": status}
            return Response({"tasks": [ours, *(others or [])]})
        cancelled.append(True)
        await asyncio.sleep(0.02)  # long enough for a second stop to begin
        answered.append(True)
        if len(cancelled) == 1:
            on_cancel()
        return Response({}, cancel_status)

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
        answers = await asyncio.gather(*(local_setup.cancel_local_setup(delete_files=delete_files and not later)
                                         for later in range(stops)))
        assert answers == [{"ok": True, "cancelled": True}] * stops
        assert local_setup.setup_status()["state"] == "stopped"
        assert not local_setup_operation.read().in_flight
        await _deleted()

    asked = asyncio.Event()
    monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", admin_request)
    monkeypatch.setattr(local_setup_flow, "_setup_new_omlx", setup)
    asyncio.run(scenario())
    assert local_setup._flight.operation_lock is None
    return calls


@pytest.mark.parametrize("index", [True, False], ids=["after config.json", "before config.json"])
def test_the_finished_and_the_partial_file_are_both_gone(monkeypatch, models, index):
    folder = models / MODEL.repository

    def download():
        _write(folder, SHARDS[0], index=index)
        _partial(folder)

    # Another owner's finished model with the same last name.
    other = _write(models / "someone" / MODEL.model, *SHARDS)

    calls = _stop(monkeypatch, delete_files=True, on_start=download)

    assert [path for method, path in calls if method != "GET"] == ["/hf/download", "/hf/cancel/task-1"]
    assert not folder.exists() and not folder.parent.exists()
    assert {path.name for path in other.iterdir()} == {*SHARDS, "config.json", "model.safetensors.index.json"}


def test_a_stop_that_promised_nothing_keeps_the_files(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=False, on_start=lambda: _write(folder, SHARDS[0]))
    assert (folder / SHARDS[0]).exists()


@pytest.mark.parametrize("theirs", [SHARDS[0], "notes.txt"])
def test_files_that_were_there_before_are_kept(monkeypatch, models, theirs):
    """Another tool can have left an unfinished copy in the same folder."""
    folder = _write(models / MODEL.repository, theirs, index=False)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[1]))
    assert {theirs, SHARDS[1]} <= {path.name for path in folder.iterdir()}


def test_what_an_earlier_try_of_ours_left_goes_too(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    _began_before(folder)
    _stop(monkeypatch, delete_files=True)
    assert not folder.exists()


def test_a_copy_finished_since_an_earlier_try_of_ours_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository, *SHARDS)
    _began_before(folder)
    _stop(monkeypatch, delete_files=True)
    assert all((folder / shard).exists() for shard in SHARDS)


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
    assert local_setup_stop._holds_whole_model(_write(tmp_path / "model", *names, index=index)) is whole


def test_a_restart_and_a_new_try_keep_the_note(models):
    noted = str(models / MODEL.repository)
    operation = local_setup_operation.Operation.for_model(MODEL, "setup", "task-1")
    local_setup_operation.write(replace(operation, delete_from=noted))
    local_setup._record_model(MODEL)
    assert local_setup_operation.read().delete_from == noted
    local_setup_operation.write(replace(local_setup_operation.read(), result={"ok": False}))
    assert local_setup._claim_operation("setup")
    local_setup._release_operation_lock()
    assert local_setup_operation.read().delete_from == noted


def test_a_note_about_one_model_says_nothing_about_another(monkeypatch, models):
    _began_before(models / "someone" / "another-model")
    folder = _write(models / MODEL.repository, SHARDS[0])
    _stop(monkeypatch, delete_files=True)
    assert (folder / SHARDS[0]).exists()


def test_a_record_from_before_the_note_never_allows_a_delete(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "setup", "task-1"))
    asyncio.run(local_setup_stop.note_own_download(models, MODEL.repository))
    local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
    assert local_setup_stop.delete_tasks() == [] and (folder / SHARDS[0]).exists()


def test_a_folder_whose_weights_cannot_be_read_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    (folder / "model.safetensors.index.json").write_text("not json")
    _began_before(folder)
    _stop(monkeypatch, delete_files=True)
    assert (folder / SHARDS[0]).exists()


def test_a_download_that_had_finished_is_kept(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=True, downloaded=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert (folder / SHARDS[0]).exists()


@pytest.mark.parametrize("ended_as, kept", [("completed", True), ("unknown", True), ("cancelled", False), ("failed", False)])
def test_when_omlx_has_nothing_to_cancel_only_an_unfinished_download_goes(monkeypatch, models, ended_as, kept):
    """It can have finished since CORSIA last looked."""
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), cancel_status=404, ended_as=ended_as)
    assert folder.exists() is kept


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
    assert local_setup_stop._download_folder(tmp_path, repository) is None


def test_nothing_is_deleted_when_the_model_folder_is_unknown(monkeypatch, models):
    folder = models / MODEL.repository

    async def unknown(_server_id):
        return None

    monkeypatch.setattr(local_setup_download, "download_dir", unknown)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert (folder / SHARDS[0]).exists()


def test_it_waits_for_a_writer_that_is_still_finishing_a_file(monkeypatch, models):
    folder = models / MODEL.repository
    seen: list[bool] = []
    held: list = []

    def finish():
        seen.append(folder.exists())
        (folder / ".cache/huggingface/download/part.incomplete").rename(folder / "tokenizer.json")
        held.pop().close()

    _stop(monkeypatch, delete_files=True, on_start=lambda: held.append(_writing(_write(folder, SHARDS[0]))),
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.1, finish))
    assert seen == [True]
    assert not folder.exists()


def test_a_partial_file_nobody_is_writing_does_not_hold_the_delete(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=True, on_start=lambda: _partial(folder))
    assert not folder.exists()


def test_a_second_stop_during_the_first_does_not_keep_the_files(monkeypatch, models):
    folder = models / MODEL.repository
    published: list[dict] = []
    finish_flight = local_setup.finish_flight
    monkeypatch.setattr(local_setup, "finish_flight", lambda result: published.append(result) or finish_flight(result))
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), stops=2)
    assert not folder.exists()
    assert published == [{"ok": True, "cancelled": True}]


def test_a_file_that_begins_after_the_delete_goes_too(monkeypatch, models):
    """oMLX's cancel can miss a file whose details were still being asked for; it brings the folder back."""
    folder = models / MODEL.repository
    seen: list[bool] = []

    def late():
        seen.append(folder.exists())
        _write(folder, SHARDS[1], index=False)

    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]),
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.15, late))
    assert seen == [False]
    assert not folder.exists()


@pytest.mark.parametrize("asked_for", [MODEL.repository, MODEL.repository.lower()], ids=["same name", "other letter case"])
def test_a_newer_download_of_the_model_by_someone_else_is_left_alone(monkeypatch, models, asked_for):
    """An agent, or the person in oMLX itself, can ask for the same model right after the stop."""
    folder = models / MODEL.repository
    theirs: list[dict] = []

    def begin():
        assert not folder.exists()
        theirs.append({"task_id": "task-2", "repo_id": asked_for, "status": "downloading"})
        _write(folder, SHARDS[1], index=False)

    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), others=theirs,
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.15, begin))
    assert (folder / SHARDS[1]).exists()


def test_the_same_model_started_again_takes_the_folder_over(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    writer = _writing(folder)
    _began_before(folder)

    async def nobody_else(_server_id, _repository):
        return False

    async def scenario():
        local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
        (deleting,) = local_setup_stop.delete_tasks()
        await asyncio.sleep(0.05)
        assert local_setup._claim_operation("setup", MODEL)
        await asyncio.wait_for(local_setup_stop.note_own_download(models, MODEL.repository), 5)
        assert deleting.done()
        writer.close()
        await asyncio.sleep(0.05)

    monkeypatch.setattr(local_setup_download, "being_downloaded", nobody_else)
    asyncio.run(scenario())
    local_setup._release_operation_lock()
    assert (folder / SHARDS[0]).exists()  # an unfinished file of our own, which the new download goes on from
    assert local_setup_operation.read().delete_from == str(folder)


def test_a_folder_that_cannot_be_removed_is_logged_and_left(monkeypatch, models, caplog):
    folder = models / MODEL.repository

    def refused(_folder):
        raise PermissionError("not permitted")

    monkeypatch.setattr(local_setup_stop.shutil, "rmtree", refused)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert folder.exists()
    assert "couldn't delete stopped download" in caplog.text and "reference=" in caplog.text
