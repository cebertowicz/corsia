"""An all-or-nothing guidance save whose write fails leaves every file as it was (issue #5369)."""

from __future__ import annotations

import contextlib
import errno
import os
import resource
import stat
import tempfile
from pathlib import Path

import pytest
from loguru import logger

from infra.guidance_git import digest, save_with_history
from infra.guidance_targets import HistoryTarget
from tests.test_guidance_history import _git, history_scope  # noqa: F401

LIMIT = 256 * 1024
TOO_BIG = b"new line of text\n" * (LIMIT // 8)  # twice the limit, and still history text


@contextlib.contextmanager
def _writes_stop_at(size: int):
    """Let the system refuse any file past ``size`` bytes, as a full disk does: the bytes before it are written."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


def _folder(workspace: Path) -> Path:
    folder = workspace / "context"
    folder.mkdir()
    for name in ("a.md", "b.md", "gone.md"):
        (folder / name).write_bytes(f"old {name}\n".encode())
    return folder


def _held(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _save(workspace: Path, writes: dict[Path, bytes], deletes: dict[Path, str] | None = None, **options):
    return save_with_history(
        writes, workspace=workspace, target=HistoryTarget("context, workspace scope"),
        author="Tester <t@agents.corsia.local>", reason="Update the guidance", deletes=deletes, atomic=True, **options,
    )


@pytest.mark.parametrize("sizes", [
    {"a.md": TOO_BIG},
    {"a.md": TOO_BIG, "b.md": b"new\n"},
    {"a.md": b"new\n", "b.md": TOO_BIG},
    {"a.md": b"new\n", "new.md": TOO_BIG},
    {"new.md": b"new\n", "b.md": TOO_BIG},
], ids=["only file", "first file", "later file", "later file, not there before", "after a file not there before"])
def test_a_write_that_fails_partway_leaves_every_file_as_it_was(history_scope, sizes):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    before, head = _held(folder), _git(["rev-parse", "HEAD"], cwd=workspace)

    with _writes_stop_at(LIMIT), pytest.raises(OSError) as raised:
        _save(workspace, {folder / name: data for name, data in sizes.items()},
              {folder / "gone.md": digest("old gone.md\n")})

    assert raised.value.errno == errno.EFBIG
    assert _held(folder) == before
    assert _git(["rev-parse", "HEAD"], cwd=workspace) == head


@pytest.mark.parametrize("failing", ["b.md", "gone.md"])
def test_a_failure_after_the_first_file_is_in_place_puts_it_back(history_scope, monkeypatch, failing):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    before = _held(folder)
    real_replace, real_unlink, real_write = os.replace, os.unlink, Path.write_bytes

    def refuse(name):
        if Path(name).name == failing:
            raise PermissionError(errno.EPERM, "refused", str(name))

    def replace(source, target, **kwargs):
        refuse(source)
        refuse(target)
        return real_replace(source, target, **kwargs)

    def unlink(name, **kwargs):
        refuse(name)
        return real_unlink(name, **kwargs)

    def write(path, data):
        refuse(path)
        return real_write(path, data)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(Path, "write_bytes", write)
    with pytest.raises(PermissionError):
        _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n"},
              {folder / "gone.md": digest("old gone.md\n")})
    monkeypatch.undo()

    assert _held(folder) == before


def test_a_save_that_works_keeps_the_files_permissions_and_leaves_nothing_beside_them(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "a.md").chmod(0o755)

    result = _save(workspace, {folder / "a.md": b"new a\n", folder / "sub" / "new.md": b"new\n"},
                   {folder / "gone.md": digest("old gone.md\n")})

    assert result.outcome == "written"
    assert stat.S_IMODE((folder / "a.md").stat().st_mode) == 0o755
    assert stat.S_IMODE((folder / "sub" / "new.md").stat().st_mode) == stat.S_IMODE((folder / "b.md").stat().st_mode)
    assert sorted(path.name for path in folder.rglob("*")) == ["a.md", "b.md", "new.md", "sub"]


def test_a_file_with_a_second_name_keeps_it(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    twin = workspace / "twin.md"
    os.link(folder / "a.md", twin)

    assert _save(workspace, {folder / "a.md": b"new a\n"}).outcome == "written"
    assert twin.read_bytes() == b"new a\n"

    with _writes_stop_at(LIMIT), pytest.raises(OSError):
        _save(workspace, {folder / "a.md": TOO_BIG})
    assert (folder / "a.md").read_bytes() == twin.read_bytes() == b"new a\n"


def test_a_file_in_a_folder_that_takes_no_new_file_is_still_saved_or_left(
    history_scope, monkeypatch, tmp_path_factory,  # noqa: F811
):
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    folder.chmod(0o555)
    try:
        assert _save(workspace, {folder / "a.md": b"new a\n"}).outcome == "written"
        with _writes_stop_at(LIMIT), pytest.raises(OSError):
            _save(workspace, {folder / "b.md": b"new b\n", folder / "a.md": TOO_BIG})
        assert _held(folder) == {"a.md": b"new a\n", "b.md": b"old b.md\n", "gone.md": b"old gone.md\n"}
        assert list(elsewhere.iterdir()) == []
    finally:
        folder.chmod(0o755)


def test_an_outside_edit_while_the_old_files_are_copied_is_kept(history_scope, monkeypatch):  # noqa: F811
    from infra import history_record

    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    real_copy = history_record.keep_copy

    def edited_meanwhile(path: Path) -> Path | None:
        copy = real_copy(path)
        path.write_bytes(b"edited outside\n")
        return copy

    monkeypatch.setattr(history_record, "keep_copy", edited_meanwhile)
    result = _save(workspace, {folder / "a.md": b"new a\n"}, expected={folder / "a.md": digest("old a.md\n")})

    assert result.outcome == "stale"
    assert _held(folder) == {"a.md": b"edited outside\n", "b.md": b"old b.md\n", "gone.md": b"old gone.md\n"}


def test_a_stale_save_touches_nothing(history_scope):  # noqa: F811
    """Its folder was removed since the caller read it, and another file can't be written: still only stale."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "b.md").chmod(0o444)
    removed = workspace / "skills" / "one" / "notes.md"

    result = _save(workspace, {removed: b"new\n", folder / "b.md": b"new b\n"}, expected={removed: digest("old\n")})

    assert result.outcome == "stale"
    assert not (workspace / "skills").exists()


def test_a_save_that_works_writes_into_the_same_file(history_scope):  # noqa: F811
    """So what the system keeps with a file (Finder tags, an access list, its group) stays with it."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    before = (folder / "a.md").stat().st_ino

    assert _save(workspace, {folder / "a.md": b"new a\n"}).outcome == "written"
    assert (folder / "a.md").stat().st_ino == before


def test_a_deleted_file_comes_back_as_the_same_file(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "gone.md").chmod(0o755)
    inode = (folder / "gone.md").stat().st_ino
    locked = workspace / "locked"
    locked.mkdir()
    (locked / "z.md").write_bytes(b"old z\n")
    locked.chmod(0o555)
    try:
        with pytest.raises(PermissionError):
            _save(workspace, {}, {folder / "gone.md": digest("old gone.md\n"), locked / "z.md": digest("old z\n")})
    finally:
        locked.chmod(0o755)

    back = (folder / "gone.md").stat()
    assert (stat.S_IMODE(back.st_mode), back.st_ino) == (0o755, inode)
    assert sorted(_held(folder)) == ["a.md", "b.md", "gone.md"]


@pytest.mark.parametrize("copy_works", [True, False], ids=["its copy takes its place", "its copy is left beside it"])
def test_one_file_that_cannot_be_put_back_stops_no_other(history_scope, monkeypatch, copy_works):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "b.md").chmod(0o600)
    before = _held(folder)
    real_replace, real_write = os.replace, Path.write_bytes

    def write(path, data):
        if path.name == "gone.md":
            raise OSError(errno.EIO, "the first failure")
        if path.name == "b.md" and data == before["b.md"]:
            real_write(path, b"")
            raise OSError(errno.ENOSPC, "no room to put it back")
        return real_write(path, data)

    def replace(source, target, **kwargs):
        if not copy_works:
            raise OSError(errno.EIO, "no rename either")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(Path, "write_bytes", write)
    monkeypatch.setattr(os, "replace", replace)
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(message.record["message"]), level="ERROR")
    try:
        with pytest.raises(OSError, match="the first failure"):
            _save(workspace, {folder / name: b"new\n" for name in ("a.md", "b.md", "gone.md")})
    finally:
        logger.remove(sink)
    monkeypatch.undo()

    held = _held(folder)
    assert held["a.md"] == before["a.md"]
    if copy_works:
        assert held == before
        assert stat.S_IMODE((folder / "b.md").stat().st_mode) == 0o600
        assert logged == []
    else:
        [copy] = set(held) - set(before)
        assert held[copy] == before["b.md"]
        [line] = logged
        assert str(folder / "b.md") in line and copy in line


def test_a_read_only_file_is_refused_not_replaced(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    before = _held(folder)
    (folder / "b.md").chmod(0o444)

    with pytest.raises(PermissionError):
        _save(workspace, {folder / "a.md": b"new a\n", folder / "b.md": b"new b\n"})

    assert _held(folder) == before


def test_a_callers_own_write_that_fails_is_left_to_the_caller(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)

    def renamed_then_failed(path: Path, data: bytes) -> None:
        path.write_bytes(data)
        raise OSError(errno.EIO, "the folder could not be flushed")

    with pytest.raises(OSError):
        _save(workspace, {folder / "a.md": b"new a\n"}, write=renamed_then_failed)

    assert (folder / "a.md").read_bytes() == b"new a\n"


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


def test_old_content_is_kept_when_its_folder_takes_no_new_file(history_scope, monkeypatch, tmp_path_factory):  # noqa: F811
    """It can't be written back or replaced there, so the copy elsewhere is the only place it is."""
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    (folder / "a.md").write_bytes(TOO_BIG)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    _commit_fails(monkeypatch, lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, hard)))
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

    [copy] = elsewhere.iterdir()
    assert copy.read_bytes() == TOO_BIG
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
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
    try:
        with pytest.raises(OSError, match="other hard links do not"):
            _save(workspace, {folder / "a.md": b"new a\n"})
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))

    assert (folder / "a.md").read_bytes() == TOO_BIG
