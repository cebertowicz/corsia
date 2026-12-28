"""A chat or instruction list an agent names through ``corsia_api`` is held to its project.

The same real tool, routes and two-project workspace as ``test_document_calls_project_fence`` and
``test_file_calls_project_fence``, which cover the routes that take a document or a file.
"""
from __future__ import annotations

import json

import pytest

from infra.project_fence import WITHHELD_LEFT_LOCAL_ONLY, WITHHELD_LOCAL_ONLY, WITHHELD_PROJECT
from tests.event_routing_helpers import mk_thread
from tests.test_artifact_tools_project_fence import (  # noqa: F401 - setup helpers and fixtures
    REFUSED,
    _file,
    _write,
    two_projects,
    workspace,
)
from tests.test_document_calls_project_fence import _call, _corsia_agent, _rows
from tools.conductor_api_policy import registered_routes, route_class
from tools.conductor_api_projects import holds_to_project

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

SAID = "The pelican plan"
CUT = ("`{}` was once in a Local only project, so corsia_api doesn't return its history. "
       "Use get_thread_history, which returns the messages sent since it left.")


def _say(thread_id: str, seq: int = 1, content: str = SAID) -> None:
    _write("INSERT INTO messages(id,thread_id,role,content,metadata,created_at,delivery_state,seq)"
           " VALUES (?,?,'user',?,'{}',?,'delivered',?)",
           f"{thread_id}-m{seq}", thread_id, content, f"2026-11-0{seq}T00:00:00", seq)


def _running(thread_id: str) -> None:
    """A turn that is answering the chat's first message, and has met an error."""
    _write("INSERT INTO active_turns(id,thread_id,execution_epoch,model,status,started_at,error,boot_epoch)"
           " VALUES (?,?,0,'test-model','running','2026-11-01T00:00:00',?,'boot')", f"{thread_id}-turn", thread_id, SAID)
    _write("UPDATE messages SET active_turn_id=? WHERE thread_id=?", f"{thread_id}-turn", thread_id)


def _local_only(slug: str = "beta") -> None:
    _write("INSERT INTO project_inference_policies(project_id,cloud_models_off) VALUES (?,1)", slug)


def _history_calls(thread_id):
    """Every route that returns what a chat holds, as (method, route)."""
    chat = f"/api/threads/{thread_id}"
    return [
        ("GET", f"{chat}/messages"),
        ("POST", f"{chat}/messages/refresh"),
        ("GET", f"{chat}/messages/{thread_id}-m1/tool-results/call"),
        ("GET", f"{chat}/checkpoints"),
        ("GET", f"{chat}/updates"),
        ("GET", f"{chat}/context-snapshot/next-turn"),
        ("GET", f"/api/doc-feedback/thread/{thread_id}"),
        ("POST", f"{chat}/chat-comment-threads"),
        ("POST", f"{chat}/chat-comments"),
    ]


# --- a chat's history ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_lead_is_refused_every_chat_route_for_another_project(two_projects):  # noqa: F811
    _say("beta-agent")
    chat = "/api/threads/beta-agent"
    before = _rows("SELECT * FROM messages ORDER BY id")

    for method, route in (
        *_history_calls("beta-agent"),
        ("POST", f"{chat}/checkpoints"),
        ("POST", f"{chat}/checkpoints/any/cancel"),
        ("POST", f"{chat}/messages/beta-agent-m1/comments/c1/viewed"),
    ):
        result = await _call("alpha-lead", method, route)
        assert result == f"Error: `beta-agent` {REFUSED}", (method, route, result[:300])

    assert _rows("SELECT * FROM messages ORDER BY id") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["beta-lead", "corsia-agent"])
async def test_there_is_no_call_that_adds_a_bare_line_to_a_chat(two_projects, caller):  # noqa: F811
    """An agent's words enter a chat as a send or a comment."""
    _corsia_agent()
    before = _rows("SELECT * FROM messages ORDER BY id")

    route = "/api/threads/beta-agent/system-message"
    result = await _call(caller, "POST", route, body={"content": "a line"})

    assert result == f"Error: No CORSIA API route matches POST {route}."
    assert _rows("SELECT * FROM messages ORDER BY id") == before


@pytest.mark.asyncio
async def test_a_lead_keeps_its_own_projects_chats(two_projects):  # noqa: F811
    _say("beta-agent")

    result = json.loads(await _call("beta-lead", "GET", "/api/threads/beta-agent/messages"))
    checkpoints = json.loads(await _call("beta-lead", "GET", "/api/threads/beta-agent/checkpoints"))

    assert result["status"] == checkpoints["status"] == 200
    assert SAID in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("local_only", [False, True])
async def test_the_corsia_agent_keeps_chats_except_in_a_local_only_project(two_projects, local_only):  # noqa: F811
    _corsia_agent()
    _say("beta-agent")
    if local_only:
        _local_only()

    result = await _call("corsia-agent", "GET", "/api/threads/beta-agent/messages")

    if local_only:
        assert result.startswith("Error: ") and "is in Local only project `beta`" in result
    else:
        assert SAID in result


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["beta-lead", "corsia-agent"])
async def test_a_chat_that_left_a_local_only_project_keeps_its_history_back(two_projects, caller):  # noqa: F811
    """From every agent, its own project's lead and the chat itself included."""
    _corsia_agent()
    for thread_id in ("beta-agent", caller):
        _say(thread_id)
        _write("UPDATE threads SET local_only_cut_seq=1 WHERE id=?", thread_id)

        for method, route in _history_calls(thread_id):
            result = await _call(caller, method, route)
            assert result == f"Error: {CUT.format(thread_id)}", (method, route, result[:300])


@pytest.mark.asyncio
async def test_a_chat_outside_every_project_stays_open_and_a_missing_one_not_found(two_projects):  # noqa: F811
    mk_thread("loose-chat")
    _say("loose-chat")

    assert SAID in await _call("alpha-lead", "GET", "/api/threads/loose-chat/messages")
    assert json.loads(await _call("alpha-lead", "GET", "/api/threads/no-such-chat/messages"))["status"] == 404


# --- lists of chats --------------------------------------------------------------------------------


async def _listed(caller):
    """The chat list's and the running turns' rows for beta's agent."""
    threads = json.loads(await _call(caller, "GET", "/api/threads"))["data"]
    turns = json.loads(await _call(caller, "GET", "/api/turns/active"))["data"]
    return (
        next(row for row in (*threads["threads"], *threads["coordination"]) if row["id"] == "beta-agent"),
        next(row for row in turns["active_turns"] if row["thread_id"] == "beta-agent"),
    )


#: Who reads beta's chats, whether beta is Local only, and what stands in for the words.
_READERS = pytest.mark.parametrize("caller, local_only, withheld", [
    ("alpha-lead", False, WITHHELD_PROJECT), ("alpha-lead", True, WITHHELD_LOCAL_ONLY),
    ("beta-lead", False, None), ("corsia-agent", False, None), ("corsia-agent", True, WITHHELD_LOCAL_ONLY),
])

#: What a chat row says that nobody wrote: ids, times, states and settings.
_ROW_FACTS = {
    "agent_enabled", "agent_status", "archived", "archived_at", "archived_reason", "created_at", "dormant_at", "id",
    "lifecycle_state", "local_only", "local_only_cause", "local_only_effective",
    "local_only_inherited_from_thread_id", "model", "parent_thread_id", "pending_model", "pinned", "profile",
    "project_id", "purged_at", "reasoning_effort", "runtime_context_epoch", "spawned_by", "switch_operation_id",
    "switch_status", "updated_at", "user_id",
}
_ROW_WORDS = {
    "agent_domains", "agent_notes", "agent_paths", "agent_responsibility", "bootloader_files", "last_message",
    "switch_error", "title",
}


def _write_every_word(thread_id="beta-agent"):
    """Words in every field of a chat's row that an agent or the person writes."""
    said = json.dumps([SAID])
    _write("UPDATE threads SET title=?, agent_enabled=1, agent_responsibility=?, agent_notes=?, switch_error=?,"
           " agent_paths=?, agent_domains=?, bootloader_files=? WHERE id=?", *[SAID] * 4, *[said] * 3, thread_id)


@pytest.mark.asyncio
@_READERS
async def test_a_list_shows_another_projects_chat_without_its_words(two_projects, caller, local_only, withheld):  # noqa: F811
    _corsia_agent()
    _say("beta-agent")
    _running("beta-agent")
    _write_every_word()
    if local_only:
        _local_only()

    thread, turn = await _listed(caller)

    assert (thread["project_id"], thread["model"] is not None, turn["status"]) == ("beta", True, "running")
    words = {key: thread[key] for key in _ROW_WORDS}
    if withheld:
        assert words == dict.fromkeys(_ROW_WORDS, withheld)
        assert SAID not in json.dumps([thread, turn])
    else:
        assert all(SAID in value for value in words.values()), words
    assert [turn["user_content_preview"], turn["error"]] == [withheld or SAID] * 2


@pytest.mark.asyncio
async def test_every_field_of_a_listed_chat_is_a_fact_or_words(two_projects):  # noqa: F811
    """A new column joins the list on its own. Until it is named a fact, another project's agent doesn't get it."""
    _say("beta-agent")
    _running("beta-agent")

    thread, _turn = await _listed("beta-lead")

    assert set(thread) == _ROW_FACTS | _ROW_WORDS | {"local_only_inherited_from_title"}


@pytest.mark.asyncio
async def test_a_chat_with_nothing_written_is_not_shown_as_withheld(two_projects):  # noqa: F811
    _say("beta-agent")
    _running("beta-agent")
    _write("UPDATE threads SET agent_paths='[]', agent_domains='[]', bootloader_files='[]' WHERE id='beta-agent'")

    thread, _turn = await _listed("alpha-lead")

    assert [thread[key] for key in ("agent_responsibility", "agent_notes", "switch_error")] == [None] * 3
    assert [thread[key] for key in ("agent_paths", "agent_domains", "bootloader_files")] == ["[]"] * 3


@pytest.mark.asyncio
@_READERS
async def test_a_chat_kept_local_by_another_projects_chat_hides_that_ones_title(
        two_projects, caller, local_only, withheld):  # noqa: F811
    _corsia_agent()
    mk_thread("loose-chat")
    _write("UPDATE threads SET title=?, local_only=1 WHERE id='beta-agent'", SAID)
    _write("UPDATE threads SET parent_thread_id='beta-agent', local_only=1 WHERE id='loose-chat'")
    if local_only:
        _local_only()

    rows = json.loads(await _call(caller, "GET", "/api/threads"))["data"]["threads"]

    row = next(row for row in rows if row["id"] == "loose-chat")
    assert row["local_only_inherited_from_thread_id"] == "beta-agent"
    assert row["local_only_inherited_from_title"] == (withheld or SAID)


@pytest.mark.asyncio
async def test_a_list_leaves_out_the_words_of_a_chat_that_left_a_local_only_project(two_projects):  # noqa: F811
    _say("beta-agent")
    _running("beta-agent")
    _write_every_word()
    _write("UPDATE threads SET local_only_cut_seq=1 WHERE id='beta-agent'")

    thread, turn = await _listed("beta-lead")

    words = [thread["last_message"], thread["switch_error"], turn["user_content_preview"], turn["error"]]
    assert words == [WITHHELD_LEFT_LOCAL_ONLY] * 4
    assert [thread["title"], thread["agent_responsibility"]] == [SAID] * 2


@pytest.mark.asyncio
@_READERS
async def test_the_spending_summary_names_another_projects_chats_without_their_titles(
        two_projects, caller, local_only, withheld):  # noqa: F811
    from infra.time import utc_now_iso

    _corsia_agent()
    _write_every_word()
    _write("INSERT INTO llm_usage (id,thread_id,model,total_tokens,cost_usd,source,created_at)"
           " VALUES ('spent','beta-agent','test-model',10,1.5,'turn',?)", utc_now_iso())
    if local_only:
        _local_only()

    result = json.loads(await _call(caller, "GET", "/api/costs/summary", query={"project": "beta", "days": "7"}))

    assert result["status"] == 200, result
    [row] = result["data"]["top_threads"]
    assert (row["thread_id"], row["project_id"], row["cost_usd"]) == ("beta-agent", "beta", 1.5)
    assert row["title"] == (withheld or SAID)


@pytest.mark.asyncio
@_READERS
async def test_a_running_turn_shows_that_it_runs_without_its_words(
        two_projects, monkeypatch, caller, local_only, withheld):  # noqa: F811
    from api import thread_runtime
    from infra.state import turn_buffers

    _corsia_agent()
    if local_only:
        _local_only()
    monkeypatch.setattr(thread_runtime, "active_turns_for_owner",
                        lambda _user, thread_id: [{"turn_id": f"{thread_id}-turn", "turn_order": 1}])
    monkeypatch.setattr(turn_buffers, "snapshot", lambda thread_id, _identity: {
        "thread_id": thread_id, "reasoning": SAID, "content": SAID, "active_tools": [SAID],
        "started_at": "2026-11-01T00:00:00", "seq": 1})

    data = json.loads(await _call(caller, "GET", "/api/threads/beta-agent/active-turn-state"))["data"]

    assert (data["active"], data["state"]["started_at"]) == (True, "2026-11-01T00:00:00")
    words = [data["state"][key] for key in ("reasoning", "content", "active_tools")]
    assert words == [withheld or SAID, withheld or SAID, [withheld or SAID]]


# --- a project's agents ----------------------------------------------------------------------------


@pytest.mark.asyncio
@_READERS
async def test_a_project_shows_its_agents_and_chats_without_their_words(
        two_projects, caller, local_only, withheld):  # noqa: F811
    _corsia_agent()
    _write_every_word()
    if local_only:
        _local_only()

    project = json.loads(await _call(caller, "GET", "/api/projects/beta"))["data"]
    agents = json.loads(await _call(caller, "GET", "/api/agents", query={"project_id": "beta"}))["data"]["agents"]

    chat = next(row for row in project["conversations"] if row["id"] == "beta-agent")
    assert chat["title"] == (withheld or SAID)
    agent = next(row for row in agents if row["thread_id"] == "beta-agent")
    assert (agent["display_name"], agent["active"]) == (SAID, True)
    words = [agent[key] for key in
             ("responsibility", "responsibility_paths", "responsibility_domains", "coordination_notes")]
    said = withheld or SAID
    assert words == [said, [said], [said], said]


@pytest.mark.asyncio
async def test_a_lead_changes_only_its_own_projects_agents(two_projects):  # noqa: F811
    _write("UPDATE threads SET agent_enabled=1, agent_responsibility='Notes' WHERE id='beta-agent'")
    agent = "SELECT agent_enabled, agent_responsibility FROM threads WHERE id='beta-agent'"
    before = _rows(agent)

    for method, body in (("PATCH", {"responsibility": SAID}), ("PATCH", {"agent_enabled": False}), ("DELETE", None)):
        result = await _call("alpha-lead", method, "/api/agents/beta-agent", body=body)
        assert result == f"Error: `beta-agent` {REFUSED}", (method, result[:300])
    assert _rows(agent) == before

    result = json.loads(await _call("beta-lead", "PATCH", "/api/agents/beta-agent", body={"responsibility": SAID}))
    assert result["status"] == 200, result
    assert _rows(agent) == [{"agent_enabled": 1, "agent_responsibility": SAID}]


# --- instruction files -----------------------------------------------------------------------------


def _instructions(thread_id):
    return _rows("SELECT bootloader_files FROM threads WHERE id=?", thread_id)


@pytest.mark.asyncio
async def test_a_lead_is_refused_another_projects_instructions(two_projects):  # noqa: F811
    beta = two_projects / "projects" / "beta"
    before = _instructions("beta-agent"), sorted(beta.rglob("*"))
    for method, route, body, named in (
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "thread_id": "beta-agent", "files": []}, "beta-agent"),
        ("PATCH", "/api/context/bootloader", {"scope": "thread", "target_id": "beta-agent", "files": []}, "beta-agent"),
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

    assert (_instructions("beta-agent"), sorted(beta.rglob("*"))) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [{"scope": "thread", "thread_id": "alpha-agent"}, {"scope": "workspace"}])
async def test_another_projects_file_cannot_join_an_instruction_list(two_projects, target):  # noqa: F811
    path = _file(two_projects, "beta", "shared/doc.md")
    own = two_projects / "projects" / "alpha" / ".threads" / "alpha-agent" / "context"
    own.mkdir(parents=True)
    (own / "link.md").symlink_to(path)
    spelled = [str(path), f" {path} "] + (["link.md"] if target["scope"] == "thread" else [])

    for name in spelled:
        for method, route, files in (
            ("PATCH", "/api/context/bootloader", {"files": [name]}),
            ("POST", "/api/context/bootloader/attach", {"path": name}),
        ):
            result = await _call("alpha-lead", method, route, body={**target, **files})
            assert result == f"Error: `{path}` {REFUSED}", (route, name, result[:300])

    assert _instructions("alpha-agent") == [{"bootloader_files": None}]


@pytest.mark.asyncio
async def test_a_lead_keeps_its_own_instructions_and_a_file_already_on_the_list(two_projects):  # noqa: F811
    """The person may have put another project's file there; saving the list again opens nothing new."""
    theirs = str(_file(two_projects, "beta", "shared/doc.md"))
    mine = str(_file(two_projects, "alpha", "shared/doc.md"))
    _write("UPDATE threads SET bootloader_files=? WHERE id='alpha-agent'", json.dumps([theirs]))

    result = json.loads(await _call("alpha-lead", "PATCH", "/api/context/bootloader",
                                    body={"scope": "thread", "thread_id": "alpha-agent", "files": [theirs, mine]}))

    assert result["status"] == 200, result
    assert json.loads(_instructions("alpha-agent")[0]["bootloader_files"]) == [theirs, mine]


# --- every route -----------------------------------------------------------------------------------


#: Open calls that name a chat or project, or take a body whose names can't be read here, and are not
#: asked, by why.
_NOT_ASKED = {
    "who works where and how a project is set up, which stay visible": {
        "GET /api/agents", "GET /api/projects/{project_id}", "GET /api/projects/{project_id}/cloud-models-off",
        "GET /api/projects/{project_id}/repos", "GET /api/projects/{project_id}/repos/{name}/branches",
        "GET /api/provider-policy",
    },
    "a project's settings, not its folders": {
        "PATCH /api/projects/{project_id}/repos/{name}", "POST /api/projects/{project_id}/transition",
        "PUT /api/projects/{project_id}/cloud-models-off", "PUT /api/projects/{project_id}/provider-policy/use-workspace",
        "PUT /api/provider-policy/{provider_key}",
    },
    "how a chat runs, not what it says": {
        "GET /api/audit/threads/{thread_id}/metrics/{metric}", "GET /api/models",
        "GET /api/threads/{thread_id}/vendor-account", "POST /api/delegation/threads/{thread_id}/set-model",
        "POST /api/threads/{thread_id}/corsia-agent-account", "POST /api/threads/{thread_id}/warm",
        "PUT /api/threads/{thread_id}/local-only", "PUT /api/threads/{thread_id}/vendor-account",
    },
    "leaves out the words itself": {"GET /api/costs/summary", "GET /api/threads/{thread_id}/active-turn-state"},
    "answers as ``conductor_api_words`` lets this agent read it": {
        "GET /api/measurement/agent-kpis", "GET /api/measurement/agents", "GET /api/measurement/lessons",
        "GET /api/measurement/no-task-calls", "GET /api/measurement/where-to-look", "GET /api/measurement/workflows",
    },
    "answers with figures and no chat's words": {
        "GET /api/measurement/corrected-mistakes", "GET /api/measurement/cost", "GET /api/measurement/key-figures",
        "GET /api/measurement/limits", "GET /api/measurement/models", "GET /api/measurement/series",
        "GET /api/measurement/series/index",
    },
    "refuses an agent": {"GET /api/measurement/corrected-mistakes/list"},
    "asks about the project itself": {"GET /api/delegation/threads/{thread_id}/status"},
    "starts a chat or sends a message": {
        "POST /api/delegation/threads", "POST /api/delegation/threads/{thread_id}/send", "POST /api/threads",
    },
    "a plan or an ask, which have their own rules": {
        "GET /api/attention/queue", "GET /api/attention/raised", "GET /api/attention/rollup",
        "GET /api/plans/activity/scopes/projects/{project_id}", "GET /api/plans/operator/scopes/projects/{project_id}",
        "GET /api/plans/operator/threads/{thread_id}",
    },
    "a chat's browser, which returns no history": {
        "POST /api/browser/{thread_id}/file-chooser/{chooser_id}", "POST /api/browser/{thread_id}/open",
        "WS /api/browser/{thread_id}/stream", "GET /api/saved-logins/offer",
    },
    "takes a file's bytes, not its path": {"POST /api/upload"},
    "the install, its devices, models and connected apps": {
        "GET /api/mcp/servers", "PUT /api/devices", "POST /api/devices/identity", "POST /api/devices/pair/finish", "POST /api/devices/pair/start",
        "PUT /api/mcp/accounts/{account_id}/reach", "POST /api/mcp/import", "POST /api/mcp/servers",
        "PATCH /api/mcp/servers/{app_id}", "PUT /api/mcp/servers/{app_id}/reach", "PATCH /api/models/{model_id:path}/profile",
        "POST /api/providers/local/cancel", "POST /api/providers/local/downloads", "POST /api/providers/local/setup",
        "PUT /api/relay/connection", "PATCH /api/settings", "PATCH /api/settings/models/{model_id:path}",
        "PUT /api/settings/network-servers/{server_id}/models/{model_id:path}/settings",
        "PUT /api/settings/network-servers/{server_id}/settings", "POST /api/system/drain", "POST /api/system/drain/hard-cap",
        "POST /api/system/drain/ready", "POST /api/system/drain/update", "POST /api/system/host-resources/check-load",
        "POST /api/system/restart-self", "PUT /api/system/update-schedule",
    },
}


def _names_a_chat_or_project(field: str) -> bool:
    return field in {"target_id", "scope_id", "project", "agent"} or field.endswith(("thread_id", "project_id"))


def test_every_call_that_names_a_chat_or_project_is_asked_or_listed_with_a_reason():
    """A new call that names one is held to the caller's project, or says here why not."""
    from main import app

    uncovered = {}
    for route in registered_routes(app):
        dependant = getattr(route, "dependant", None)
        if dependant is None or route_class(route) != "open" or not route.path.startswith("/api/"):
            continue
        names = {field.name for field in (*dependant.path_params, *dependant.query_params)}
        plain = False
        for field in dependant.body_params:
            fields = getattr(field.field_info.annotation, "model_fields", None)
            names |= set(fields or {})
            plain |= fields is None
        named = sorted(filter(_names_a_chat_or_project, names)) + (["a plain body"] if plain else [])
        for method in getattr(route, "methods", None) or ("WS",):
            if named and not holds_to_project(method, route.path):
                uncovered[f"{method} {route.path}"] = named

    listed = set().union(*_NOT_ASKED.values())
    assert set(uncovered) == listed, {
        "new": {call: uncovered[call] for call in sorted(set(uncovered) - listed)},
        "gone": sorted(listed - set(uncovered)),
    }
