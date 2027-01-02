"""A stop that promised it deletes this download's folder, and nothing else."""

from __future__ import annotations

import asyncio
import shutil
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


def _markers(folder: Path) -> Path:
    """What a file that oMLX's cancel missed leaves: its lock and details, and the folders made for it."""
    staging = folder / ".cache" / "huggingface" / "download"
    (staging / "assets").mkdir(parents=True, exist_ok=True)
    (folder / "assets").mkdir(exist_ok=True)
    (staging / "assets" / "voice.bin.lock").touch()
    (staging / "config.json.metadata").write_text("details")
    (staging.parent / ".gitignore").write_text("*")
    return staging


def _began_before(folder: Path) -> None:
    """An earlier download of CORSIA's began in ``folder``."""
    operation = local_setup_operation.Operation.for_model(MODEL, "setup")
    local_setup_operation.write(replace(operation, delete_from=str(folder), result={"ok": False}))


def _stop(monkeypatch, *, delete_files: bool, on_start=lambda: None, on_cancel=lambda: None,
          downloaded: bool = False, cancel_status: int = 200, ended_as: str = "cancelled",
          waits: tuple[float, ...] = (0.02,), overlapping: tuple[bool, ...] = (), ends_itself: bool = False,
          refused_first: bool = False, others: list[dict] | None = None, afterwards=None, looks: list | None = None) -> list[tuple[str, str]]:
    """Stop a real setup download of which only oMLX's answers are faked.

    ``on_start`` and ``on_cancel`` are what oMLX does in the folder once asked to download and to cancel.
    ``overlapping`` are further stops made at the same moment, each with its own ``delete_files``; ``waits`` is how long
    oMLX takes to answer each stop. With ``ends_itself`` its list already says the download ended while it takes that long.
    With ``refused_first`` an earlier stop that promised to delete is refused by oMLX.
    ``afterwards`` is awaited once the stop has answered.
    ``looks`` is how oMLX fails to answer each question after the stop: a status, or an error; it answers once they run out.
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
            ended = answered or (ends_itself and cancelled)
            status = "completed" if downloaded else ended_as if ended else "downloading"
            ours = {"task_id": "task-1", "repo_id": MODEL.repository, "status": status}
            return Response({"tasks": [ours, *(others or [])]})
        if refusals:
            return Response({}, refusals.pop())
        cancelled.append(True)
        await asyncio.sleep(waits[len(cancelled) - 1])  # long enough for a second stop to begin
        answered.append(True)
        if len(answered) == 1:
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
        if refusals:
            with pytest.raises(RuntimeError):
                await local_setup.cancel_local_setup(delete_files=True)
        stops = (delete_files, *overlapping)
        answers = await asyncio.gather(*(local_setup.cancel_local_setup(delete_files=promised) for promised in stops))
        assert answers == [{"ok": True, "cancelled": True}] * len(stops)
        assert local_setup.setup_status()["state"] == "stopped"
        assert not local_setup_operation.read().in_flight
        if afterwards is not None:
            await afterwards()

    refusals = [500] if refused_first else []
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
    assert not folder.parent.exists()  # the copy that was moved aside is gone too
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
    assert not folder.exists()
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
    assert local_setup_stop.take_stopped_download(local_setup_operation.read()) is None
    assert (folder / SHARDS[0]).exists()


def test_a_folder_that_cannot_be_read_is_kept(monkeypatch, models):
    folder = _write(models / MODEL.repository)
    closed = folder / "theirs"
    closed.mkdir(mode=0o000)
    try:
        _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    finally:
        closed.chmod(0o700)  # so pytest can clean up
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


def test_when_the_model_is_being_downloaded_again_by_someone_else_nothing_goes(monkeypatch, models):
    """This download had ended before the stop, so the folder is by now the newer one's. oMLX ignores letter case."""
    folder = models / MODEL.repository
    theirs = [{"task_id": "task-2", "repo_id": MODEL.repository.lower(), "status": "downloading"}]
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), cancel_status=404, others=theirs)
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


def test_a_folder_that_became_a_link_during_the_download_is_kept(monkeypatch, models, tmp_path, caplog):
    folder, real = models / MODEL.repository, tmp_path / "elsewhere"

    def move_to_another_disk():
        _write(folder, SHARDS[0])
        folder.rename(real)
        folder.symlink_to(real)

    _stop(monkeypatch, delete_files=True, on_start=move_to_another_disk)
    assert (folder / SHARDS[0]).exists()
    assert "couldn't delete stopped download" in caplog.text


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


def test_a_file_still_being_written_at_the_stop_goes_too(monkeypatch, models):
    """oMLX answers before its writer has stopped. The writer has the file open, and moves it into place by name."""
    folder = models / MODEL.repository
    writer = []

    async def finish():
        writer[0].write(b"the rest")
        writer[0].close()
        with pytest.raises(FileNotFoundError):
            shutil.move(writer[0].name, folder / "tokenizer.json")

    _stop(monkeypatch, delete_files=True, afterwards=finish,
          on_start=lambda: writer.append((_partial(folder) / "part.incomplete").open("ab")))
    assert not folder.parent.exists()


def test_a_partial_file_nobody_is_writing_does_not_hold_the_delete(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=True, on_start=lambda: _partial(folder))
    assert not folder.exists()


@pytest.mark.parametrize("waits", [(0.02, 0.02), (0.02, 0.1), (0.1, 0.02)], ids=["together", "it ends last", "it ends first"])
def test_an_overlapping_stop_that_promised_nothing_does_not_keep_the_files(monkeypatch, models, waits):
    folder = models / MODEL.repository
    published: list[dict] = []
    finish_flight = local_setup.finish_flight
    monkeypatch.setattr(local_setup, "finish_flight", lambda result: published.append(result) or finish_flight(result))
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), overlapping=(False,), waits=waits)
    assert not folder.exists()
    assert published == [{"ok": True, "cancelled": True}]


def test_a_stop_that_failed_says_nothing_for_a_later_one(monkeypatch, models):
    folder = models / MODEL.repository
    _stop(monkeypatch, delete_files=False, on_start=lambda: _write(folder, SHARDS[0]), refused_first=True)
    assert (folder / SHARDS[0]).exists()


def _fill_once_ended(monkeypatch, folder: Path, *, asked_again: bool = False) -> None:
    """Someone puts a whole copy in the folder's place as soon as the download has ended.

    With ``asked_again`` setup has also been asked for once more, and hasn't begun yet.
    """
    finish_flight = local_setup.finish_flight

    def ended(result):
        finish_flight(result)
        shutil.rmtree(folder, ignore_errors=True)
        _write(folder, *SHARDS, "notes.txt")
        monkeypatch.setattr(local_setup, "finish_flight", finish_flight)
        if asked_again:
            local_setup.clear_result()
        return result

    monkeypatch.setattr(local_setup, "finish_flight", ended)


@pytest.mark.parametrize("asked_again", [False, True])
@pytest.mark.parametrize("cancel_status", [200, 404])
def test_a_second_stop_answered_late_takes_nothing(monkeypatch, models, cancel_status, asked_again):
    folder = models / MODEL.repository
    _fill_once_ended(monkeypatch, folder, asked_again=asked_again)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), overlapping=(True,),
          waits=(0.02, 0.2), cancel_status=cancel_status)
    assert {path.name for path in folder.iterdir()} == {*SHARDS, "notes.txt"}


@pytest.mark.parametrize("cancel_status", [200, 404])
def test_a_stop_answered_after_the_download_failed_takes_nothing(monkeypatch, models, cancel_status):
    folder = models / MODEL.repository
    _fill_once_ended(monkeypatch, folder)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), ends_itself=True, ended_as="failed",
          waits=(0.2,), cancel_status=cancel_status)
    assert {path.name for path in folder.iterdir()} == {*SHARDS, "notes.txt"}


@pytest.mark.parametrize("failures", [[], [503] * 3, [ConnectionError("refused")] * 3], ids=["answering", "errors", "silent"])
@pytest.mark.parametrize("names", [(*SHARDS, "notes.txt"), ("assets/voice.bin",), (".cache/huggingface/download/part.incomplete",)],
                         ids=["a whole copy", "in a subfolder", "a download that has just begun"])
def test_what_is_put_there_after_the_stop_is_kept(monkeypatch, models, names, failures):
    """By hand, by another program or by a newer download, and whether or not oMLX can be asked."""
    folder = models / MODEL.repository
    looks = list(failures)

    async def fill():
        await asyncio.sleep(0.05)
        shutil.rmtree(folder, ignore_errors=True)
        for name in names:
            _write((folder / name).parent, Path(name).name)
        await asyncio.sleep(0.3)

    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), afterwards=fill, looks=looks)
    assert all((folder / name).exists() for name in names)
    assert looks == failures  # oMLX isn't asked anything after the stop


def test_the_next_stop_still_deletes_when_the_first_left_marker_files(monkeypatch, models):
    """oMLX's cancel can miss a file whose details were still being asked for; it brings the folder back."""
    folder = models / MODEL.repository

    async def late():
        _markers(folder)

    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]), afterwards=late)
    assert folder.exists()
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[1]))
    assert not folder.parent.exists()


def test_part_of_someone_elses_file_is_kept(monkeypatch, models):
    folder = models / MODEL.repository
    theirs = _partial(folder) / "part.incomplete"
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert theirs.exists() and (folder / SHARDS[0]).exists()


def test_the_folder_is_taken_before_a_new_download_can_begin(monkeypatch, models):
    folder = models / MODEL.repository
    seen: list[bool] = []
    finish_flight = local_setup.finish_flight
    monkeypatch.setattr(local_setup, "finish_flight", lambda result: seen.append(folder.exists()) or finish_flight(result))
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert seen == [False]


def test_a_delete_cut_short_is_finished_at_the_next_download(monkeypatch, models):
    folder = models / MODEL.repository
    delete = local_setup_stop.delete_taken
    monkeypatch.setattr(local_setup_stop, "delete_taken", lambda _taken: None)  # CORSIA was killed here
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    (left,) = folder.parent.iterdir()
    assert left.name.startswith(".")  # oMLX doesn't list it as a model
    monkeypatch.setattr(local_setup_stop, "delete_taken", delete)
    _stop(monkeypatch, delete_files=False, on_start=lambda: _write(folder, SHARDS[1]))
    assert [path.name for path in folder.parent.iterdir()] == [folder.name]


@pytest.mark.parametrize("step", ["rename", "rmtree"])
def test_a_folder_that_cannot_be_removed_is_logged_and_left(monkeypatch, models, caplog, step):
    folder = models / MODEL.repository

    def refused(*_args, ignore_errors=False):
        if not ignore_errors:
            raise PermissionError("not permitted")

    monkeypatch.setattr(*((Path, "rename") if step == "rename" else (local_setup_stop.shutil, "rmtree")), refused)
    _stop(monkeypatch, delete_files=True, on_start=lambda: _write(folder, SHARDS[0]))
    assert [path.name for path in folder.parent.rglob(SHARDS[0])] == [SHARDS[0]]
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
