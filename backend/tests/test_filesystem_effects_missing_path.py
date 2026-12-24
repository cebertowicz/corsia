"""A missing folder in an authorized path reports not found, not a changed path (#1921).

Unit level: ``_open_directory`` lets a missing component (create=False) surface as
``FileNotFoundError`` naming the full path; symlinked, file-as-directory and
permission components keep raising ``FilesystemBindingError``; ``bound_path_kind``
does the same for a missing final segment. Tool level: read_file, list_dir and the
reviewed grep search answer with their not-found messages.
"""

from __future__ import annotations

import errno
import os

import pytest


def test_open_directory_missing_component_raises_file_not_found(tmp_path):
    from tools.filesystem_effects import _open_directory

    missing = tmp_path / "no-such-folder"
    with pytest.raises(FileNotFoundError) as excinfo:
        _open_directory(missing)
    assert excinfo.value.errno == errno.ENOENT
    assert str(missing) in str(excinfo.value)


def test_open_bound_directory_missing_parent_names_full_path(tmp_path):
    from tools.filesystem_effects import open_bound_directory

    target = tmp_path / "missing" / "child"
    with pytest.raises(FileNotFoundError) as excinfo:
        with open_bound_directory(target):
            pytest.fail("a missing parent must not open")
    assert str(target) in str(excinfo.value)


def test_bound_parent_missing_parent_raises_file_not_found(tmp_path):
    from tools.filesystem_effects import bound_parent

    with pytest.raises(FileNotFoundError):
        with bound_parent(tmp_path / "missing" / "file.txt"):
            pytest.fail("a missing parent must not bind")


def test_symlink_component_still_reports_changed_path(tmp_path):
    from tools.filesystem_effects import FilesystemBindingError, open_bound_directory

    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(FilesystemBindingError) as excinfo:
        with open_bound_directory(link / "child"):
            pytest.fail("a symlinked component must not open")
    assert "Authorized path changed" in str(excinfo.value)


def test_file_component_still_reports_changed_path(tmp_path):
    from tools.filesystem_effects import FilesystemBindingError, open_bound_directory

    a_file = tmp_path / "a-file"
    a_file.write_text("not a directory")
    with pytest.raises(FilesystemBindingError) as excinfo:
        with open_bound_directory(a_file / "child"):
            pytest.fail("a file component must not open")
    assert "Authorized path changed" in str(excinfo.value)


def test_create_true_still_creates_missing_parents(tmp_path):
    from tools.filesystem_effects import _open_directory

    target = tmp_path / "new" / "nested"
    fd = _open_directory(target, create=True)
    os.close(fd)
    assert target.is_dir()


def test_write_bound_bytes_creates_missing_parents(tmp_path):
    from tools.filesystem_effects import write_bound_bytes

    target = tmp_path / "fresh" / "folder" / "out.txt"
    write_bound_bytes(target, b"data")
    assert target.read_bytes() == b"data"


@pytest.fixture
def allowed_workspace(tmp_path, monkeypatch):
    """An isolated workspace whose paths pass the ordinary boundary, as the other tool tests use."""
    from tools.project_fence import Fence

    monkeypatch.setattr("tools.project_fence._event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        "tools.project_fence.fence_for_thread", lambda thread_id: Fence((), thread_id)
    )
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.mark.asyncio
async def test_read_file_under_missing_directory_reports_not_found(allowed_workspace, monkeypatch):
    from tools.filesystem_rw import ReadFileTool

    missing = allowed_workspace / "missing-folder" / "file.txt"
    tool = ReadFileTool(workspace=allowed_workspace)
    result = await tool.execute(str(missing), _thread_id="caller")
    assert result == f"Error: File not found: {missing}"


def test_read_tree_keeps_its_value_error_contract_for_a_missing_folder(tmp_path, monkeypatch):
    from automation import script_tree

    def raise_file_not_found(path):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))

    monkeypatch.setattr(script_tree, "open_bound_directory", raise_file_not_found)
    with pytest.raises(ValueError) as excinfo:
        script_tree.read_tree(tmp_path / "scripts" / "run.py")
    assert "doesn't exist" in str(excinfo.value)
    assert "link" not in str(excinfo.value)


@pytest.mark.parametrize("relative", ["missing", "missing/sub"])
def test_bound_path_kind_reports_a_missing_leaf_or_parent_as_not_found(tmp_path, relative):
    from tools.filesystem_effects import bound_path_kind

    with pytest.raises(FileNotFoundError) as excinfo:
        bound_path_kind(tmp_path / relative)
    assert str(tmp_path / "missing") in str(excinfo.value)


def test_bound_path_kind_still_refuses_a_symlink_leaf(tmp_path):
    from tools.filesystem_effects import FilesystemBindingError, bound_path_kind

    (tmp_path / "link").symlink_to(tmp_path / "nowhere")
    with pytest.raises(FilesystemBindingError):
        bound_path_kind(tmp_path / "link")


@pytest.mark.asyncio
@pytest.mark.parametrize("relative", ["missing", "missing/sub"])
async def test_reviewed_grep_on_a_missing_path_reports_not_found(tmp_path, monkeypatch, relative):
    from types import SimpleNamespace

    from tools.grep import GrepTool

    missing = tmp_path / relative
    tool = GrepTool(workspace=tmp_path)

    async def authorize(*args):
        return SimpleNamespace(reviewed=True)

    async def setup(authorized, kwargs, all_threads):
        return missing, SimpleNamespace(notice=lambda text: text), "caller", False

    monkeypatch.setattr(tool, "_authorize", authorize)
    monkeypatch.setattr(tool, "_search_setup", setup)
    monkeypatch.setattr("tools.grep.keep_path", lambda *args: True)
    result = await tool.execute("x", path=str(missing), _thread_id="caller")
    assert result.startswith("Error: [Errno 2] No such file or directory")
    assert str(tmp_path / "missing") in result
    assert "Authorized path changed" not in result


@pytest.mark.asyncio
async def test_list_dir_missing_directory_reports_not_found(allowed_workspace, monkeypatch):
    from tools.filesystem_edit import ListDirTool

    missing = allowed_workspace / "missing-folder"
    tool = ListDirTool(workspace=allowed_workspace)
    result = await tool.execute(str(missing), _thread_id="caller")
    assert result == f"Error: Directory not found: {missing}"