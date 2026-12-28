"""An all-or-nothing guidance save that can't be recorded puts every file back, or says where its old content is."""

from __future__ import annotations

import errno
import os
import resource
import stat
from pathlib import Path

import pytest
from loguru import logger

from infra.guidance_git import digest
from tests.test_guidance_failed_write import LIMIT, TOO_BIG, _folder, _held, _save
from tests.test_guidance_history import _git, history_scope  # noqa: F401
from tools.private_runtime_files import sweep_private_runtime_files


def _commit_fails(monkeypatch, then=lambda: None, *, after: int = 0) -> None:
    """Every commit past the first ``after`` fails, once ``then`` has run."""
    from infra import guidance_git

    real = guidance_git._commit
    made: list = []

    def failing(*args, **kwargs):
        if len(made) < after:
            made.append(real(*args, **kwargs))
            return made[-1]
        then()
        raise guidance_git.GitFault("injected commit fault")

    monkeypatch.setattr(guidance_git, "_commit", failing)


@pytest.mark.parametrize("after", [0, 1], ids=["the outside edits' commit", "the save's own commit"])
def test_a_failed_commit_with_no_room_leaves_every_file_as_it_was(history_scope, monkeypatch, after):  # noqa: F811
    """No old content can be written back into its file once the new content is in place."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "a.md").write_bytes(TOO_BIG)
    (folder / "gone.md").chmod(0o755)
    inode = (folder / "gone.md").stat().st_ino
    before = _held(folder)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    _commit_fails(monkeypatch, lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, hard)), after=after)
    try:
        result = _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n", folder / "new.md": b"new\n"},
                       {folder / "gone.md": digest("old gone.md\n")})
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))

    assert result.outcome == "failed" and "injected commit fault" in result.line
    assert _held(folder) == before
    back = (folder / "gone.md").stat()
    assert (stat.S_IMODE(back.st_mode), back.st_ino) == (0o755, inode)
    recorded = _git(["ls-tree", "-r", "--name-only", "HEAD", "context"], cwd=workspace).splitlines()
    assert recorded == (["context/a.md", "context/b.md", "context/gone.md"] if after else [])


def test_a_file_that_cannot_be_put_back_after_a_failed_commit_is_not_called_undone(history_scope, monkeypatch):  # noqa: F811
    """The reply for a failed commit says the change was not kept, so it is not given while a file still differs."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    before = _held(folder)
    real_write = Path.write_bytes

    def write(path, data):
        if path.name == "a.md" and data == before["a.md"]:
            raise OSError(errno.ENOSPC, "no room to put it back")
        return real_write(path, data)

    def no_rename(*_args, **_kwargs):
        raise OSError(errno.EIO, "no rename either")

    monkeypatch.setattr(Path, "write_bytes", write)
    monkeypatch.setattr(os, "replace", no_rename)
    _commit_fails(monkeypatch)
    with pytest.raises(OSError, match="no rename either"):
        _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n"})
    monkeypatch.undo()

    held = _held(folder)
    [copy] = set(held) - set(before)
    assert held == {**before, "a.md": b"new a\n", copy: before["a.md"]}


def test_a_folder_that_can_no_longer_be_read_stops_no_other_undo(history_scope, monkeypatch):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    shut = folder / "a-shut"
    shut.mkdir()
    (shut / "a.md").write_bytes(b"old\n")
    before = _held_files(folder)
    _commit_fails(monkeypatch, lambda: shut.chmod(0o000))
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(message.record["message"]), level="ERROR")
    try:
        with pytest.raises(PermissionError):
            _save(workspace, {shut / "a.md": b"new\n", folder / "b.md": b"new b\n"},
                  {folder / "gone.md": digest("old gone.md\n")})
    finally:
        logger.remove(sink)
        shut.chmod(0o755)

    assert _held_files(folder) == before
    [copy] = [path for path in shut.iterdir() if path.name != "a.md"]
    assert copy.read_bytes() == b"old\n"
    [line] = logged
    assert str(shut / "a.md") in line and str(copy) in line


@pytest.mark.parametrize("opened_again", [False, True], ids=["folder stays shut", "folder takes files again"])
def test_old_content_is_kept_when_its_folder_takes_no_new_file(
    history_scope, monkeypatch, tmp_path_factory, opened_again,  # noqa: F811
):
    """It can't be written back, and its copy, in the private folder, is never moved into its place."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "a.md").write_bytes(TOO_BIG)
    (folder / "a.md").chmod(0o755)
    state = tmp_path_factory.mktemp("state")
    monkeypatch.setattr("infra.config.STATE_ROOT", state)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)

    def full():
        resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, hard))
        if opened_again:
            folder.chmod(0o755)

    _commit_fails(monkeypatch, full)
    folder.chmod(0o555)
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(message.record["message"]), level="ERROR")
    try:
        with pytest.raises(OSError):
            _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n"})
    finally:
        logger.remove(sink)
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        folder.chmod(0o755)

    sweep_private_runtime_files(state)  # as at the next start
    private = state / "runtime" / "guidance-copies"
    [copy] = private.iterdir()
    assert copy.read_bytes() == TOO_BIG
    assert [stat.S_IMODE(held.stat().st_mode) for held in (private, copy, folder / "a.md")] == [0o700, 0o600, 0o755]
    assert (folder / "b.md").read_bytes() == b"old b.md\n"
    [line] = logged
    assert str(folder / "a.md") in line and str(copy) in line


def _held_files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}


def _removed_meanwhile(monkeypatch, name: str) -> None:
    """Something else removes the file right before the save moves it aside."""
    real_replace = os.replace

    def replace(source, target, **kwargs):
        if Path(source).name == name:
            os.unlink(source)
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(os, "replace", replace)


def test_a_file_already_gone_counts_as_deleted(history_scope, monkeypatch):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    _removed_meanwhile(monkeypatch, "gone.md")

    result = _save(workspace, {folder / "a.md": b"new a\n"}, {folder / "gone.md": digest("old gone.md\n")})

    assert result.outcome == "written"
    assert _held(folder) == {"a.md": b"new a\n", "b.md": b"old b.md\n"}
    assert "gone.md" not in _git(["ls-tree", "-r", "--name-only", "HEAD"], cwd=workspace)


def test_a_failed_save_does_not_bring_back_a_file_something_else_removed(history_scope, monkeypatch):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    _removed_meanwhile(monkeypatch, "gone.md")
    _commit_fails(monkeypatch)

    result = _save(workspace, {folder / "a.md": b"new a\n"}, {folder / "gone.md": digest("old gone.md\n")})

    assert result.outcome == "failed"
    assert _held(folder) == {"a.md": b"old a.md\n", "b.md": b"old b.md\n"}


def _copies(folder: Path) -> list[bytes]:
    return sorted(path.read_bytes() for path in folder.iterdir() if path.name.endswith(".tmp"))


def test_an_interrupted_save_keeps_its_copies(history_scope, monkeypatch):  # noqa: F811
    """History may not have the old content yet, so a copy can be the only place it is."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)

    def interrupted():
        raise KeyboardInterrupt

    _commit_fails(monkeypatch, interrupted)
    with pytest.raises(KeyboardInterrupt):
        _save(workspace, {folder / "a.md": b"new a\n"}, {folder / "gone.md": digest("old gone.md\n")})

    assert _copies(folder) == [b"old a.md\n", b"old gone.md\n"]


def test_a_file_changed_since_keeps_the_change_and_its_old_copy(history_scope, monkeypatch):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    _commit_fails(monkeypatch, lambda: (folder / "a.md").write_bytes(b"edited outside\n"))

    result = _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n"})

    assert result.outcome == "failed"
    assert (folder / "a.md").read_bytes() == b"edited outside\n"
    assert (folder / "b.md").read_bytes() == b"old b.md\n"
    assert _copies(folder) == [b"old a.md\n"]


def test_a_file_made_anew_right_before_the_old_one_returns_is_kept(history_scope, monkeypatch):  # noqa: F811
    from infra import history_record

    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    real_rename = history_record.atomic_rename_noreplace

    def made_first(source, destination):
        destination.write_bytes(b"made outside\n")
        return real_rename(source, destination)

    monkeypatch.setattr(history_record, "atomic_rename_noreplace", made_first)
    _commit_fails(monkeypatch)

    result = _save(workspace, {}, {folder / "gone.md": digest("old gone.md\n")})

    assert result.outcome == "failed"
    assert (folder / "gone.md").read_bytes() == b"made outside\n"
    assert _copies(folder) == [b"old gone.md\n"]


def test_a_second_name_that_stays_cut_short_is_not_called_undone(history_scope, monkeypatch):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "a.md").write_bytes(TOO_BIG)
    os.link(folder / "a.md", workspace / "twin.md")
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    _commit_fails(monkeypatch, lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, hard)))
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(message.record["message"]), level="ERROR")
    try:
        with pytest.raises(OSError, match="other hard links do not"):
            _save(workspace, {folder / "a.md": b"new a\n"})
    finally:
        logger.remove(sink)
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))

    assert (folder / "a.md").read_bytes() == TOO_BIG
    [line] = logged  # and names no copy: it took the file's place
    assert "other hard links do not" in line and ".tmp" not in line
