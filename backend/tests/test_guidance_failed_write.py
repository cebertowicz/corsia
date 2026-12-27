"""An all-or-nothing guidance save whose write fails leaves every file as it was (issue #5369)."""

from __future__ import annotations

import contextlib
import errno
import os
import resource
import stat
from pathlib import Path

import pytest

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


def test_a_file_in_a_folder_that_takes_no_new_file_is_still_saved_or_left(history_scope):  # noqa: F811
    workspace, _thread_id = history_scope
    folder = _folder(workspace)
    folder.chmod(0o555)
    try:
        assert _save(workspace, {folder / "a.md": b"new a\n"}).outcome == "written"
        with _writes_stop_at(LIMIT), pytest.raises(OSError):
            _save(workspace, {folder / "b.md": b"new b\n", folder / "a.md": TOO_BIG})
        assert _held(folder) == {"a.md": b"new a\n", "b.md": b"old b.md\n", "gone.md": b"old gone.md\n"}
    finally:
        folder.chmod(0o755)


def test_an_outside_edit_while_the_new_bytes_are_written_is_kept(history_scope, monkeypatch):  # noqa: F811
    from infra import fs_durability, guidance_history_paths

    workspace, _thread_id = history_scope
    folder = _folder(workspace)

    def edited_meanwhile(path: Path, data: bytes, **kwargs) -> Path:
        (folder / "a.md").write_bytes(b"edited outside\n")
        return fs_durability.stage_beside(path, data, **kwargs)

    monkeypatch.setattr(guidance_history_paths, "stage_beside", edited_meanwhile)
    result = _save(workspace, {folder / "a.md": b"new a\n"}, expected={folder / "a.md": digest("old a.md\n")})

    assert result.outcome == "stale"
    assert _held(folder) == {"a.md": b"edited outside\n", "b.md": b"old b.md\n", "gone.md": b"old gone.md\n"}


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
