"""Only the CORSIA agent moves a chat between projects with conversation_set_project.

What an agent can read follows the project its chat is in, so the tool asks
``infra.project_fence`` who is calling and what that caller is fenced from. The
person moves a chat through the app, which this tool does not touch.
"""

from __future__ import annotations

import pytest

from infra.tool_result_errors import reported_failure
from tests.test_history_reads_project_fence import (  # noqa: F401
    CALLER_ALPHA, CORSIA_AGENT, P_ALPHA, P_BETA, P_SECRET, T_ALPHA, T_BETA, T_OPEN, T_SECRET,
    _db, _sql, world,
)

ONLY = "Only the person and the CORSIA agent can move a chat between projects."
LOCAL_ONLY = "is set to Local models only and your chat isn't Local only"


@pytest.fixture(autouse=True)
def no_runtime_effects(monkeypatch):
    async def _none(*_args, **_kwargs):
        return None

    monkeypatch.setattr("thread.runtime_boundary.post_context_boundary_effects", _none)


async def _set_project(chat: str, project: str | None, **caller):
    from tools.conversation_project import SetConversationProjectTool

    return await SetConversationProjectTool().execute(chat, project_id=project, **caller)


def _project_of(chat: str) -> str | None:
    return _db().execute("SELECT project_id FROM threads WHERE id = ?", (chat,)).fetchone()["project_id"]


@pytest.mark.parametrize(
    ("chat", "project"),
    [
        (CALLER_ALPHA, P_BETA),  # its own chat into another project
        (CALLER_ALPHA, None),  # its own chat out of every project
        (T_BETA, P_ALPHA),  # another project's chat into its own
        (T_ALPHA, P_BETA),  # a chat of its own project
        (T_OPEN, P_ALPHA),  # a chat in no project
    ],
)
async def test_any_other_agent_is_refused_and_nothing_moves(world, chat, project):  # noqa: F811
    before = _project_of(chat)

    refused = await _set_project(chat, project, _thread_id=CALLER_ALPHA)

    assert refused.startswith(ONLY)
    assert "(on a phone, pressing and holding it) and choosing Move to project" in refused
    assert "for a standing agent's chat, by asking the CORSIA agent" in refused
    assert reported_failure(refused) is True
    assert _project_of(chat) == before


async def test_a_projects_conductor_is_refused_too(world):  # noqa: F811
    _sql("UPDATE projects SET conductor_thread_id = ? WHERE id = ?", (CALLER_ALPHA, P_ALPHA))

    assert (await _set_project(T_BETA, P_ALPHA, _thread_id=CALLER_ALPHA)).startswith(ONLY)
    assert _project_of(T_BETA) == P_BETA


@pytest.mark.parametrize("caller", [{}, {"_thread_id": None}, {"_thread_id": "no-such-thread"}])
async def test_a_call_with_no_known_caller_is_refused(world, caller):  # noqa: F811
    assert (await _set_project(T_ALPHA, P_BETA, **caller)).startswith(ONLY)
    assert _project_of(T_ALPHA) == P_ALPHA


@pytest.mark.parametrize(("chat", "project"), [
    (T_OPEN, None), (T_OPEN, P_ALPHA), (T_OPEN, P_SECRET), (T_ALPHA, P_BETA), (T_SECRET, None),
])
async def test_a_designated_agent_whose_row_cannot_be_read_is_refused(world, monkeypatch, chat, project):  # noqa: F811
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda db=None: "no-such-thread")
    before = _project_of(chat)

    assert (await _set_project(chat, project, _thread_id="no-such-thread")).startswith(ONLY)
    assert _project_of(chat) == before


@pytest.mark.parametrize(("caller", "chat", "project", "counted"), [
    (CALLER_ALPHA, T_ALPHA, P_BETA, [{"local_only": False}]),
    (CORSIA_AGENT, T_ALPHA, P_SECRET, [{"local_only": True}]),
    (CORSIA_AGENT, T_ALPHA, P_BETA, []),
])
async def test_a_refused_move_is_counted_once_by_kind(world, monkeypatch, caller, chat, project, counted):  # noqa: F811
    events = []
    monkeypatch.setattr(
        "tools.conversation_project.emit_product_event",
        lambda *name, thread_id, properties: events.append((*name, thread_id, properties)),
    )

    await _set_project(chat, project, _thread_id=caller)

    assert events == [("project_fence", "move_refused", caller, properties) for properties in counted]


async def test_a_refusal_says_the_same_for_ids_that_exist_and_ids_that_do_not(world):  # noqa: F811
    real = await _set_project(T_BETA, P_BETA, _thread_id=CALLER_ALPHA)

    assert await _set_project("no-such-chat", P_BETA, _thread_id=CALLER_ALPHA) == real
    assert await _set_project(T_BETA, "no-such-project", _thread_id=CALLER_ALPHA) == real


async def test_the_corsia_agent_moves_a_chat_between_ordinary_projects_and_out(world):  # noqa: F811
    await _set_project(T_ALPHA, P_BETA, _thread_id=CORSIA_AGENT)
    assert _project_of(T_ALPHA) == P_BETA

    await _set_project(T_ALPHA, None, _thread_id=CORSIA_AGENT)
    assert _project_of(T_ALPHA) is None


@pytest.mark.parametrize(("chat", "project"), [(T_ALPHA, P_SECRET), (T_SECRET, P_ALPHA), (T_SECRET, None)])
async def test_the_corsia_agent_is_refused_into_and_out_of_a_local_models_only_project(
    world, chat, project,  # noqa: F811
):
    before = _project_of(chat)

    refused = await _set_project(chat, project, _thread_id=CORSIA_AGENT)

    assert LOCAL_ONLY in refused
    assert "(on a phone, pressing and holding it) and choosing Move to project" in refused
    assert "A standing agent's chat doesn't have that; you can move it once" in refused
    assert reported_failure(refused) is True
    assert _project_of(chat) == before


async def test_a_local_only_corsia_agent_moves_a_chat_into_and_out_of_one(world):  # noqa: F811
    """The same answer the file and history walls give that agent."""
    _sql("UPDATE threads SET local_only = 1 WHERE id = ?", (CORSIA_AGENT,))

    await _set_project(T_ALPHA, P_SECRET, _thread_id=CORSIA_AGENT)
    assert _project_of(T_ALPHA) == P_SECRET
    await _set_project(T_ALPHA, P_ALPHA, _thread_id=CORSIA_AGENT)
    assert _project_of(T_ALPHA) == P_ALPHA


async def test_the_persons_own_move_is_unchanged(world):  # noqa: F811
    from api.thread_mutations import _write_metadata_patch

    owner = _db().execute("SELECT user_id FROM threads WHERE id = ?", (T_ALPHA,)).fetchone()["user_id"]

    assert _write_metadata_patch(T_ALPHA, owner, {"project_id": P_SECRET}, "t1")["status"] == "ok"
    assert _project_of(T_ALPHA) == P_SECRET
