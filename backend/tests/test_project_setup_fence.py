"""An agent can't take a folder from another project by setting a project up, whichever call it uses.

Same real tools, routes and two-project workspace as ``test_document_calls_project_fence``.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from tests.test_artifact_tools_project_fence import (  # noqa: F401 - setup helpers and fixtures
    REFUSED,
    _file,
    _owned,
    _write,
    no_review_run,
    two_projects,
    workspace,
)
from tests.test_document_calls_project_fence import _call, _corsia_agent, _document, _rows
from tools.artifacts import ArtifactResolveTool
from tools.project_repo_register import ProjectRepoRegisterTool
from tools.projects import CreateProjectTool

pytestmark = pytest.mark.usefixtures("signed_in_defaults")


@pytest.fixture
def root(two_projects, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(two_projects))
    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model", lambda _selector: ("claude-code/sonnet", None))
    return two_projects.resolve()


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / "plan.md").write_text("The first line.\n")
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _setup():
    """Every record that says which folder is whose."""
    return _rows("SELECT id, name, path FROM projects ORDER BY id"), _rows(
        "SELECT project_id, repo_name, repo_path FROM project_repo_policies ORDER BY project_id, repo_name")


async def _opens(root, thread_id, artifact_id) -> bool:
    return not (await ArtifactResolveTool(root).execute(artifact_id=artifact_id, _thread_id=thread_id)).startswith("Error")


async def _link(thread_id, project_id, path, name="linked"):
    return await _call(thread_id, "POST", f"/api/projects/{project_id}/repos",
                       body={"mode": "link", "path": str(path), "name": name})


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", ["projects/beta/shared", "projects/beta"])
async def test_a_lead_cannot_give_a_project_another_projects_folder(root, folder):
    _, artifact_id = await _document(root)
    before = _setup()
    target = root / folder

    calls = [
        ("POST", "/api/projects/alpha/repos", {"mode": "link", "path": str(target), "name": "theirs"}),
        ("POST", "/api/projects", {"name": "gamma", "repo_path": str(target)}),
        ("POST", "/api/projects", {"name": "gamma", "path": str(target)}),
        ("PATCH", "/api/projects/alpha", {"path": str(target)}),
    ]
    for method, route, body in calls:
        assert await _call("alpha-lead", method, route, body=body) == f"Error: `{target}` {REFUSED}", (route, body)
    created = await CreateProjectTool().execute(name="gamma", repo_path=str(target), _thread_id="alpha-lead")
    assert created == f"❌ `{target}` {REFUSED}"

    assert _setup() == before and not (root / "projects" / "gamma").exists()
    assert await _opens(root, "beta-agent", artifact_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", ["projects", "."])
async def test_a_folder_that_holds_another_project_is_refused_too(root, folder):
    _, artifact_id = await _document(root)
    target = _repo((root / folder).resolve())
    before = _setup()

    answers = [
        await _link("alpha-lead", "alpha", target),
        await ProjectRepoRegisterTool().execute(
            repo_path=str(target), repo_name="wide", _thread_id="alpha-agent", _thread_project_id="alpha"),
        await CreateProjectTool().execute(name="gamma", repo_path=str(target), _thread_id="alpha-lead"),
    ]

    if folder == ".":  # corsia_api takes no call that names the workspace's own folder
        assert "Protected file paths are off-limits" in answers.pop(0)
    for answer in answers:
        assert f"`{target}` contains a folder outside your scope. `" in answer and "Ask the CORSIA agent." in answer
    assert _setup() == before and await _opens(root, "beta-agent", artifact_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Beta", "BETA"])
async def test_a_new_project_cannot_land_on_another_projects_folder_by_its_name(root, name):
    _, artifact_id = await _document(root)
    before = _setup()
    refused = f"`{root / 'projects' / 'beta'}` {REFUSED}"

    by_route = await _call("alpha-lead", "POST", "/api/projects", body={"name": name})
    by_tool = await CreateProjectTool().execute(name=name, _thread_id="alpha-lead")

    assert by_route.endswith(refused.partition("projects/beta")[2]) and by_route.startswith("Error: `")
    assert by_tool.endswith(refused.partition("projects/beta")[2]) and by_tool.startswith("❌ `")
    assert _setup() == before and await _opens(root, "beta-agent", artifact_id)


@pytest.mark.asyncio
async def test_a_lead_cannot_change_which_folders_another_project_has(root):
    repo = _repo(root / "theirs")
    assert json.loads(await _link("beta-lead", "beta", repo, "theirs"))["status"] == 200
    artifact_id = await _owned(root, "beta-agent", repo / "plan.md")
    mine = _repo(root / "mine")
    before = _setup()

    for method, route, body in (
        ("DELETE", "/api/projects/beta/repos/theirs", None),
        ("POST", "/api/projects/beta/repos", {"mode": "link", "path": str(mine), "name": "mine"}),
        ("POST", "/api/projects/beta/repos", {"mode": "create", "name": "fresh"}),
        ("PATCH", "/api/projects/beta", {"path": str(root / "projects" / "alpha")}),
    ):
        assert await _call("alpha-lead", method, route, body=body) == f"Error: `beta` {REFUSED}", (method, route, body)

    assert _setup() == before
    assert await _opens(root, "beta-agent", artifact_id) and not await _opens(root, "alpha-lead", artifact_id)


@pytest.mark.asyncio
async def test_a_lead_still_sets_up_projects_with_folders_of_its_own(root):
    mine, new = _repo(root / "mine"), _repo(root / "new")

    assert json.loads(await _link("alpha-lead", "alpha", mine, "mine"))["status"] == 200
    assert json.loads(await _call("alpha-lead", "DELETE", "/api/projects/alpha/repos/mine"))["status"] == 200
    assert json.loads(await _call("alpha-lead", "PATCH", "/api/projects/alpha",
                                  body={"path": str(root / "projects" / "alpha")}))["status"] == 200
    created = json.loads(await _call("alpha-lead", "POST", "/api/projects",
                                     body={"name": "gamma", "repo_path": str(new)}))
    assert created["status"] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_the_corsia_agent_shares_a_folder_unless_its_project_is_local_only(root, local_only):
    _corsia_agent()
    if local_only:
        _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")
    repo = _repo(root / "theirs")
    _write(f"INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('beta','theirs','{repo}')")

    answer = await _link("corsia-agent", "alpha", repo)

    assert ("Local only project `beta`" in answer) is local_only
    assert bool(_rows("SELECT 1 FROM project_repo_policies WHERE project_id='alpha'")) is not local_only


@pytest.mark.asyncio
@pytest.mark.parametrize("nodes", [True, False])
async def test_a_tree_leaves_out_a_repository_the_agent_cannot_open(root, nodes):
    """One repository of both projects, one of them Local only: closed to the other's agents, name included."""
    repo = _repo(root / "both")
    assert json.loads(await _link("alpha-lead", "alpha", repo, "both"))["status"] == 200

    async def listed():
        tree = json.loads(await _call("alpha-lead", "GET", "/api/files/tree",
                                      query={"project_id": "alpha", "nodes": nodes}))
        return [entry["id"] for entry in tree["data"]["roots"]]

    assert await listed() == ["planning", "repo:both"]
    _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")
    _write(f"INSERT INTO project_repo_policies(project_id,repo_name,repo_path) VALUES ('beta','both','{repo}')")
    assert await listed() == ["planning"]
