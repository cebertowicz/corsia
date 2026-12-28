"""An instruction file or skill an agent names through ``corsia_api`` is held to its project.

The same real tool, routes and two-project workspace as ``test_document_calls_project_fence`` and
``test_file_calls_project_fence``, which cover the routes that take a document or open a file.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from infra.database import get_db
from tests.event_routing_helpers import mk_thread
from tests.test_artifact_tools_project_fence import (  # noqa: F401 - setup helpers and fixtures
    REFUSED,
    _file,
    _write,
    two_projects,
    workspace,
)
from tests.test_document_calls_project_fence import _call, _corsia_agent, _rows

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


def _listed(thread_id):
    return _rows("SELECT bootloader_files FROM threads WHERE id=?", thread_id)


def _workspace_list():
    return _rows("SELECT value FROM settings WHERE key='workspace_context'")


@pytest.mark.asyncio
async def test_a_lead_is_refused_another_projects_instructions(two_projects):  # noqa: F811
    beta = two_projects / "projects" / "beta"
    before = _listed("beta-agent"), sorted(beta.rglob("*"))
    for method, route, body, named in (
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "thread_id": "beta-agent", "files": []}, "beta-agent"),
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "target_id": "beta-agent", "files": []}, "beta-agent"),
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "thread_id": "beta-agent", "remove": "a.md"}, "beta-agent"),
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "target_id": "beta-agent", "remove": "a.md"}, "beta-agent"),
        ("POST", "/api/context/bootloader/attach",
         {"scope": "thread", "thread_id": "beta-agent", "path": "a.md"}, "beta-agent"),
        ("POST", "/api/context/bootloader/file", {"scope": "project", "project_id": "beta", "path": "a.md"}, "beta"),
        ("POST", "/api/context/bootloader/file", {"scope": "project", "target_id": "beta", "path": "a.md"}, "beta"),
        ("POST", "/api/skills", {"scope": "project", "project_id": "beta", "name": "a", "description": "A."}, "beta"),
        ("POST", "/api/skills", {"scope": "thread", "thread_id": "beta-agent", "name": "a", "description": "A."},
         "beta-agent"),
    ):
        result = await _call("alpha-lead", method, route, body=body)
        assert result == f"Error: `{named}` {REFUSED}", (route, body, result[:300])
    for query, named in (({"scope": "project", "project_id": "beta"}, "beta"),
                         ({"scope": "thread", "thread_id": "beta-agent"}, "beta-agent")):
        assert await _call("alpha-lead", "GET", "/api/skills", query=query) == f"Error: `{named}` {REFUSED}"

    assert (_listed("beta-agent"), sorted(beta.rglob("*"))) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["thread_id", "target_id", "project_id"])
@pytest.mark.parametrize("value", [23456789, True, ["23456789"]], ids=str)
async def test_an_id_that_is_not_text_is_refused_before_the_route_reads_it(two_projects, key, value):  # noqa: F811
    """A route may turn a number into the id it looks like, so the check can't pass over one as if no id was sent."""
    mk_thread("23456789", project_id="beta")
    doc = str(_file(two_projects, "alpha", "shared/doc.md"))
    _write("UPDATE threads SET bootloader_files=? WHERE id='23456789'", json.dumps([doc]))
    before = _listed("23456789")
    scope = "project" if key == "project_id" else "thread"

    for method, route, fields in (
        ("PATCH", "/api/context/bootloader", {"files": []}),
        ("PATCH", "/api/context/bootloader", {"remove": doc}),
        ("POST", "/api/context/bootloader/attach", {"path": doc}),
        ("POST", "/api/context/bootloader/file", {"path": "a.md", "content": "A."}),
        ("POST", "/api/skills", {"name": "a", "description": "A."}),
    ):
        result = await _call("alpha-lead", method, route, body={"scope": scope, key: value, **fields})
        assert result == f"Error: `{key}` must be text.", (route, result[:300])

    assert _listed("23456789") == before
    assert not list((two_projects / "projects" / "beta").rglob("a.md"))


@pytest.mark.asyncio
async def test_a_lead_is_refused_the_instructions_another_projects_chat_would_start_with(two_projects):  # noqa: F811
    route = "/api/threads/{}/context-snapshot/next-turn"

    assert await _call("alpha-lead", "GET", route.format("beta-agent")) == f"Error: `beta-agent` {REFUSED}"
    assert REFUSED not in await _call("alpha-lead", "GET", route.format("alpha-agent"))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["shared/doc.md", "working/notes.md"])
@pytest.mark.parametrize("target", [
    {"scope": "thread", "thread_id": "alpha-lead"}, {"scope": "thread", "thread_id": "alpha-agent"}, {"scope": "workspace"},
], ids=["its own chat", "its project's agent", "the workspace"])
async def test_another_projects_file_cannot_join_an_instruction_list(two_projects, target, name):  # noqa: F811
    path = _file(two_projects, "beta", name)
    chat = target.get("thread_id")
    spelled = [str(path), f" {path} "]
    if chat:
        own = two_projects / "projects" / "alpha" / ".threads" / chat / "context"
        own.mkdir(parents=True)
        (own / "link.md").symlink_to(path)
        spelled.append("link.md")
    before = _listed(chat), _workspace_list()

    for spelling in spelled:
        for method, route, files in (
            ("PATCH", "/api/context/bootloader", {"files": [spelling]}),
            ("POST", "/api/context/bootloader/attach", {"path": spelling}),
        ):
            result = await _call("alpha-lead", method, route, body={**target, **files})
            assert result == f"Error: `{path}` {REFUSED}", (route, spelling, result[:300])

    assert (_listed(chat), _workspace_list()) == before


@pytest.mark.asyncio
async def test_a_long_list_is_one_question(two_projects, monkeypatch):  # noqa: F811
    """Another project's file is found wherever it sits in the list, and the fence isn't built again for each name."""
    from tools import project_fence

    theirs = str(_file(two_projects, "beta", "shared/doc.md"))
    mine = [str(_file(two_projects, "alpha", f"shared/{number}.md")) for number in range(10)]
    built, build = [], project_fence.fence_for_thread
    monkeypatch.setattr(project_fence, "fence_for_thread", lambda *args, **kwargs: built.append(1) or build(*args, **kwargs))

    result = await _call("alpha-lead", "PATCH", "/api/context/bootloader",
                         body={"scope": "thread", "thread_id": "alpha-agent", "files": [*mine, theirs]})

    assert result == f"Error: `{theirs}` {REFUSED}"
    assert len(built) == 1


@pytest.mark.asyncio
async def test_a_lead_keeps_its_own_instructions_and_a_file_already_on_the_list(two_projects):  # noqa: F811
    """The person may have put another project's file there; saving the list again opens nothing new."""
    theirs = str(_file(two_projects, "beta", "shared/doc.md"))
    mine = str(_file(two_projects, "alpha", "shared/doc.md"))
    _write("UPDATE threads SET bootloader_files=? WHERE id='alpha-agent'", json.dumps([theirs]))

    result = json.loads(await _call("alpha-lead", "PATCH", "/api/context/bootloader",
                                    body={"scope": "thread", "thread_id": "alpha-agent", "files": [theirs, mine]}))
    assert result["status"] == 200, result
    assert json.loads(_listed("alpha-agent")[0]["bootloader_files"]) == [theirs, mine]

    result = json.loads(await _call("alpha-lead", "POST", "/api/context/bootloader/file",
                                    body={"scope": "project", "project_id": "alpha", "path": "a.md", "content": "Ours."}))
    assert result["status"] == 200, result
    assert (two_projects / "projects" / "alpha" / "context" / "a.md").read_text() == "Ours."


@pytest.mark.asyncio
async def test_the_corsia_agent_adds_a_file_from_any_project_but_a_local_only_one(two_projects):  # noqa: F811
    path = _file(two_projects, "beta", "shared/doc.md")
    _corsia_agent()
    actor = "corsia-agent"
    body = {"scope": "thread", "thread_id": "beta-agent", "path": str(path)}

    said = await _call(actor, "POST", "/api/context/bootloader/attach", body=body)
    assert said.startswith("{") and json.loads(said)["status"] == 200, said

    _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")
    before = _listed("beta-agent"), _workspace_list()
    for target in ({"scope": "thread", "thread_id": "beta-agent"}, {"scope": "workspace"}):
        result = await _call(actor, "POST", "/api/context/bootloader/attach", body={**target, "path": str(path)})
        assert result.startswith("Error: ") and "Local only" in result, (target, result[:300])
    assert (_listed("beta-agent"), _workspace_list()) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["thread", "project"])
async def test_a_skill_linked_to_a_file_the_agent_cannot_open_is_listed_without_its_words(two_projects, scope):  # noqa: F811
    """The person's own list of the same folder still shows the whole row."""
    from core.skill_resolution import local_skill_inventory

    def skill(slug, name):
        folder = _file(two_projects, slug, f"shared/{name}")
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Words of {slug}.\n---\n\nBody.\n")
        return folder

    where = {"project_id": "alpha"} | ({"thread_id": "alpha-lead"} if scope == "thread" else {})
    empty = json.loads(await _call("alpha-lead", "GET", "/api/skills", query={"scope": scope, **where}))
    skills = Path(empty["data"]["root"]) / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    (skills / "theirs").symlink_to(skill("beta", "theirs"))
    (skills / "ours").symlink_to(skill("alpha", "ours"))

    said = await _call("alpha-lead", "GET", "/api/skills", query={"scope": scope, **where})
    rows = {row["name"]: row for row in json.loads(said)["data"]["skills"]}

    assert rows["ours"]["description"] == "Words of alpha."
    assert "Words of beta" not in said and str(two_projects / "projects" / "beta") not in said
    assert (rows["theirs"]["status"], rows["theirs"]["description"]) == ("omitted", "")
    db = get_db()
    try:
        own = local_skill_inventory(scope=scope, workspace=two_projects, db=db, **where)
    finally:
        db.close()
    assert {row.name: row.description for row in own}["theirs"] == "Words of beta."


@pytest.mark.asyncio
async def test_a_skill_is_not_created_behind_a_link_into_another_project(two_projects):  # noqa: F811
    beta = two_projects / "projects" / "beta"
    where = {"scope": "project", "project_id": "alpha"}
    empty = json.loads(await _call("alpha-lead", "GET", "/api/skills", query=where))
    (Path(empty["data"]["root"]) / "skills").symlink_to(beta / "shared")
    before = sorted(beta.rglob("*"))

    result = await _call("alpha-lead", "POST", "/api/skills", body={**where, "name": "new", "description": "New."})

    assert sorted(beta.rglob("*")) == before
    assert result.startswith("Error: ") and REFUSED in result, result[:300]
