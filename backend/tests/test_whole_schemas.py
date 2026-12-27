"""#5123: every schema tools_load returns reaches the agent whole, or is named as not loaded."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from core.loaded_tool_usage import _schemas
from core.token_estimation import _estimate_tokens
from core.tool_result_projection import (
    HARNESS_TOOL_RESULT_BUDGET_TOKENS,
    render_tool_result_for_model,
)
from delegation_fixtures import deleg_db  # noqa: F401
from tests.plan_execution_helpers import execute_as, open_turn
from tools.catalog import TOOL_PACKS, pack_members
from tools.whole_schemas import whole_schemas_reply

CUT = "CORSIA_TOOL_RESULT_PREVIEW"
NOT_LOADED = "Not loaded yet, because this reply has no room for them whole: "


@pytest.fixture
def registry(tmp_path):
    from subagents.harness_tool_bridge import build_tool_registry

    return build_tool_registry(str(tmp_path))


def _as_the_agent_sees(text: str) -> str:
    message = SimpleNamespace(role="tool", content=text, message_id="message")
    return render_tool_result_for_model(
        "thread", message, budget_tokens=HARNESS_TOOL_RESULT_BUDGET_TOKENS,
    )


def _not_loaded(text: str) -> list[str]:
    """The tools a reply says it left out."""
    for line in text.split("\n"):
        if line.startswith(NOT_LOADED):
            return line[len(NOT_LOADED):].split(". Load the ones", 1)[0].split(", ")
    return []


def _schema(name: str, words: int) -> dict:
    return {"name": name, "description": "word " * words, "parameters": {"type": "object"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("pack", list(TOOL_PACKS))
async def test_every_tool_in_a_pack_arrives_whole(registry, pack, deleg_db, monkeypatch):  # noqa: F811
    """Following the reply's own next step loads the whole pack, with nothing cut.

    Each call runs through the registry in a Turn whose ``post_update`` reminder is due,
    so text added after the tool returns is counted too.

    A cut here means one tool's schema is over the limit alone: shorten its text, or move
    what only explains the answer into the answer.
    """
    monkeypatch.setattr("tools.post_update_reminder._wants_reminder", lambda *_args: True)
    turn = open_turn(deleg_db, "sender-self", f"load-{pack}")

    async def load(**params) -> str:
        return _as_the_agent_sees(
            await execute_as(registry, turn, "sender-self", "tools_load", params))

    arrived: dict[str, dict] = {}
    reply = await load(pack=pack)
    while True:
        assert CUT not in reply
        found = {name: json.loads(text) for name, text in _schemas(reply)}
        assert found and not found.keys() & arrived.keys()
        arrived |= found
        rest = _not_loaded(reply)
        if not rest:
            break
        reply = await load(names=rest)

    assert arrived == {
        name: registry.get(name).to_schema()["function"] for name in pack_members()[pack]
    }


def test_a_full_reply_names_the_rest_and_keeps_its_note():
    schemas = [_schema(f"app_tool_{index}", 900) for index in range(6)]

    reply = _as_the_agent_sees(whole_schemas_reply(schemas, note="Error: Tool 'nope' not found."))

    loaded = [name for name, _text in _schemas(reply)]
    assert CUT not in reply
    assert 1 < len(loaded) < 6
    assert reply.startswith(f"Loaded {len(loaded)} tool(s).")
    assert loaded + _not_loaded(reply) == [schema["name"] for schema in schemas]
    assert reply.endswith("Error: Tool 'nope' not found.")


@pytest.mark.parametrize(("others", "note"), [
    ([f"app_tool_{index}_with_a_rather_long_name" for index in range(19)], ""),
    ([], "Error: Tool 'nope' not found. " + "Did you mean another one? " * 12),
])
def test_a_schema_that_fits_only_by_itself_is_asked_for_by_itself(others, note):
    """The text around the last schema never gets it cut; the next call brings it whole."""
    words = 1
    while _estimate_tokens(whole_schemas_reply([_schema("big", words + 1)])) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS:
        words += 1
    big = _schema("big", words)
    schemas = [big, *(_schema(name, 5) for name in others)]

    reply = _as_the_agent_sees(whole_schemas_reply(schemas, note=note))

    assert CUT not in reply
    assert _schemas(reply) == []
    assert _not_loaded(reply) == ["big", *others]
    assert "Load big in a call of its own" in reply
    assert reply.endswith(note)
    alone = _as_the_agent_sees(whole_schemas_reply([big]))
    assert CUT not in alone
    assert [name for name, _text in _schemas(alone)] == ["big"]


def test_a_schema_too_big_on_its_own_goes_out_alone():
    """A connected app's schema is not ours to shorten; the marker says where the rest is."""
    schemas = [_schema("huge", 6_000), _schema("small", 5)]

    reply = whole_schemas_reply(schemas)

    assert [name for name, _text in _schemas(reply)] == ["huge"]
    seen = _as_the_agent_sees(reply)
    assert CUT in seen
    assert _not_loaded(seen) == ["small"]
