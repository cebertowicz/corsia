"""An agent may name an effort level when it starts a worker.

The level is checked against the model's row in the model list, saved on the worker's
thread at creation, and read back by every later turn of a worker's Claude Code or
Codex process. Naming none changes nothing.
"""
from __future__ import annotations

import json
import time

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from tests.rule_worker_helpers import OWNER, world  # noqa: F401

CODEX_LEVELS = ["low", "medium", "high", "xhigh", "max", "ultra"]


def _row(connection: str, config, **capabilities) -> dict:
    caps = {"supports_reasoning": config is not None, **capabilities}
    if config is not None:
        caps["reasoning_config"] = config
    return {"id": f"{connection}/m", "connection": connection, "capabilities": caps}


def _levels(*values: str) -> dict:
    return {"type": "effort_levels", "values": list(values), "default": values[0]}


# ---- the shared check -------------------------------------------------------------------------


def test_a_codex_level_dispatch_would_change_is_refused_with_the_levels_that_run_as_named():
    from llm.effort_check import WOULD_CHANGE, check_effort

    row = _row("codex", _levels(*CODEX_LEVELS))
    for level, other in (("max", "xhigh"), ("ultra", "high")):
        verdict = check_effort(row, level)
        assert verdict.cause == WOULD_CHANGE
        assert f"lists effort '{level}', but CORSIA would run it as '{other}'" in verdict.refusal
        assert "Levels it runs as named: low, medium, high, xhigh. Nothing was started." in verdict.refusal


@pytest.mark.parametrize("connection", ["claude-code", "codex"])
def test_every_level_accepted_for_a_harness_model_runs_as_named(connection):
    from infra.effort import clamp_effort
    from llm.effort_check import check_effort

    runtime = "cc" if connection == "claude-code" else "codex"
    row = _row(connection, _levels("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
    accepted = [level for level in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
                if check_effort(row, level).accepted]
    assert accepted
    assert all(clamp_effort(level, runtime) == level for level in accepted)


def test_a_harness_row_that_lists_no_levels_takes_the_harnesses_valid_set():
    from llm.effort_check import NOT_TAKEN, check_effort

    row = _row("claude-code", None)
    assert check_effort(row, "max").accepted and check_effort(row, "low").accepted
    verdict = check_effort(row, "ultra")
    assert verdict.cause == NOT_TAKEN
    assert "It takes: low, medium, high, xhigh, max. Nothing was started." in verdict.refusal


def test_a_level_the_row_does_not_list_is_refused_with_the_levels_it_takes():
    from llm.effort_check import NOT_TAKEN, check_effort

    verdict = check_effort(_row("omlx", _levels("low", "medium", "xhigh")), "high")
    assert verdict.cause == NOT_TAKEN
    assert verdict.refusal == (
        "Error: effort 'high' is not a level omlx/m takes. It takes: low, medium, xhigh. Nothing was started. "
        "Send it again with one of these, or leave effort out to run at its usual level."
    )


def test_a_model_with_only_on_or_off_thinking_takes_no_level():
    from llm.effort_check import NO_LEVELS, check_effort

    for row in (_row("omlx", {"type": "boolean", "default": True}), _row("omlx", None)):
        verdict = check_effort(row, "high")
        assert verdict.cause == NO_LEVELS
        assert "takes no effort level (its thinking is only on or off). Nothing was started." in verdict.refusal


def test_a_native_row_that_lists_nothing_passes_the_level_through_with_a_note():
    from llm.effort_check import check_effort

    for row in (
        _row("external", None, reasoning_levels_unknown=True),
        _row("omlx", {"type": "effort_levels", "values": [], "default": None}),
    ):
        verdict = check_effort(row, "high")
        assert verdict.accepted
        assert verdict.note == f"{row['id']} lists no effort levels, so CORSIA can't confirm 'high' applies."


def test_every_level_accepted_for_a_native_model_is_kept_by_dispatch(deleg_db):
    """The check and the dispatch reconcile can't disagree: both read the same catalog row."""
    from llm.effort_check import check_effort
    from llm.model_status import get_model_status_rows
    from llm.reasoning_config import effective_reasoning_effort

    shape = {"type": "effort_levels", "values": ["low", "medium", "xhigh"], "default": "low", "supports_auto": True}
    deleg_db.execute(
        "UPDATE models SET metadata_json=? WHERE id='omlx@local/qwen'",
        (json.dumps({"reasoning_shape": shape}),),
    )
    deleg_db.commit()
    row = next(item for item in get_model_status_rows() if item["id"] == "omlx@local/qwen")
    assert row["capabilities"]["reasoning_config"]["values"] == shape["values"]

    for level in ("none", "low", "medium", "high", "xhigh", "max"):
        if check_effort(row, level).accepted:
            assert effective_reasoning_effort(level, "omlx@local/qwen") == level
    assert [level for level in ("low", "medium", "high", "xhigh") if check_effort(row, level).accepted] == [
        "low", "medium", "xhigh"]


# ---- the read-only helpers in infra.effort ---------------------------------------------------------


@pytest.mark.parametrize("runtime", ["cc", "codex"])
def test_sent_as_agrees_with_the_clamp_and_valid_levels_all_run_as_named(runtime):
    from infra import effort

    for level in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "bogus"):
        assert effort.sent_as(level, runtime) == effort.clamp_effort(level, runtime)
    assert all(effort.clamp_effort(level, runtime) == level for level in effort.valid_levels(runtime))


# ---- the tools --------------------------------------------------------------------------------------


def _argv(world) -> list[str]:
    path = world["reply"].parent / "reply.argv"
    for _ in range(100):
        if path.exists() and path.read_text():
            return json.loads(path.read_text())
        time.sleep(0.05)
    raise AssertionError("the worker's process never started")


def _children() -> list[dict]:
    from infra.database import get_db

    return [dict(row) for row in get_db().execute(
        "SELECT id, model, reasoning_effort FROM threads WHERE spawned_by=?", (OWNER,))]


async def _task(**kwargs) -> str:
    from tools.delegate_task import DelegateTaskTool

    return await DelegateTaskTool().execute(task="do it", model="claude-code/sonnet", _thread_id=OWNER, **kwargs)


@pytest.mark.asyncio
async def test_delegate_task_saves_the_level_starts_the_process_at_it_and_echoes_it(world):
    receipt = json.loads(await _task(effort="high"))

    assert receipt["effort"] == "high" and "effort_note" not in receipt
    assert [(c["id"], c["reasoning_effort"]) for c in _children()] == [(receipt["thread_id"], "high")]
    argv = _argv(world)
    assert argv[argv.index("--effort") + 1] == "high"


@pytest.mark.asyncio
async def test_delegate_task_without_effort_is_as_before(world):
    receipt = json.loads(await _task())

    assert "effort" not in receipt and "effort_note" not in receipt
    assert [c["reasoning_effort"] for c in _children()] == [None]
    assert "--effort" not in _argv(world)


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["ultra", "none"])
async def test_delegate_task_refuses_a_level_the_model_does_not_take_and_starts_nothing(world, effort):
    refusal = await _task(effort=effort)

    assert refusal.startswith(f"Error: effort '{effort}' is not a level claude-code/sonnet takes. It takes: ")
    assert "Nothing was started." in refusal
    assert _children() == []
    assert not (world["reply"].parent / "reply.argv").exists()


@pytest.mark.asyncio
async def test_delegate_create_thread_saves_the_level_and_echoes_it(world):
    from tools.delegation import DelegateCreateThreadTool

    receipt = json.loads(await DelegateCreateThreadTool().execute(
        model="claude-code/sonnet", thread_kind="subagent", effort="xhigh", _thread_id=OWNER))

    assert receipt["effort"] == "xhigh"
    assert [(c["id"], c["reasoning_effort"]) for c in _children()] == [(receipt["thread_id"], "xhigh")]


@pytest.mark.asyncio
async def test_delegate_create_thread_refuses_a_bad_level_and_creates_nothing(world):
    from tools.delegation import DelegateCreateThreadTool

    refusal = await DelegateCreateThreadTool().execute(
        model="claude-code/sonnet", thread_kind="subagent", effort="ultra", _thread_id=OWNER)

    assert refusal.startswith("Error: effort 'ultra' is not a level claude-code/sonnet takes.")
    assert _children() == []


@pytest.mark.asyncio
async def test_delegate_create_thread_without_effort_saves_nothing(world):
    from tools.delegation import DelegateCreateThreadTool

    receipt = json.loads(await DelegateCreateThreadTool().execute(
        model="claude-code/sonnet", thread_kind="subagent", _thread_id=OWNER))

    assert "effort" not in receipt
    assert [c["reasoning_effort"] for c in _children()] == [None]


def test_the_spawn_tools_describe_effort_and_the_model_list_names_where_levels_are():
    from tools.delegate_task import DelegateTaskTool
    from tools.delegation import DelegateCreateThreadTool
    from tools.model_catalog import ModelCatalogTool

    for tool in (DelegateTaskTool(), DelegateCreateThreadTool()):
        field = tool.parameters["properties"]["effort"]
        assert "capabilities.reasoning_config.values" in field["description"]
        assert "effort" not in tool.parameters.get("required", [])
    assert "capabilities.reasoning_config gives the effort levels a model takes" in ModelCatalogTool().description


# ---- dispatch ---------------------------------------------------------------------------------------


def _turn(*, saved, sent=None, is_subagent=True, provider="cc"):
    from types import SimpleNamespace

    from infra.thread_execution import _turn_effort

    options = {"reasoning_effort": sent} if sent else {}
    batch = SimpleNamespace(items=[SimpleNamespace(delivery_options=options)])
    prepared = SimpleNamespace(is_subagent=is_subagent, provider=provider,
                               thread_row={"reasoning_effort": saved})
    return _turn_effort(batch, prepared)


@pytest.mark.parametrize("provider", ["cc", "codex"])
def test_a_workers_later_turns_run_at_its_saved_level(provider):
    assert _turn(saved="xhigh", provider=provider) == "xhigh"


def test_a_worker_with_no_saved_level_gets_the_default():
    assert _turn(saved=None) is None
    assert _turn(saved="") is None


def test_a_level_sent_with_the_message_wins_over_the_saved_one():
    assert _turn(saved="xhigh", sent="low") == "low"


@pytest.mark.parametrize("kwargs", [
    {"is_subagent": False},
    {"provider": "omlx"},
    {"provider": "native"},
])
def test_threads_that_are_not_cc_or_codex_workers_dispatch_as_before(kwargs):
    assert _turn(saved="xhigh", **kwargs) is None
