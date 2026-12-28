"""A stop that promised it deletes this download's folder, and nothing else."""

from __future__ import annotations

import asyncio
import fcntl
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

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
    monkeypatch.setattr(local_setup_download, "DOWNLOAD_BACKGROUND_POLL_SECONDS", 0.02)
    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.05)
    monkeypatch.setattr(local_setup_stop, "_deletes", {})
    root = tmp_path / "models"
    root.mkdir()

    async def download_dir(_server_id):
        return root

    monkeypatch.setattr(local_setup_download, "download_dir", download_dir)
    return root


def _write(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"weights")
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
          stops: int = 1, others: list[dict] | None = None,
          looks: list | None = None) -> list[tuple[str, str]]:
    """Stop a real setup download of which only oMLX's answers are faked.

    ``on_start`` and ``on_cancel`` are what oMLX does in the folder once asked to download and to cancel.
    ``looks`` is how oMLX fails to answer each look after the stop: a status, or an error; it answers once they run out.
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
            if answered and looks:
                failure = looks.pop(0)
                if isinstance(failure, Exception):
                    raise failure
                return Response({}, failure)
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


def test_the_finished_and_the_partial_file_are_both_gone(monkeypatch, models):
    folder = models / MODEL.repository

    def download():
        _write(folder, SHARDS[0])
        _partial(folder)

    # Another owner's finished model with the same last name.
    other = _write(models / "someone" / MODEL.model, *SHARDS)

    calls = _stop(monkeypatch, delete_files=True, on_start=download)

    assert [path for method, path in calls if method != "GET"] == ["/hf/download", "/hf/cancel/task-1"]
    assert not folder.exists() and not folder.parent.exists()
    assert {path.name for path in other.iterdir()} == set(SHARDS)


def test_a_stop_that_promised_nothing_keeps_the_files(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=False, on_start=lambda: _write(folder, SHARDS[0]))
    assert (folder / SHARDS[0]).exists()


@pytest.mark.parametrize("theirs", [SHARDS[0], "notes.txt"])
def test_files_that_were_there_before_are_kept(monkeypatch, models, theirs):
    """Another tool can have left an unfinished copy in the same folder."""
    folder = _write(models / MODEL.repository, theirs)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[1]))
    assert {theirs, SHARDS[1]} <= {path.name for path in folder.iterdir()}


def test_files_that_arrive_after_a_finished_delete_are_kept(monkeypatch, models):
    """The earlier stop says nothing about what someone puts there afterwards."""
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert not folder.exists() and local_setup_stop.delete_tasks() == []
    _write(folder, SHARDS[0], "notes.txt")
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[1]))
    assert {SHARDS[0], SHARDS[1], "notes.txt"} <= {path.name for path in folder.iterdir()}


def test_what_an_earlier_try_left_is_kept(monkeypatch, models):
    """Someone can have added to it since, and nothing on the disk says who wrote which file."""
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=False, on_start=lambda: _write(folder, SHARDS[0]))
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[1]))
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


def test_a_new_download_does_not_inherit_the_folder(models):
    _began_before(models / MODEL.repository)
    assert local_setup._claim_operation("setup")
    assert local_setup_operation.read().delete_from is None
    local_setup._record_model(MODEL)
    local_setup._release_operation_lock()
    assert local_setup_operation.read().delete_from is None


def test_a_record_from_before_the_note_never_allows_a_delete(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    local_setup_operation.write(local_setup_operation.Operation.for_model(MODEL, "setup", "task-1"))
    asyncio.run(local_setup_stop.note_own_download(models, MODEL.repository))
    local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
    assert local_setup_stop.delete_tasks() == [] and (folder / SHARDS[0]).exists()


def test_a_folder_that_cannot_be_read_is_kept(monkeypatch, models):
    folder = models / MODEL.repository

    def refused(_folder):
        raise PermissionError("not permitted")

    monkeypatch.setattr(local_setup_stop, "_is_empty", refused)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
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
        _writing(folder).close()
        (folder / "assets").mkdir()  # made for a file in a subfolder before that file is written

    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]),
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.15, late))
    assert seen == [False]
    assert not folder.exists()


@pytest.mark.parametrize("names", [(*SHARDS, "notes.txt"), ("assets/voice.bin",)], ids=["a whole copy", "in a subfolder"])
@pytest.mark.parametrize("writing", [False, True], ids=["nobody writing", "their next file being written"])
def test_files_put_there_once_the_folder_is_gone_are_kept(monkeypatch, models, names, writing):
    """oMLX doesn't list a copy made by hand or by another program, so only the files themselves show it."""
    folder = models / MODEL.repository
    remove, held = local_setup_stop.shutil.rmtree, []

    def removed_then_filled(gone):
        remove(gone)
        for name in names:
            _write((folder / name).parent, Path(name).name)
        held.append(_writing(folder))
        if not writing:
            held[-1].close()

    monkeypatch.setattr(local_setup_stop.shutil, "rmtree", removed_then_filled)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    held[-1].close()
    assert len(held) == 1
    assert all((folder / name).exists() for name in names)
    assert (folder / ".cache/huggingface/download/part.incomplete").exists()


def test_files_put_there_after_a_stop_that_found_no_folder_are_kept(monkeypatch, models):
    folder = models / MODEL.repository
    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True,
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.15, lambda: _write(folder, *SHARDS)))
    assert all((folder / name).exists() for name in SHARDS)


@pytest.mark.parametrize("asked_for", [MODEL.repository, MODEL.repository.lower()], ids=["same name", "other letter case"])
def test_a_newer_download_of_the_model_by_someone_else_is_left_alone(monkeypatch, models, asked_for):
    """An agent, or the person in oMLX itself, can ask for the same model right after the stop."""
    folder = models / MODEL.repository
    theirs: list[dict] = []

    def begin():
        assert not folder.exists()
        theirs.append({"task_id": "task-2", "repo_id": asked_for, "status": "downloading"})
        _partial(folder)  # between two tries of its first file: no lock, and no whole file yet

    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), others=theirs,
          on_cancel=lambda: asyncio.get_running_loop().call_later(0.15, begin))
    assert (folder / ".cache/huggingface/download/part.incomplete").exists()


def _omlx_silent(monkeypatch, failure: int | Exception) -> asyncio.Event:
    """oMLX that doesn't say what it is downloading until the returned event is set."""
    answering = asyncio.Event()

    class Response:
        def __init__(self):
            self.status_code = 200 if answering.is_set() else failure

        def json(self):
            return {"tasks": []}

    async def admin_request(*_args, **_kwargs):
        if isinstance(failure, Exception) and not answering.is_set():
            raise failure
        return Response()

    monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", admin_request)
    return answering


@pytest.mark.parametrize("failure", [503, ConnectionError("refused")], ids=["an error status", "no answer"])
def test_silence_from_omlx_never_ends_the_delete(monkeypatch, models, caplog, failure):
    """Nothing is learned from a look without an answer, so it neither deletes anything nor uses the time up."""
    folder = _write(models / MODEL.repository, SHARDS[0])
    _began_before(folder)
    answering = _omlx_silent(monkeypatch, failure)

    async def scenario():
        local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
        (deleting,) = local_setup_stop.delete_tasks()
        await asyncio.sleep(local_setup_stop.LATE_FILE_SECONDS * 6)
        assert not deleting.done() and (folder / SHARDS[0]).exists()
        assert caplog.text.count("reference=") == 1  # said once, not at every look
        answering.set()
        await asyncio.wait_for(asyncio.wait({deleting}), 5)

    asyncio.run(scenario())
    assert not folder.exists()


def test_closing_corsia_ends_a_delete_that_waits_for_omlx(monkeypatch, models):
    folder = _write(models / MODEL.repository, SHARDS[0])
    _began_before(folder)
    _omlx_silent(monkeypatch, 503)

    async def scenario():
        local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
        (deleting,) = local_setup_stop.delete_tasks()
        await asyncio.sleep(0.05)
        deleting.cancel()
        await asyncio.wait_for(asyncio.wait({deleting}), 5)
        assert deleting.cancelled() and local_setup_stop.delete_tasks() == []

    asyncio.run(scenario())
    assert (folder / SHARDS[0]).exists()


def test_a_new_download_does_not_wait_for_the_next_look_at_a_silent_omlx(monkeypatch, models):
    """Those looks are far apart."""
    folder = _write(models / MODEL.repository, SHARDS[0])
    _began_before(folder)
    _omlx_silent(monkeypatch, 503)
    monkeypatch.setattr(local_setup_download, "DOWNLOAD_BACKGROUND_POLL_SECONDS", 30.0)

    async def scenario():
        local_setup_stop.delete_stopped_download(local_setup_operation.read(), "server")
        await asyncio.sleep(0.05)
        assert local_setup._claim_operation("setup", MODEL)
        await asyncio.wait_for(local_setup_stop.note_own_download(models, MODEL.repository), 2)

    asyncio.run(scenario())
    local_setup._release_operation_lock()
    assert (folder / SHARDS[0]).exists()


@pytest.mark.parametrize("failure", [503, ConnectionError("refused")], ids=["an error status", "no answer"])
def test_the_files_go_once_omlx_says_nobody_is_downloading_the_model(monkeypatch, models, failure):
    folder = models / MODEL.repository
    monkeypatch.setattr(local_setup_stop, "LATE_FILE_SECONDS", 0.3)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), looks=[failure] * 3)
    assert not folder.exists()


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
    assert (folder / SHARDS[0]).exists()  # which the new download goes on from
    assert local_setup_operation.read().delete_from == ""


def test_a_folder_that_cannot_be_removed_is_logged_and_left(monkeypatch, models, caplog):
    folder = models / MODEL.repository

    def refused(_folder):
        raise PermissionError("not permitted")

    monkeypatch.setattr(local_setup_stop.shutil, "rmtree", refused)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert folder.exists()
    assert "couldn't delete stopped download" in caplog.text and "reference=" in caplog.text


def _stop_after_a_restart(monkeypatch, *, omlx_lists: list[str], on_start, meanwhile=lambda: None) -> None:
    """Restart CORSIA in the middle of a real setup download, then stop it. ``omlx_lists``: the running ids by then."""
    tasks: list[dict] = []
    requests: list[str] = []

    def running(task_id):
        return {"task_id": task_id, "repo_id": MODEL.repository, "status": "downloading"}

    async def admin_request(_cfg, _method, path, **_kwargs):
        if path == "/hf/download":
            requests.append(path)
            tasks.append(running(f"request-{len(requests)}"))
            on_start()
            return SimpleNamespace(status_code=200, json=lambda: {"success": True, "task": tasks[-1]})
        if path.startswith("/hf/cancel/"):
            (task,) = [task for task in tasks if path.endswith("/" + task["task_id"])]
            task["status"] = "cancelled"
        return SimpleNamespace(status_code=200, json=lambda: {"tasks": tasks})

    async def setup(report, _events, _model, **_kwargs):
        local_setup._record_model(MODEL)
        await local_setup._download("server", report, MODEL)

    async def followed():
        while not (tasks and local_setup._flight.downloading and local_setup_operation.read().task_id == tasks[-1]["task_id"]):
            await asyncio.sleep(0.01)

    async def scenario():
        assert local_setup._claim_operation("setup")
        local_setup.start_flight(local_setup_flow._run_flight(), "Installing")
        await asyncio.wait_for(followed(), 5)
        ending = local_setup.flight_task()
        ending.cancel()
        await asyncio.wait({ending})
        local_setup._flight = local_setup._Flight()
        tasks[:] = [running(task_id) for task_id in omlx_lists]
        meanwhile()
        assert await local_setup_flow.resume_pending_setup()
        await asyncio.wait_for(followed(), 5)
        assert await local_setup.cancel_local_setup(delete_files=True) == {"ok": True, "cancelled": True}
        await _deleted()

    monkeypatch.setattr("llm.providers.omlx_endpoints.admin_request", admin_request)
    monkeypatch.setattr(local_setup_flow, "_setup_new_omlx", setup)
    monkeypatch.setattr(local_setup_flow, "local_memory_ok", lambda: True)
    asyncio.run(scenario())
    assert len(requests) == (1 if omlx_lists else 2)


@pytest.mark.parametrize("omlx_lists", [["request-1"], ["another-id"]], ids=["oMLX kept running", "oMLX restarted too"])
def test_a_stop_after_corsia_restarted_deletes_the_files(monkeypatch, models, omlx_lists):
    folder = models / MODEL.repository
    _stop_after_a_restart(monkeypatch, omlx_lists=omlx_lists, on_start=lambda: _write(folder, SHARDS[0]))
    assert not folder.exists()


def test_a_download_asked_for_again_after_a_restart_keeps_what_was_there_by_then(monkeypatch, models):
    """oMLX forgot the first one, so anyone can have written in the folder since."""
    folder = models / MODEL.repository
    _stop_after_a_restart(monkeypatch, omlx_lists=[], on_start=lambda: _write(folder, SHARDS[0]),
                          meanwhile=lambda: _write(folder, "notes.txt"))
    assert {SHARDS[0], "notes.txt"} <= {path.name for path in folder.iterdir()}


def test_a_download_asked_for_again_into_an_empty_folder_is_deleted_at_a_stop(monkeypatch, models, tmp_path):
    """The model folder can have changed while CORSIA was closed: the one that is written now goes, not the old one."""
    old, new = models / MODEL.repository, tmp_path / "second" / MODEL.repository
    current = models

    async def download_dir(_server_id):
        return current

    def choose_another_folder():
        nonlocal current
        current = tmp_path / "second"

    monkeypatch.setattr(local_setup_download, "download_dir", download_dir)
    _stop_after_a_restart(monkeypatch, omlx_lists=[], meanwhile=choose_another_folder,
                          on_start=lambda: _write(current / MODEL.repository, SHARDS[0]))
    assert (old / SHARDS[0]).exists() and not new.exists()
