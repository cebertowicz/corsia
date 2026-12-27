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
from tests.conftest import _wait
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

    verdict = check_effort(_row("omlx", {"type": "boolean", "default": True}), "high")
    assert verdict.cause == NO_LEVELS
    assert verdict.refusal == (
        "Error: omlx/m takes no effort level (its thinking is only on or off). "
        "Nothing was started. Send it again without effort."
    )


def test_a_native_row_that_lists_nothing_passes_the_level_through_with_a_note():
    from llm.effort_check import check_effort

    for row in (
        _row("omlx", None),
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
    argv = await _wait_child_launch(world, receipt["thread_id"])
    assert argv is not None, "the worker's process never started"
    assert argv[argv.index("--effort") + 1] == "high"


@pytest.mark.asyncio
async def test_delegate_task_without_effort_is_as_before(world):
    receipt = json.loads(await _task())

    assert "effort" not in receipt and "effort_note" not in receipt
    assert [c["reasoning_effort"] for c in _children()] == [None]
    argv = await _wait_child_launch(world, receipt["thread_id"])
    assert argv is not None, "the worker's process never started"
    assert "--effort" not in argv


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
        assert "listed in its model_catalog row at effort." in field["description"]
        assert "effort" not in tool.parameters.get("required", [])
    assert "effort lists the levels the model takes" in ModelCatalogTool().description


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


# ---- a row with no reported shape, and an External row with unknown levels --------------------------


def test_a_local_row_with_no_reported_shape_passes_the_level_through_as_the_server_gets_it():
    from llm.effort_check import check_effort
    from llm.providers.omlx_thinking import wire_reasoning_effort

    row = _row("omlx", None)
    verdict = check_effort(row, "high")
    assert verdict.accepted and "can't confirm 'high' applies" in verdict.note
    assert wire_reasoning_effort("high", None) == "high"


def test_an_external_row_with_unknown_levels_is_refused_because_no_level_reaches_the_wire():
    from llm.effort_check import NO_LEVELS, check_effort
    from tests.test_external_reasoning_levels import _send

    verdict = check_effort(_row("external", None, reasoning_levels_unknown=True), "high")
    assert verdict.cause == NO_LEVELS
    assert verdict.refusal == (
        "Error: external/m takes no effort level (CORSIA has no list of its levels, so it sends none). "
        "Nothing was started. Send it again without effort."
    )
    assert "reasoning_effort" not in _send("high", None)


# ---- delegate_create_thread: a worker only ----------------------------------------------------------


@pytest.mark.asyncio
async def test_delegate_create_thread_refuses_effort_on_a_chat_thread_and_creates_nothing(world):
    from infra.database import get_db
    from tools.delegation import DelegateCreateThreadTool

    before = get_db().execute("SELECT COUNT(*) FROM threads").fetchone()[0]
    for kind in ({}, {"thread_kind": "chat"}):
        refusal = await DelegateCreateThreadTool().execute(
            model="claude-code/sonnet", effort="low", _thread_id=OWNER, **kind)
        assert refusal == (
            "Error: effort can be set only on a worker (thread_kind 'subagent'). Nothing was created. "
            "Send it again without effort, or with thread_kind 'subagent'."
        )
    assert get_db().execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before


@pytest.mark.asyncio
async def test_delegate_create_thread_chat_without_effort_is_as_before(world):
    from tools.delegation import DelegateCreateThreadTool

    receipt = json.loads(await DelegateCreateThreadTool().execute(model="claude-code/sonnet", _thread_id=OWNER))
    assert "effort" not in receipt and receipt["thread_kind"] == "chat"


@pytest.mark.asyncio
async def test_delegate_create_thread_chat_with_a_blank_effort_is_created_as_before(world):
    from tools.delegation import DelegateCreateThreadTool

    receipt = json.loads(await DelegateCreateThreadTool().execute(
        model="claude-code/sonnet", effort="   ", _thread_id=OWNER))
    assert "effort" not in receipt and receipt["thread_kind"] == "chat"


@pytest.mark.asyncio
async def test_delegate_create_thread_chat_with_a_non_string_effort_is_refused_as_not_a_string(world):
    from infra.database import get_db
    from tools.delegation import DelegateCreateThreadTool

    before = get_db().execute("SELECT COUNT(*) FROM threads").fetchone()[0]
    refusal = await DelegateCreateThreadTool().execute(model="claude-code/sonnet", effort=3, _thread_id=OWNER)
    assert refusal == "Error: effort must be a string. Nothing was started. Send it again without effort."
    assert get_db().execute("SELECT COUNT(*) FROM threads").fetchone()[0] == before


# ---- a worker's next turn, through the real send path -----------------------------------------------


def _argv_file(world):
    return world["reply"].parent / "reply.argv"


def _launches_file(world):
    """One JSON line per launch this test started, each tagged with the thread it was for."""
    return world["reply"].parent / "reply.launches"


async def _wait_argv(world, *, absent_for: float = 0.0) -> list[str] | None:
    import asyncio

    path = _argv_file(world)
    deadline = time.monotonic() + (absent_for or 10.0)
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return json.loads(path.read_text())
        await asyncio.sleep(0.05)
    return None


async def _wait_child_launch(world, child: str) -> list[str] | None:
    """The argv of the process started for ``child``, whoever else launched in this test.

    Every launch in a test writes the same ``reply.argv``, so what a reader there sees is whichever
    launch wrote last — the owner's own process launches here too, at its default level. This reads
    the launch the worker's own thread started, which no other launch can overwrite.
    """
    import asyncio

    path = _launches_file(world)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if path.exists():
            for line in path.read_text().splitlines():
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:  # a line still being written
                    continue
                if record.get("thread") == child:
                    return record["argv"]
        await asyncio.sleep(0.05)
    return None


async def _exit_process(world, child: str) -> None:
    """End the worker's Claude Code process once its first turn is over, as an idle close would, and forget the argv.

    This drops the live entry itself, so nothing would close a turn still open here, and a follow-up
    would stay queued behind it.
    """
    from subagents.cc_runtime_state import _LIVE

    assert await _wait(lambda: _answers(child) == 1 and _all_done()), "the worker's first turn never finished"
    for thread_id in _LIVE.ids():
        live = _LIVE.pop(thread_id, None)
        terminate = getattr(getattr(live, "session", None), "terminate", None)
        if terminate is not None:
            await terminate()
    _argv_file(world).unlink()
    _launches_file(world).unlink(missing_ok=True)  # so only launches after this point are seen


async def _follow_up(child: str) -> str:
    from tools.delegate_send import DelegateSendTool

    return await DelegateSendTool().execute(thread_id=child, message="and again", _thread_id=OWNER)


def _answers(thread_id: str) -> int:
    from infra.database import get_db

    return get_db().execute(
        "SELECT COUNT(*) FROM messages WHERE thread_id=? AND role='assistant'", (thread_id,)).fetchone()[0]


def _all_done() -> bool:
    """No input is queued, no turn is open and no process still has a turn's end to deliver."""
    from infra.database import get_db
    from subagents.cc_runtime_state import _LIVE

    db = get_db()
    if db.execute("SELECT 1 FROM messages WHERE delivery_state='queued' LIMIT 1").fetchone():
        return False
    if db.execute("SELECT 1 FROM active_turns WHERE status IN ('running','waiting_retry') LIMIT 1").fetchone():
        return False
    sessions = [live.session for live in map(_LIVE.get, _LIVE.ids()) if live is not None]
    ends = [task for session in sessions for task in (session._terminal_event, session._terminal_driver)]
    return all(task is None or task.done() for task in ends)


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["low", "xhigh"])
async def test_a_follow_up_after_the_process_exited_starts_it_at_the_saved_level(world, level):
    child = json.loads(await _task(effort=level))["thread_id"]
    assert await _wait_argv(world)
    await _exit_process(world, child)

    assert not (await _follow_up(child)).startswith("Error")
    argv = await _wait_child_launch(world, child)
    assert argv is not None, "the follow-up started no process for this worker"
    assert argv[argv.index("--effort") + 1] == level


@pytest.mark.asyncio
async def test_a_follow_up_to_a_worker_with_no_level_starts_its_process_as_today(world):
    """Today a worker's first launch has no --effort and its resumed launch gets the default (high)."""
    child = json.loads(await _task())["thread_id"]
    first = await _wait_argv(world)
    assert "--effort" not in first
    await _exit_process(world, child)

    assert not (await _follow_up(child)).startswith("Error")
    argv = await _wait_child_launch(world, child)
    assert argv is not None, "the follow-up started no process for this worker"
    assert argv[argv.index("--effort") + 1] == "high"


@pytest.mark.asyncio
async def test_a_follow_up_while_the_process_is_alive_reuses_it_and_starts_no_second_one(world):
    from subagents.cc_runtime_state import _LIVE

    child = json.loads(await _task(effort="low"))["thread_id"]
    assert await _wait_argv(world)
    live = _LIVE.get(child)
    assert live is not None, "the worker's process is not live"
    _argv_file(world).unlink()  # the fake rewrites it on every launch

    assert not (await _follow_up(child)).startswith("Error")
    # Each answer also wakes the owner. Ending while an input is still being written would kill the
    # process mid-write, so wait until both chats are done.
    assert await _wait(lambda: _answers(child) == 2 and _all_done()), "the follow-up never finished"
    assert _LIVE.get(child) is live


# ---- a local-model worker ---------------------------------------------------------------------------


@pytest.fixture
def native_parent(deleg_db, monkeypatch):
    from llm.model_status import get_model_status_rows

    shape = {"type": "effort_levels", "values": ["low", "medium", "xhigh"], "default": "low"}
    deleg_db.execute("UPDATE models SET metadata_json=? WHERE id='omlx@local/qwen'",
                     (json.dumps({"reasoning_shape": shape}),))
    deleg_db.execute("INSERT INTO threads (id,user_id,model,title,created_at,updated_at) "
                     "VALUES ('np','u-test','claude-code/opus','Parent','t','t')")
    deleg_db.commit()
    assert next(r for r in get_model_status_rows() if r["id"] == "omlx@local/qwen")["capabilities"]["reasoning_config"]
    sent: list[dict] = []

    async def _send(thread_id, _row, task, **kwargs):
        sent.append({"thread_id": thread_id, **kwargs})
        return type("Sent", (), {"driver": "turn_engine", "duplicate": False})()

    monkeypatch.setattr("tools.delegate_task.send_thread_input", _send)  # the model turn itself is not run

    from llm import model_status

    def _ready(real):  # no local server runs here: only the row's status is set, its shape stays the catalog's
        def rows(*args, **kwargs):
            return [{**r, "status": "ready", "status_reason": None} if r["id"] == "omlx@local/qwen" else r
                    for r in real(*args, **kwargs)]
        return rows

    monkeypatch.setattr(model_status, "scoped_status_rows", _ready(model_status.scoped_status_rows))
    monkeypatch.setattr(model_status, "get_model_status_rows", _ready(model_status.get_model_status_rows))
    return deleg_db, sent


async def _native_task(**kwargs) -> str:
    from tools.delegate_task import DelegateTaskTool

    return await DelegateTaskTool().execute(task="do it", model="omlx@local/qwen", _thread_id="np", **kwargs)


@pytest.mark.asyncio
async def test_delegate_task_on_a_local_row_saves_a_listed_level_and_hands_it_to_the_first_turn(native_parent):
    db, sent = native_parent
    receipt = json.loads(await _native_task(effort="xhigh"))

    assert receipt["effort"] == "xhigh"
    row = db.execute("SELECT reasoning_effort, spawned_by FROM threads WHERE id=?", (receipt["thread_id"],)).fetchone()
    assert (row["reasoning_effort"], row["spawned_by"]) == ("xhigh", "np")
    assert sent[0]["reasoning_effort"] == "xhigh"


@pytest.mark.asyncio
async def test_delegate_task_on_a_local_row_refuses_an_unlisted_level_and_creates_no_thread(native_parent):
    db, sent = native_parent
    refusal = await _native_task(effort="high")

    assert refusal == (
        "Error: effort 'high' is not a level omlx@local/qwen takes. It takes: low, medium, xhigh. "
        "Nothing was started. Send it again with one of these, or leave effort out to run at its usual level."
    )
    assert db.execute("SELECT COUNT(*) FROM threads WHERE spawned_by='np'").fetchone()[0] == 0
    assert sent == []


@pytest.mark.asyncio
async def test_a_local_workers_later_turn_reads_the_level_saved_on_its_thread(native_parent):
    from types import SimpleNamespace

    from infra.send_dispatch import _resolve_thread_effort

    db, _ = native_parent
    child = json.loads(await _native_task(effort="medium"))["thread_id"]
    row = db.execute("SELECT * FROM threads WHERE id=?", (child,)).fetchone()

    assert _resolve_thread_effort(None, row, SimpleNamespace(catalog_id="omlx@local/qwen")) == "medium"


# ---- a rule-started worker ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rule_started_workers_level_from_its_workflow_is_saved_on_its_thread(world):
    from automation import worker_runner
    from infra.database import get_db
    from tests.rule_worker_helpers import WORKFLOW, make_rule, request

    sidecar = world["root"] / "skills" / WORKFLOW / "corsia.yaml"
    sidecar.write_text(sidecar.read_text() + "  worker:\n    effort: low\n")
    await make_rule()
    await request()
    assert await worker_runner.drive() == 1

    saved = [r[0] for r in get_db().execute("SELECT reasoning_effort FROM threads WHERE spawned_by=?", (OWNER,))]
    assert saved == ["low"]
