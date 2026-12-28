"""A chat or project an agent creates keeps the limits on models its creator has.

Real tools and routes in the two-project workspace of ``test_document_calls_project_fence``. An agent
reaches the routes through ``corsia_api``; a person's own request to them is unchanged.
"""
from __future__ import annotations

import json

import pytest

import infra.local_only as local_only
from llm.delegation_model import eligible_delegation_model
from prompts.cloud_off import local_only_text
from tests.test_artifact_tools_project_fence import _write, two_projects, workspace  # noqa: F401
from tests.test_document_calls_project_fence import _call, _corsia_agent, _rows
from tools.projects import CreateProjectTool
from vendor_account_fixtures import default_id, set_legacy_policy

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("signed_in_defaults")]

CLOUD, LOCAL = "claude-code/sonnet", "omlx@local/qwen"
PERSON = {"id": "user-1", "token_kind": "session"}

#: Who creates it, and the limit on models that agent has.
_LIMITS = pytest.mark.parametrize("caller, limit", [
    ("corsia-agent", "none"), ("corsia-agent", "own chat"), ("beta-lead", "its project"),
])


@pytest.fixture
def root(two_projects, monkeypatch):  # noqa: F811
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, **_kwargs: selector == CLOUD)
    monkeypatch.setattr(local_only, "_ready_local_selectors", lambda: (LOCAL,))
    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model", lambda selector, **_kwargs: (selector, None))
    _corsia_agent()
    return two_projects


def _limit(caller: str, limit: str) -> None:
    if limit == "own chat":
        _write("UPDATE threads SET local_only=1 WHERE id=?", caller)
    elif limit == "its project":
        _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES ('beta',1)")


def _chats(title: str = "Started here") -> list[tuple]:
    return [tuple(row.values()) for row in _rows(
        "SELECT model, project_id, local_only FROM threads WHERE title=?", title)]


def _leads() -> list[tuple]:
    return [tuple(row.values()) for row in _rows(
        "SELECT t.model, t.local_only FROM projects p JOIN threads t ON t.id=p.conductor_thread_id "
        "WHERE p.name='Garden'")]


def _made(root) -> tuple:
    """Every project folder, project and chat there is."""
    return ({path.name for path in (root / "projects").iterdir()},
            _rows("SELECT id FROM projects ORDER BY id"), _rows("SELECT id FROM threads ORDER BY id"))


async def _start_chat(caller: str, **body):
    return json.loads(await _call(caller, "POST", "/api/threads", body={"title": "Started here", **body}))


async def _start_project(caller: str, how: str) -> bool:
    """Whether the project was created, through the agent's own tool or the route."""
    if how == "tool":
        result = await CreateProjectTool().execute(name="Garden", description="Beds", _thread_id=caller)
        return result.startswith("{")
    result = json.loads(await _call(caller, "POST", "/api/projects", body={"name": "Garden", "description": "Beds"}))
    return result["status"] == 200


# --- chats ---------------------------------------------------------------------------------------


@_LIMITS
@pytest.mark.parametrize("model", [CLOUD, LOCAL])
async def test_a_chat_an_agent_starts_keeps_that_agents_limit(root, caller, limit, model):
    _limit(caller, limit)

    result = await _start_chat(caller, model=model, project_id="beta")

    if limit != "none" and model == CLOUD:
        assert (result["status"], _chats()) == (409, [])
    else:
        assert (result["status"], _chats()) == (200, [(model, "beta", int(limit == "own chat"))])


async def test_a_chat_an_agent_starts_keeps_to_the_new_chats_project(root):
    _limit("beta-lead", "its project")

    assert (await _start_chat("corsia-agent", model=CLOUD, project_id="beta"))["status"] == 409
    assert _chats() == []
    assert (await _start_chat("corsia-agent", model=CLOUD, project_id="alpha"))["status"] == 200
    assert _chats() == [(CLOUD, "alpha", 0)]


async def test_a_chat_with_no_model_yet_still_carries_its_starters_mark(root):
    _limit("corsia-agent", "own chat")

    assert (await _start_chat("corsia-agent"))["status"] == 200
    assert _chats() == [(None, None, 1)]


async def test_a_person_still_opens_a_cloud_chat_in_a_local_models_only_project(root, monkeypatch):
    from api import threads

    async def _person(_token):
        return PERSON
    monkeypatch.setattr(threads, "authenticate_async", _person)
    _limit("beta-lead", "its project")

    created = await threads.create_thread("t", {"title": "Started here", "model": CLOUD, "project_id": "beta"})

    assert set(created) == {"thread_id"}
    assert _chats() == [(CLOUD, "beta", 0)]


@pytest.mark.parametrize("second_allowed", [True, False])
async def test_a_chat_an_agent_starts_runs_on_an_account_both_scopes_allow(root, second_allowed):
    """The CORSIA agent's own scope turns the Default account off; the new chat's project allows both."""
    from connections.vendor_accounts import add_account, set_account_state

    default = default_id("claude-code")
    second = add_account("claude-code", "Second")["id"]
    set_account_state(second, "signed_in", expected_revision=0)
    set_legacy_policy("beta", "claude-code", allowlist=[default, second])
    set_legacy_policy(None, "claude-code", allowlist=[second] if second_allowed else [])

    result = await _start_chat("corsia-agent", model=CLOUD, project_id="beta")

    bound = _rows("SELECT a.account_id FROM thread_vendor_accounts a JOIN threads t ON t.id=a.thread_id "
                  "WHERE t.title='Started here'")
    if second_allowed:
        assert (result["status"], bound) == (200, [{"account_id": second}])
    else:
        assert (result["status"], bound, _chats()) == (400, [], [])


# --- projects ------------------------------------------------------------------------------------


@_LIMITS
@pytest.mark.parametrize("how", ["route", "tool"])
async def test_a_project_an_agent_creates_starts_its_lead_on_that_agents_model_and_limit(root, caller, limit, how):
    _limit(caller, limit)
    _write("UPDATE threads SET model=? WHERE id='corsia-agent'", CLOUD)
    _write("UPDATE threads SET model=? WHERE id=?", LOCAL, caller)

    assert await _start_project(caller, how)
    assert _leads() == [(LOCAL, int(limit != "none"))]


@pytest.mark.parametrize("how", ["route", "tool"])
@pytest.mark.parametrize("caller, limit", [("corsia-agent", "own chat"), ("beta-lead", "its project")])
async def test_a_refused_project_leaves_nothing_behind(root, caller, limit, how):
    _limit(caller, limit)
    _write("UPDATE threads SET model=? WHERE id=?", CLOUD, caller)
    before = _made(root)

    assert not await _start_project(caller, how)
    assert _made(root) == before


@pytest.mark.parametrize("how", ["route", "tool"])
async def test_a_project_whose_lead_has_no_allowed_account_is_refused_and_leaves_nothing_behind(root, how):
    """The creating agent's project allows no account for its own model, so the new lead has none either."""
    set_legacy_policy("beta", "claude-code", allowlist=[])
    _write("UPDATE threads SET model=? WHERE id='beta-lead'", CLOUD)
    before = _made(root)

    if how == "tool":
        result = await CreateProjectTool().execute(name="Garden", description="Beds", _thread_id="beta-lead")
        assert "account_project_denied" in result
    else:
        result = json.loads(await _call("beta-lead", "POST", "/api/projects", body={"name": "Garden"}))
        assert result["status"] == 400
    assert _made(root) == before


# --- what a refused agent is told ----------------------------------------------------------------


_GENERAL = "API request failed; check the route schema, target and current state"


@pytest.mark.parametrize("path, body, spawn", [
    ("/api/threads", {"title": "Started here", "model": CLOUD}, True),
    ("/api/projects", {"name": "Garden"}, True),
    ("/api/delegation/threads", {"title": "Started here", "model": CLOUD}, True),
    ("/api/delegation/threads/beta-agent/set-model", {"model": CLOUD}, False),
])
async def test_an_agent_refused_a_model_is_told_which_limit_and_which_models_are_ready(
    root, monkeypatch, path, body, spawn,
):
    ready = (LOCAL, "omlx@local/qw\u00e9n 100%\nline two")
    monkeypatch.setattr(local_only, "_ready_local_selectors", lambda: ready)
    # The fixture's stand-in accepts every model, which would hide a refusal the real check gives first.
    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model", eligible_delegation_model)
    _write("UPDATE threads SET local_only=1, model=? WHERE id='corsia-agent'", CLOUD)
    _write("UPDATE threads SET local_only=1, model=? WHERE id='beta-agent'", LOCAL)

    result = json.loads(await _call("corsia-agent", "POST", path, body=body))

    assert result == {"status": 409, "error": _GENERAL, "remedy": local_only_text(
        CLOUD, list(ready), cause="thread_local_only", spawn=spawn)}


async def test_an_agent_moving_a_chat_is_told_its_project_refuses_the_model(root, monkeypatch):
    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model", eligible_delegation_model)
    _limit("beta-lead", "its project")
    _write("UPDATE threads SET model=? WHERE id='beta-agent'", LOCAL)

    result = json.loads(await _call(
        "corsia-agent", "POST", "/api/delegation/threads/beta-agent/set-model", body={"model": CLOUD}))

    assert result == {"status": 409, "error": _GENERAL, "remedy": local_only_text(
        CLOUD, [LOCAL], cause="project_cloud_off")}
    assert _rows("SELECT model FROM threads WHERE id='beta-agent'") == [{"model": LOCAL}]


async def test_an_agent_refused_for_another_reason_still_gets_only_the_general_line(root):
    assert await _start_project("corsia-agent", "route")

    result = json.loads(await _call("corsia-agent", "POST", "/api/projects", body={"name": "Garden"}))

    assert result == {"status": 409, "error": _GENERAL}


async def test_a_persons_project_still_starts_on_the_corsia_agents_model(root, monkeypatch):
    from api import projects

    async def _person(_token):
        return PERSON
    monkeypatch.setattr(projects, "authenticate_async", _person)
    _limit("corsia-agent", "own chat")
    _write("UPDATE threads SET model=? WHERE id='corsia-agent'", CLOUD)

    assert (await projects.create_project("t", projects.ProjectCreate(name="Garden")))["created"] is True
    assert _leads() == [(CLOUD, 0)]
