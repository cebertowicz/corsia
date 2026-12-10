"""browser_upload: only files the caller may read reach the browser, as backend-owned copies, and the reply names
each file, its size and the site.

The path gate is read_file's own (_resolve_path_for_action with the caller's project fence); these tests stand in
the fence and the browser command, and point the staging folder at a temporary one. The upload on real Chrome, and
the refusal of a field inside another site's frame, are in test_browser_upload_e2e.py.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

# The gate binds sandbox_config.is_path_allowed by name on first import; import it here so no test below makes it
# keep a patched copy for later files (as test_file_tools_project_fence).
import tools.host_access_gate  # noqa: F401
from host_access import browser_cli, browser_upload
from tools import browser_upload as upload_tool
from tools.browser_upload import BrowserUploadTool
from tools.project_fence import Fence, FencedRoot

THREAD = "upload-caller"
PAGE = "https://shop.example.com/checkout"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    other = tmp_path / "other-project"
    other.mkdir()
    staging = tmp_path / "sock"
    staging.mkdir(mode=0o700)
    calls: list[list[str]] = []

    async def run(args, **_kwargs):
        calls.append(list(args))
        if args[:2] == ["get", "url"]:
            return f'{{"url": "{PAGE}"}}'
        return "ok"

    monkeypatch.setattr(browser_upload, "SOCKET_ROOT", staging)
    monkeypatch.setattr(upload_tool, "_run", run)
    monkeypatch.setattr("tools.project_fence._event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tools.sandbox_config.is_path_allowed", lambda *args, **kwargs: True)
    monkeypatch.setattr("tools.project_fence.fence_for_thread",
                        lambda thread_id: Fence((FencedRoot(other, "project"),), thread_id))
    return workspace, other, staging, calls


async def _upload(workspace: Path, selector: str, *paths: str) -> str:
    return await BrowserUploadTool(workspace=workspace).execute(selector=selector, paths=list(paths), _thread_id=THREAD)


def _uploads(calls) -> list[list[str]]:
    return [call for call in calls if call and call[0] == "upload"]


@pytest.mark.asyncio
async def test_files_are_copied_out_of_reach_and_the_reply_names_each_file_its_size_and_the_site(setup):
    workspace, _other, staging, calls = setup
    (workspace / "proof.pdf").write_bytes(b"%PDF-1.4 proof")
    (workspace / "docs").mkdir()
    (workspace / "docs" / "proof.pdf").write_bytes(b"x" * 2048)

    reply = await _upload(workspace, "@e12", "proof.pdf", str(workspace / "docs" / "proof.pdf"))

    assert reply == "Attached to example.com: proof.pdf (14 bytes); proof.pdf (2 KB)."
    [command] = _uploads(calls)
    assert command[:2] == ["upload", "@e12"]
    copies = [Path(path) for path in command[2:]]
    # Absolute paths to copies in the backend's own folder, never the agent's files; same names never collide.
    assert all(path.is_absolute() and path.is_relative_to(staging) for path in copies)
    assert len(set(copies)) == 2 and [path.name for path in copies] == ["proof.pdf", "proof.pdf"]
    assert [path.read_bytes() for path in copies] == [b"%PDF-1.4 proof", b"x" * 2048]
    assert str(workspace) not in reply


@pytest.mark.asyncio
async def test_a_plain_text_address_names_its_site_too(setup, monkeypatch):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return PAGE if args[:2] == ["get", "url"] else "ok"

    monkeypatch.setattr(upload_tool, "_run", run)
    assert await _upload(workspace, "#file", "a.txt") == "Attached to example.com: a.txt (1 bytes)."


@pytest.mark.asyncio
async def test_a_file_in_another_project_is_refused(setup):
    workspace, other, _staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    reply = await _upload(workspace, "@e1", str(other / "secret.pdf"))
    assert reply.startswith("Error: nothing was uploaded.") and "outside your scope" in reply
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_link_out_of_scope_is_refused(setup):
    workspace, other, _staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    (workspace / "looks-local.pdf").symlink_to(other / "secret.pdf")
    reply = await _upload(workspace, "@e1", "looks-local.pdf")
    assert reply.startswith("Error: nothing was uploaded.")
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_file_swapped_for_a_link_after_the_check_is_refused(setup, monkeypatch):
    workspace, other, staging, calls = setup
    (other / "secret.pdf").write_bytes(b"secret")
    target = workspace / "proof.pdf"
    target.write_bytes(b"proof")
    real = upload_tool._resolve_path_for_action

    async def check_then_swap(**kwargs):
        authorized = await real(**kwargs)
        target.unlink()
        target.symlink_to(other / "secret.pdf")
        return authorized

    monkeypatch.setattr(upload_tool, "_resolve_path_for_action", check_then_swap)
    reply = await _upload(workspace, "@e1", "proof.pdf")
    assert reply == "Error: nothing was uploaded. Not a regular file you can read: proof.pdf"
    assert not _uploads(calls)
    assert not [path for path in staging.rglob("*") if path.is_file()]


@pytest.mark.asyncio
async def test_a_directory_is_refused(setup):
    workspace, *_rest, calls = setup
    (workspace / "folder").mkdir()
    reply = await _upload(workspace, "@e1", "folder")
    assert reply.startswith("Error: nothing was uploaded.")
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_named_pipe_is_refused_without_waiting_for_a_writer(setup):
    workspace, *_rest, calls = setup
    os.mkfifo(workspace / "pipe")
    reply = await _upload(workspace, "@e1", "pipe")
    assert reply == "Error: nothing was uploaded. Not a regular file you can read: pipe"
    assert not _uploads(calls)


@pytest.mark.asyncio
async def test_a_missing_file_stops_the_whole_upload(setup):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")
    reply = await _upload(workspace, "@e1", "a.txt", "missing.txt")
    assert reply == "Error: nothing was uploaded. File not found: missing.txt"
    assert not _uploads(calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", ["-p", "--headers", "", "  "])
async def test_a_selector_that_could_be_read_as_a_flag_is_refused(setup, selector):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")
    reply = await _upload(workspace, selector, "a.txt")
    assert reply == "Error: browser_upload needs the file field's ref or selector."
    assert not calls


@pytest.mark.asyncio
async def test_a_page_with_no_website_is_refused(setup, monkeypatch):
    workspace, *_rest, calls = setup
    (workspace / "a.txt").write_text("a")

    async def run(args, **_kwargs):
        calls.append(list(args))
        return "about:blank" if args[:2] == ["get", "url"] else "ok"

    monkeypatch.setattr(upload_tool, "_run", run)
    reply = await _upload(workspace, "@e1", "a.txt")
    assert reply.startswith("Error: nothing was uploaded.")
    assert not _uploads(calls)


def test_copies_go_when_the_browser_closes(setup):
    workspace, _other, staging, _calls = setup
    source = workspace / "a.txt"
    source.write_text("a")
    staged = browser_upload.stage(THREAD, os.open(source, os.O_RDONLY), "a.txt")
    kept = browser_upload.stage("another-thread", os.open(source, os.O_RDONLY), "a.txt")
    assert staged.copy.read_text() == "a" and staged.size == 1
    browser_upload.drop_thread(THREAD)
    assert not staged.copy.exists() and kept.copy.exists()


@pytest.mark.parametrize(("stdout", "value"), [
    ('{"success": true, "data": "tok"}', "tok"),
    ('{"success": true, "data": {"value": "tok"}}', "tok"),
    ('{"success": true, "data": {"result": "tok"}}', "tok"),
    ('{"success": true, "data": null}', None),
    ('{"success": false, "data": "tok"}', None),
])
def test_the_mark_is_read_back_only_from_a_successful_read(stdout, value):
    result = browser_cli.CommandResult(returncode=0, stdout=stdout, stderr="")
    assert browser_upload.read_attribute(result) == value


def test_an_agent_that_loads_the_browser_pack_is_pointed_to_browser_upload():
    from tools.browser_actions import BrowserClickTool
    from tools.catalog import pack_members, tool_pack

    pack = tool_pack("browser_upload")
    assert "browser_upload" not in pack_members()["browser"]
    assert "browser_click" in pack_members()["browser"]
    description = BrowserClickTool.description
    assert "browser_upload" in description
    assert f"in the {pack} pack" in description
