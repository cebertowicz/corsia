"""The path policy compares files by the name macOS gives them, however the path is written."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.test_browser_profile_sandbox_macos import _run_in, _skip_without_nested_sandbox
from tools import grep as grep_mod
from tools import host_access_gate as gate
from tools.filesystem_edit import EditFileTool, MultiEditTool
from tools.filesystem_rw import ReadFileTool, WriteFileTool
from tools.glob import GlobTool
from tools.grep import GrepTool
from tools.host_path_policy import ProtectedHostPathPolicy
from tools.host_path_resolution import canonical, containment_key, resolution_touches
from tools.macos_path_names import system_name, without_prefix
from tools.private_runtime_files import MCP_ENVELOPE_DIR, SHELL_ENVELOPE_DIR, private_runtime_path
from tools.project_fence import Fence, FencedRoot
from tools.search_fence import NOTICE, SearchFence

FORMS = ("plain", "data volume", "file number", "folder number", "no-follow", "resolve flags", "double slash", "other case")
PLACES = ("keys", "browser-profile", "state", "token", "local only")


def _written(path: Path, form: str) -> Path:
    real = path.resolve()
    if form == "data volume":
        return Path("/System/Volumes/Data" + str(real))
    if form == "file number":
        info = os.stat(real)
        return Path(f"/.vol/{info.st_dev}/{info.st_ino}")
    if form == "folder number":
        info = os.stat(real.parent)
        return Path(f"/.vol/{info.st_dev}/{info.st_ino}/{real.name}")
    if form in ("no-follow", "resolve flags"):
        return Path(("/.nofollow" if form == "no-follow" else "/.resolve/1") + str(real))
    if form == "double slash":
        return Path("/" + str(real))
    return real.parent.with_name(real.parent.name.upper()) / real.name if form == "other case" else real


@pytest.fixture
def places(tmp_path, monkeypatch) -> dict[str, Path]:
    """One file in each place no lease may open, and an ordinary one, for an agent with an active lease."""
    from infra import config

    top = tmp_path / "top"
    home, state, private = top / "home", top / "state", top / "private"
    files = {
        "keys": state / "keys" / "note.txt", "browser-profile": state / "browser-profile" / "note.txt",
        "state": state / "other" / "note.txt", "token": home / ".corsia" / "credentials" / "note.txt",
        "local only": private / "docs" / "note.txt", "open": top / "open" / "note.txt",
    }
    for file in files.values():
        file.parent.mkdir(parents=True)
        file.write_text("fixture words\n")
    fence = Fence((FencedRoot(private, "private", True),), "caller")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "STATE_ROOT", state)
    monkeypatch.setattr("tools.project_fence._event", lambda *args, **kwargs: None)
    monkeypatch.setattr("tools.project_fence.fence_for_thread", lambda thread_id: fence)
    monkeypatch.setattr("tools.host_path_policy.fence_for_thread", lambda thread_id: fence)
    return {**files, "top": top}


@pytest.fixture
def reviews(monkeypatch) -> list[dict]:
    """An active lease whose reviewer allows every request it is shown."""
    lease = {"id": "lease", "revision": 1, "application_hash": "a" * 64, "state": "active"}
    seen: list[dict] = []

    async def review(_lease_id, **kwargs):
        seen.append(kwargs)
        return {"lease": lease, "review": {
            "lease_id": "lease", "lease_revision": 1, "thread_id": "caller", "tool_name": kwargs["tool_name"],
            "action_hash": kwargs["action_hash"], "verdict": "allow", "permit_id": "permit",
            "permit_expires_at": "2030-01-01T00:00:00+00:00"}}

    monkeypatch.setattr(gate, "_resolve_active_lease", AsyncMock(return_value=lease))
    monkeypatch.setattr(gate, "_review_host_action", review)
    monkeypatch.setattr(gate, "_consume_host_action_permit", AsyncMock())
    return seen


async def _leased(tool, params: dict) -> str:
    permit = await gate.authorize_host_action(
        thread_id="caller", project_id=None, tool=tool, tool_name=tool.name, params=params)
    with gate.host_action_permit_scope(permit):
        return await tool.execute(**params, _thread_id="caller")


@pytest.mark.parametrize("form", FORMS)
def test_every_form_has_the_name_the_system_gives_the_file(tmp_path, form):
    folder = tmp_path / "Folder" / "Inner"
    folder.mkdir(parents=True)
    file = folder / "note.txt"
    file.write_text("fixture")
    for written, real in (
        (_written(file, form), file.resolve()), (_written(folder, form), folder.resolve()),
        (_written(folder, form) / "not there" / "yet.txt", folder.resolve() / "not there" / "yet.txt"),
        (_written(folder, form) / ".." / "Inner" / "note.txt", file.resolve()),
    ):
        assert containment_key(canonical(written)) == containment_key(real)


def test_a_path_that_differs_only_by_case_is_returned_as_written(tmp_path):
    """Callers compare the result with a folder's configured spelling, so only another route is renamed."""
    (tmp_path / "Folder").mkdir()
    assert canonical(tmp_path / "FOLDER" / "note.txt") == tmp_path.resolve() / "FOLDER" / "note.txt"


def test_a_link_that_leads_through_another_form_is_named_too(tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    for form in FORMS[:-1]:
        link = tmp_path / form.replace(" ", "-")
        link.symlink_to(_written(folder, form))
        assert canonical(link / "note.txt") == folder.resolve() / "note.txt", form


@pytest.mark.parametrize("length", [1, 2, 5])
def test_links_behind_a_new_name_are_followed_too(tmp_path, length):
    folder, links = (tmp_path / "folder").resolve(), (tmp_path / "links").resolve()
    folder.mkdir()
    links.mkdir()
    (links / "0").symlink_to(folder)
    for number in range(1, length + 1):
        (links / str(number)).symlink_to(f"/x/../.resolve/999{links}/{number - 1}")
    written = links / str(length) / "note.txt"
    assert canonical(written) == folder / "note.txt"
    assert resolution_touches(folder, written)


def test_every_chain_of_links_the_system_opens_is_named(tmp_path):
    """The bound reaches the system's own limit, so it never cuts short a path that opens."""
    links, opened = tmp_path.resolve(), 0
    (links / "0").write_text("fixture")
    for number in range(1, 60):
        link = links / str(number)
        link.symlink_to(f"/System/Volumes/Data{links}/{number - 1}")
        try:
            link.read_text()
        except OSError:
            break
        opened = number
        for written in (link, _written(link.parent, "data volume") / link.name):
            assert canonical(written) == links / "0", number
            assert resolution_touches(links / "0", written, loop_touches=False), number
    assert opened >= 32


def test_a_link_keeps_its_own_name(tmp_path):
    (tmp_path / "folder").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "folder")
    link = tmp_path.resolve() / "link"
    assert system_name(Path(f"/System/Volumes/Data{link}")) == link


def test_only_an_absolute_path_has_a_prefix():
    for written in ("a/.nofollow/b", "a/.resolve/1/b", "a/.vol/1/2"):
        assert without_prefix(Path(written)) == Path(written)


@pytest.mark.parametrize("form", FORMS[:-1])
def test_the_api_check_uses_the_files_own_name(tmp_path, form):
    from tools.conductor_api_paths import forbidden_path

    settings = tmp_path / "folder" / ".env"
    settings.parent.mkdir()
    settings.write_text("fixture")
    assert forbidden_path({"path": str(_written(settings, form))}, for_write=False)


@pytest.mark.parametrize(
    "name", [".ENV", ".Env.local", "cert.PEM", "id.Key", "store.P12", "cert.\u212aey"]
)
def test_the_name_check_ignores_letter_case(tmp_path, name):
    from tools.conductor_api_paths import forbidden_path

    assert forbidden_path({"path": str(tmp_path / name)}, for_write=False)


def test_the_name_check_ignores_letter_case_for_an_existing_file(tmp_path):
    from tools.conductor_api_paths import forbidden_path

    (tmp_path / ".env").write_text("fixture")
    assert forbidden_path({"path": str(tmp_path / ".ENV")}, for_write=False)


@pytest.mark.parametrize("name", [".env", "cert.pem"])
def test_the_name_check_refuses_lower_case_names(tmp_path, name):
    from tools.conductor_api_paths import forbidden_path

    assert forbidden_path({"path": str(tmp_path / name)}, for_write=False)


@pytest.mark.parametrize("name", ["notes.txt", "pem", ".pem", "env.txt", "README.KEYS"])
def test_the_name_check_leaves_ordinary_names_alone(tmp_path, name):
    from tools.conductor_api_paths import forbidden_path

    assert not forbidden_path({"path": str(tmp_path / name)}, for_write=False)


@pytest.mark.parametrize("folder", [".CORSIA/SKILLS", ".Corsia/Context"])
def test_the_api_check_refuses_writes_to_generated_folders_in_any_case(tmp_path, folder):
    from tools.conductor_api_paths import forbidden_path

    assert not forbidden_path({"path": str(tmp_path / "notes" / "file.md")}, for_write=True)
    assert forbidden_path({"path": str(tmp_path / folder / "file.md")}, for_write=True)


@pytest.mark.parametrize("kind", ["control-file", "Safehouse", "launch-agent"])
@pytest.mark.parametrize("form", ["plain", "data volume", "other case"])
def test_a_managed_file_gets_the_same_answer_in_each_form(tmp_path, monkeypatch, kind, form):
    home = (tmp_path / "home").resolve()
    files = {
        "control-file": home / "run" / "restart", "Safehouse": home / "bin" / "safehouse",
        "launch-agent": home / "Library" / "LaunchAgents" / "ai.corsia.service.plist",
    }
    for file in files.values():
        file.parent.mkdir(parents=True)
        file.write_text("fixture")
    monkeypatch.setattr("tools.host_path_policy._CONTROL_FILES", (files["control-file"],))
    policy = ProtectedHostPathPolicy(
        home=home, state_root=tmp_path / "state", safehouse_paths=(files["Safehouse"],))
    assert kind in policy.ordinary_denial(_written(files[kind], form), for_write=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["plain", "link", "data volume", "other case"])
async def test_no_lease_lets_a_file_tool_write_the_safehouse_program(places, reviews, tmp_path, monkeypatch, form):
    program = places["top"] / "bin" / "safehouse"
    program.parent.mkdir()
    program.write_text("fixture words\n")
    monkeypatch.setattr("tools.host_path_policy.shutil.which", lambda name: str(program))
    if form == "link":
        written = places["top"] / "open" / "linked"
        written.symlink_to(program)
    else:
        written = _written(program, form)
    edit = {"old_string": "fixture", "new_string": "changed"}
    for tool, params in (
        (WriteFileTool(workspace=tmp_path), {"content": "changed"}), (EditFileTool(workspace=tmp_path), edit),
        (MultiEditTool(workspace=tmp_path), {"edits": [edit]}),
    ):
        with pytest.raises(gate.HostAccessBlocked, match="Safehouse executable.*No host-access lease can open it"):
            await _leased(tool, {"path": str(written), **params})
    assert reviews == [] and program.read_text() == "fixture words\n"

    assert "fixture words" in await _leased(ReadFileTool(workspace=tmp_path), {"path": str(program)})
    neighbor = program.with_name("safehouse-notes.txt")
    await _leased(WriteFileTool(workspace=tmp_path), {"path": str(neighbor), "content": "changed"})
    assert neighbor.read_text() == "changed"


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", [SHELL_ENVELOPE_DIR, MCP_ENVELOPE_DIR])
async def test_no_lease_opens_a_sandbox_profile_in_use(places, reviews, tmp_path, folder):
    profile = private_runtime_path(folder) / "corsia-fixture.sb"
    profile.parent.mkdir(parents=True)
    profile.write_text("fixture words\n")
    for tool, params in (
        (ReadFileTool(workspace=tmp_path), {}), (WriteFileTool(workspace=tmp_path), {"content": "changed"}),
    ):
        with pytest.raises(gate.HostAccessBlocked, match="No host-access lease can open it"):
            await _leased(tool, {"path": str(profile), **params})
    assert reviews == [] and profile.read_text() == "fixture words\n"


@pytest.fixture
def browser_folder(places, monkeypatch) -> Path:
    """A made-up copy of the folder the shared browser keeps its files in, with one file."""
    from host_access import browser_ports

    folder = places["top"] / "browser-sockets"
    file = folder / "owner" / "uploads" / "note.txt"
    file.parent.mkdir(parents=True)
    file.write_text("fixture words\n")
    monkeypatch.setattr(browser_ports, "SOCKET_ROOT", folder)
    return file


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["plain", "link", "data volume", "file number", "other case"])
async def test_no_lease_opens_the_shared_browsers_folder(places, reviews, browser_folder, tmp_path, form):
    if form == "link":
        written = places["top"] / "open" / "linked"
        written.symlink_to(browser_folder)
    else:
        written = _written(browser_folder, form)
    edit = {"old_string": "fixture", "new_string": "changed"}
    for tool, params in (
        (ReadFileTool(workspace=tmp_path), {}), (WriteFileTool(workspace=tmp_path), {"content": "changed"}),
        (EditFileTool(workspace=tmp_path), edit), (MultiEditTool(workspace=tmp_path), {"edits": [edit]}),
    ):
        with pytest.raises(gate.HostAccessBlocked, match="Use the browser tools.*No host-access lease can open it"):
            await _leased(tool, {"path": str(written), **params})
    for tool, pattern in ((GrepTool, "fixture"), (GlobTool, "*")):
        with pytest.raises(gate.HostAccessBlocked, match="No host-access lease can open it"):
            await _leased(tool(workspace=tmp_path), {"path": str(browser_folder.parent), "pattern": pattern})
    assert reviews == [] and browser_folder.read_text() == "fixture words\n"


@pytest.mark.asyncio
async def test_a_leased_search_above_the_browsers_folder_leaves_it_out(places, reviews, browser_folder, tmp_path):
    top = str(places["top"])
    for tool, pattern in ((GrepTool, "fixture words"), (GlobTool, "**/note.txt")):
        found = await _leased(tool(workspace=tmp_path), {"path": top, "pattern": pattern})
        assert "open/note.txt" in found and "browser-sockets" not in found and NOTICE in found


def test_the_browsers_folder_is_closed_under_both_of_its_names(tmp_path):
    """On a Mac /tmp is a link, so the folder has two names; nothing in it is opened here."""
    from host_access.browser_ports import SOCKET_ROOT

    policy = ProtectedHostPathPolicy(home=tmp_path / "home", state_root=tmp_path / "state")
    for root in (SOCKET_ROOT, SOCKET_ROOT.resolve()):
        for path in (root, root / "made-up-owner" / "config.json"):
            for write in (False, True):
                assert "No host-access lease can open it." in (policy.hard_floor_denial(path, for_write=write) or "")
    assert policy.hard_floor_denial(SOCKET_ROOT.with_name(SOCKET_ROOT.name + "-notes") / "note.txt") is None


def test_a_second_link_to_a_file_keeps_its_own_name(tmp_path):
    first, second = tmp_path / "first" / "note.txt", tmp_path / "second" / "note.txt"
    for file in (first, second):
        file.parent.mkdir()
    first.write_text("fixture")
    os.link(first, second)
    for _ in range(3):
        for file in (first, second):
            assert canonical(file) == canonical(_written(file, "data volume")) == file.resolve()


def test_a_files_name_comes_from_its_folder(tmp_path, monkeypatch):
    """The system may answer with either name of a file that has two, so only a folder is asked."""
    from tools import macos_path_names

    file, ask = tmp_path.resolve() / "note.txt", macos_path_names._ask
    file.write_text("fixture")
    monkeypatch.setattr(macos_path_names, "_ask", lambda path: (1, Path("/other")) if path.is_file() else ask(path))
    assert system_name(_written(file, "data volume")) == file


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [ReadFileTool, WriteFileTool])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form", FORMS)
async def test_each_form_gets_the_same_answer(places, reviews, tmp_path, tool_type, place, form):
    params = {"path": str(_written(places[place], form))}
    if tool_type is WriteFileTool:
        params["content"] = "changed"
    with pytest.raises(gate.HostAccessBlocked):
        await _leased(tool_type(workspace=tmp_path), params)
    assert not reviews
    assert places[place].read_text() == "fixture words\n"


@pytest.mark.parametrize("form", FORMS)
def test_a_route_through_a_closed_folder_is_seen_in_every_form(tmp_path, form):
    closed, outside = tmp_path / "Closed" / "inner", tmp_path / "outside"
    closed.mkdir(parents=True)
    outside.mkdir()
    (closed / "way-out").symlink_to(outside)
    assert resolution_touches(closed.resolve(), _written(closed, form) / "way-out" / "note.txt")
    assert not resolution_touches(closed.resolve(), _written(outside, form) / "note.txt")


@pytest.mark.asyncio
async def test_file_tools_take_names_not_numbers(places, reviews, tmp_path):
    with places["open"].open() as held:
        with pytest.raises(gate.HostAccessBlocked, match="Give the file's own path"):
            await _leased(ReadFileTool(workspace=tmp_path), {"path": f"/dev/fd/{held.fileno()}"})
        for tool in (GrepTool, GlobTool):
            with pytest.raises(gate.HostAccessBlocked):
                await _leased(tool(workspace=tmp_path), {"path": "/dev/fd", "pattern": "fixture"})
        assert not reviews
        assert SearchFence(Path("/dev"), "caller", Fence()).excludes(Path("/dev/fd"))


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [ReadFileTool, WriteFileTool, EditFileTool, GrepTool, GlobTool])
async def test_an_unknown_number_and_a_chain_of_links_are_answered_before_review(places, reviews, tmp_path, tool_type):
    links = places["open"].parent.resolve()
    (links / "0").symlink_to(places["state"].resolve().parent)
    for number in (1, 2):
        (links / str(number)).symlink_to(f"/x/../.resolve/999{links}/{number - 1}")
    device = os.stat(links).st_dev
    more = {WriteFileTool: {"content": "changed"}, EditFileTool: {"old_string": "fixture", "new_string": "new"},
            GrepTool: {"pattern": "fixture"}, GlobTool: {"pattern": "*"}}.get(tool_type, {})
    for folder in (links / "2", Path(f"/.vol/{device}/18446744073709551615")):
        path = folder if tool_type in (GrepTool, GlobTool) else folder / "note.txt"
        with pytest.raises(gate.HostAccessBlocked):
            await _leased(tool_type(workspace=tmp_path), {"path": str(path), **more})
    assert not reviews
    assert places["state"].read_text() == "fixture words\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("form", FORMS[:-1])
async def test_the_reviewer_is_shown_the_files_own_name(places, reviews, tmp_path, form):
    said = await _leased(ReadFileTool(workspace=tmp_path), {"path": str(_written(places["open"], form))})
    assert "fixture words" in said
    assert str(places["open"].resolve()) in str(reviews[0])


@pytest.mark.parametrize("form", ["plain", "data volume"])
def test_a_home_folder_is_known_in_every_form(places, form):
    home = places["top"] / "home"
    policy = ProtectedHostPathPolicy(home=home, state_root=places["top"] / "state")
    for written in (_written(home, form), home.with_name("HOME")):
        assert "home-directory" in policy.ordinary_denial(written, for_write=True)


@pytest.mark.parametrize("floor", [True, False], ids=["with the walk's own floor", "by the fence alone"])
@pytest.mark.parametrize("form", ["plain", "data volume"])
def test_a_leased_search_from_above_leaves_the_closed_places_out(places, monkeypatch, form, floor):
    """A reviewed search leaves the closed places out, with or without the walk's own floor."""
    if not floor:
        monkeypatch.setattr("tools.filesystem_effects.skip_credential_roots", lambda _root, skip: skip)
    root = _written(places["top"], form)
    fence = Fence((FencedRoot(places["top"] / "private", "private", True),), "caller")
    grep = SearchFence(root, "caller", fence)
    found = str(GrepTool()._search_reviewed("fixture", root, None, "files", False, 0, 50, "caller", True, grep))
    listed = str(GlobTool._glob_reviewed("**/*.txt", root, "caller", True, SearchFence(root, "caller", fence)))
    for text in (found, listed):
        assert "open/note.txt" in text
        assert not [word for word in ("keys", "browser-profile", "other", "credentials", "private/docs") if f"{word}/note.txt" in text]
    assert grep.pruned


def _endless_link(folder: Path, kind: str = "renamed") -> Path:
    """A link that names itself, or the first of more links than are followed, each naming the next in another form."""
    links = folder.resolve()
    if kind == "loop":
        (links / "link-0").symlink_to("link-0")
        return links / "link-0"
    for number in range(45):
        (links / f"link-{number}").symlink_to(f"/x/../.resolve/999{links}/link-{number + 1}")
    return links / "link-0"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [GrepTool, GlobTool])
@pytest.mark.parametrize("ripgrep", [True, False], ids=["ripgrep", "no ripgrep"])
@pytest.mark.parametrize("kind", ["renamed", "loop"])
async def test_a_link_with_no_end_costs_a_search_only_that_link(places, tmp_path, monkeypatch, tool_type, ripgrep, kind):
    if ripgrep and not grep_mod._RG_AVAILABLE:
        pytest.skip("ripgrep not available")
    folder = tmp_path / "work"
    (folder / "sub").mkdir(parents=True)
    for file in (folder / "a.txt", folder / "sub" / "b.txt"):
        file.write_text("fixture words")
    _endless_link(folder, kind)
    monkeypatch.setattr("tools.grep._RG_AVAILABLE", ripgrep)
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [tmp_path])
    monkeypatch.setattr("tools.sandbox_config._list_authoritative_repo_policies", lambda: [])
    pattern = "fixture" if tool_type is GrepTool else "**/*"
    said = str(await tool_type(workspace=tmp_path).execute(pattern=pattern, path=str(folder), _thread_id="caller"))
    assert "a.txt" in said and "sub/b.txt" in said, said


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [GrepTool, GlobTool])
async def test_a_search_through_a_link_leaves_the_closed_places_out(places, tmp_path, monkeypatch, tool_type):
    """A link to a folder above the closed places leaves them out and says so, however it is written."""
    monkeypatch.setattr("tools.grep._RG_AVAILABLE", False)
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [tmp_path])
    monkeypatch.setattr("tools.sandbox_config._list_authoritative_repo_policies", lambda: [])
    folder = tmp_path / "work"
    folder.mkdir()
    entered: list[os.stat_result] = []
    scandir = os.scandir
    monkeypatch.setattr("tools.glob_walk.os.scandir", lambda path: (entered.append(os.stat(path)), scandir(path))[1])
    said = {}
    for form in ("plain", "data volume"):
        (folder / "way").symlink_to(_written(places["top"], form))
        params = {"pattern": "way/**/*.txt"} if tool_type is GlobTool else {"pattern": "fixture", "glob": "way/**/*.txt"}
        said[form] = str(await tool_type(workspace=tmp_path).execute(path=str(folder), _thread_id="caller", **params))
        (folder / "way").unlink()
    assert "way/open/note.txt" in said["plain"]
    assert all(NOTICE in text for text in said.values()), said
    # Compared as files: a folder's path differs with the form it was entered by.
    closed = {place: os.stat(places[place].parent) for place in PLACES}
    assert entered and not [place for place, folder in closed.items() if any(os.path.samestat(folder, one) for one in entered)]


def test_a_link_with_no_end_is_reported_as_left_out(places, tmp_path):
    fence = SearchFence(tmp_path, "caller", Fence())
    assert fence.follow_symlink(_endless_link(tmp_path)) is None
    assert fence.pruned


def test_a_link_with_no_end_beside_the_projects_leaves_their_fence_standing(tmp_path):
    from tools.project_fence import _folder_roots

    project = tmp_path / "projects" / "one"
    project.mkdir(parents=True)
    _endless_link(project.parent)
    assert [root.path for root in _folder_roots(tmp_path, None, lambda *_: True, [], set())] == [project]


def test_the_leased_shell_gives_each_form_the_same_answer(places):
    top = places["top"]
    fence = Fence((FencedRoot(top / "private", "private", True),), "caller")
    policy = ProtectedHostPathPolicy(home=top / "home", state_root=top / "state", fence=fence)
    sandbox = "(version 1)(allow default)" + policy.hard_floor_sandbox_rules(include_state=True)
    for form in FORMS:
        allowed = _run_in(sandbox, 'cat "$1"', _written(places["open"], form))
        _skip_without_nested_sandbox(allowed)
        assert allowed.stdout == "fixture words\n", form
        for place in PLACES:
            written = _written(places[place], form)
            for command in ('cat "$1"', 'printf changed > "$1"'):
                refused: subprocess.CompletedProcess = _run_in(sandbox, command, written)
                assert refused.returncode != 0 and "fixture" not in refused.stdout, (place, form, command)
            assert places[place].read_text() == "fixture words\n"


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("place", PLACES[:4])
def test_corsia_api_refuses_a_closed_place_in_any_form(places, place, form):
    from tools.conductor_api_paths import forbidden_path

    assert forbidden_path({"path": str(_written(places[place], form))}, for_write=False)


@pytest.fixture(params=["link", "gitdir", "commondir", "both"])
def workspace_git(request, tmp_path, monkeypatch) -> tuple[Path, Path]:
    """A workspace whose Git folder is named through the data volume, and that folder."""
    from infra import config

    workspace, target = tmp_path / "workspace", tmp_path / "Actual" / "git"
    workspace.mkdir()
    target.mkdir(parents=True)
    (target / "config").write_text("fixture words\n")
    written = _written(target, "data volume")
    if request.param == "link":
        (workspace / ".git").symlink_to(written)
    elif request.param in ("gitdir", "both"):
        (workspace / ".git").write_text(f"gitdir: {written}\n")
        if request.param == "both":
            (tmp_path / "common").mkdir()
            (target / "commondir").write_text(f"{_written(tmp_path / 'common', 'data volume')}\n")
    else:
        admin = tmp_path / "admin"
        admin.mkdir()
        (workspace / ".git").write_text(f"gitdir: {admin}\n")
        (admin / "commondir").write_text(f"{written}\n")
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    return workspace, target


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_type", [ReadFileTool, WriteFileTool])
async def test_workspace_git_is_closed_in_every_form(places, reviews, workspace_git, tool_type):
    workspace, target = workspace_git
    paths = [_written(target / "config", form) for form in FORMS]
    if (workspace / ".git").is_symlink():
        paths.append(workspace / ".git" / "config")
    for path in paths:
        params = {"path": str(path), **({"content": "changed"} if tool_type is WriteFileTool else {})}
        with pytest.raises(gate.HostAccessBlocked):
            await _leased(tool_type(workspace=workspace), params)
        assert SearchFence(target.parent.parent, "caller", Fence()).excludes(path), path
    assert not reviews
    assert (target / "config").read_text() == "fixture words\n"


def test_workspace_git_rules_name_the_folder_as_the_system_does(workspace_git):
    from tools.workspace_git_paths import workspace_git_history_rules

    workspace, target = workspace_git
    for form in ("plain", "data volume"):
        rules = workspace_git_history_rules(_written(workspace, form))
        for folder in (target.resolve(), workspace.resolve() / ".git"):
            assert f'(deny file-read* file-write* (subpath "{folder}"))' in rules, (form, folder)


def test_a_stored_credential_folder_is_closed_to_searches_too(tmp_path, monkeypatch):
    """Both search checks read the one list of credential folders."""
    from tools import host_sandbox_floor as floor

    added = tmp_path / "top" / "added"
    added.mkdir(parents=True)
    listed = floor.stored_credential_roots
    monkeypatch.setattr(floor, "stored_credential_roots", lambda state, home: (*listed(state, home), added))
    assert SearchFence(tmp_path / "top", "caller", Fence()).excludes(added / "note.txt")
    assert floor.skip_credential_roots(tmp_path / "top", lambda _relative: False)(Path("added"))
