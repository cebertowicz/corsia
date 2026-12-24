"""The shell says whether it failed; its output's first word does not.

Each test runs the real ``BashTool.execute`` path with a stubbed process in a
disposable working directory, then reads the verdict the way a consumer does.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from core.turn_core import TurnIdentity
from infra.tool_result_errors import is_error_result
from tools import shell as shell_module
from tools.shell import BashTool

_TURN = TurnIdentity("shell-typed-turn", 1)
_ERROR_LINE = "Error: connection refused at 10:02"


class _Process:
    pid = 999_995
    returncode = 0

    def __init__(self, value: str) -> None:
        self._value = value

    async def communicate(self):
        return self._value.encode(), b""

    async def wait(self):
        return self.returncode


def _stub_process(monkeypatch, output: str) -> None:
    from host_access import processes
    from tests.shell_platform_helpers import use_mac_shell

    async def spawn(*_args, **_kwargs):
        return _Process(output)

    monkeypatch.setattr(shell_module.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(processes, "_process_creation_fingerprint", lambda _pid: "fp")
    use_mac_shell(monkeypatch)
    monkeypatch.setattr(shell_module, "is_safehouse_available", lambda: True)
    monkeypatch.setattr(shell_module, "safehouse_version_error", lambda: None)
    monkeypatch.setattr(shell_module, "list_registered_repo_policies", lambda: [])
    monkeypatch.setattr(shell_module, "is_path_allowed", lambda *_a, **_k: True)
    monkeypatch.setattr(shell_module, "execution_envelope_profile", lambda *_a, **_k: "")
    monkeypatch.setattr(
        shell_module, "safehouse_argv",
        lambda command, *_a, **_k: ["safehouse", "--", "bash", "-c", command],
    )


async def _run(tmp_path, command: str = "grep -h '^Error' app.log") -> str:
    return await BashTool(working_dir=str(tmp_path)).execute(
        command, _thread_id="shell-typed", _host_access_turn_identity=_TURN,
    )


@pytest.mark.asyncio
async def test_command_output_starting_with_error_is_not_a_failed_call(monkeypatch, tmp_path):
    _stub_process(monkeypatch, _ERROR_LINE)

    result = await _run(tmp_path)

    assert result == _ERROR_LINE
    assert is_error_result(result) is False


@pytest.mark.asyncio
async def test_a_shell_refusal_is_still_a_failed_call(monkeypatch, tmp_path):
    from tests.shell_platform_helpers import use_mac_shell
    from tools import host_access_gate

    async def no_permit(**_kwargs):
        return None

    monkeypatch.setattr(host_access_gate, "consume_current_action_permit", no_permit)
    use_mac_shell(monkeypatch)
    monkeypatch.setattr(shell_module, "is_safehouse_available", lambda: True)
    monkeypatch.setattr(
        shell_module, "safehouse_version_error",
        lambda: "Agent Safehouse 0.11.1 or newer is required (found 0.9.0).",
    )
    monkeypatch.setattr(shell_module, "list_registered_repo_policies", lambda: [])

    result = await _run(tmp_path, "printf ok")

    assert result.startswith("Error: Agent Safehouse")
    assert is_error_result(result) is True


@pytest.mark.asyncio
async def test_the_exception_path_is_still_a_failed_call(monkeypatch, tmp_path):
    _stub_process(monkeypatch, "unused")

    async def broken(*_args, **_kwargs):
        raise RuntimeError("spawn broke")

    monkeypatch.setattr(shell_module, "spawn_command", broken)

    result = await _run(tmp_path)

    assert result == "Error executing command: spawn broke"
    assert is_error_result(result) is True


@pytest.mark.asyncio
async def test_the_verdict_survives_the_registry_boundary_rebuilds(monkeypatch, tmp_path):
    """Credential redaction and the reply reminder rebuild the text; the flag rides along."""
    from tools import post_update_reminder
    from tools.result_sanitizer import sanitize_result

    _stub_process(monkeypatch, _ERROR_LINE + "\ntoken=ghp_" + "a" * 36)
    result = await _run(tmp_path)

    redacted = sanitize_result(result)
    assert "ghp_" + "a" * 36 not in redacted
    assert is_error_result(redacted) is False

    async def wants(*_args, **_kwargs):
        return True

    monkeypatch.setattr(post_update_reminder, "run_in_db", wants)
    reminded = await post_update_reminder.with_reply_reminder(
        redacted, tool_name="bash", thread_id="shell-typed", turn_id="typed-reminder-turn",
    )
    assert reminded.endswith(post_update_reminder.REMINDER)
    assert is_error_result(reminded) is False


def test_codex_reply_reads_the_flag_behind_a_bridge_projection():
    """The Codex reply reads the tool's own verdict, not its projected text's first word."""
    from infra.tool_result_errors import ToolResultText
    from subagents.codex_dynamic_tools import dynamic_tool_response
    from subagents.harness_tool_publication import ProjectedMediaResult
    from tools.recorded_call import CompletedToolCall

    completion = CompletedToolCall(
        name="bash", result=ToolResultText(_ERROR_LINE, failed=False), arguments={},
    )
    projected = ProjectedMediaResult(_ERROR_LINE + "\n[notice]", None, completion)

    assert dynamic_tool_response(projected)["success"] is True
    # An unmigrated tool keeps today's rule on the text it projected.
    plain = ProjectedMediaResult(
        "Error: no such page", None,
        CompletedToolCall(name="browser_open", result="Error: no such page", arguments={}),
    )
    assert dynamic_tool_response(plain)["success"] is False


# --- persistence: the stored row for a shell call ---------------------------

THREAD, STEP, CALL = "shell-typed-thread", "shell-typed-step", "shell-typed-call"


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "failed", "hinted"), [
    (_ERROR_LINE, False, False),
    ("Error: refused by policy", True, True),
    ("Refused by policy", True, False),
])
async def test_the_verdict_survives_the_registry_s_own_return(isolated_db, text, failed, hinted):
    """The tool's verdict rides along, and the registry's hint follows only a failure that starts with "Error"."""
    from infra import state
    from infra.database import get_db
    from infra.tool_result_errors import ToolResultText, reported_failure
    from tools.base import Tool
    from tools.registry import ToolRegistry

    class _Typed(Tool):
        name = "typed_probe"
        description = "Return one typed result."
        parameters = {"type": "object", "properties": {}, "additionalProperties": False}

        async def execute(self, **_kwargs):
            return ToolResultText(text, failed=failed)

    db = get_db()
    db.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
        (THREAD, "fixture-user", "test/model", "t", "t"),
    )
    db.commit()
    db.close()
    registry = ToolRegistry()
    registry.register(_Typed())
    bound = state._current_thread_id.set(THREAD)
    try:
        result = await registry.execute("typed_probe", {})
    finally:
        state._current_thread_id.reset(bound)

    assert result.startswith(text)
    assert result.endswith("try a different approach.]") is hinted
    assert reported_failure(result) is failed
    assert is_error_result(result) is failed


@pytest.fixture
def native_bash(isolated_db, monkeypatch):
    """One running native Turn whose Step declares one ``bash`` call."""
    from core import step_handler
    from infra import database
    from infra.queries import insert_message

    arguments = {"command": "grep -h '^Error' app.log"}
    with database.write_transaction(None, scope="seed_shell_typed_failure_test") as db:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,created_at,updated_at) "
            f"VALUES ('{THREAD}','fixture-user','t','test/model','t','t')",
        )
        db.execute(
            "INSERT INTO active_turns "
            "(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
            f"VALUES ('{_TURN.turn_id}','{THREAD}',0,'test/model','running','t','fixture-boot')",
        )
        insert_message(THREAD, "user", "find errors", {"turn_id": _TURN.turn_id}, db=db)
        insert_message(THREAD, "assistant", "", {"turn_id": _TURN.turn_id, "llm_tool_calls": [{
            "id": CALL, "type": "function",
            "function": {"name": "bash", "arguments": json.dumps(arguments)},
        }]}, msg_id=STEP, db=db)

    async def broadcast(_frame):
        return None

    async def run_job(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(step_handler, "run_in_db", run_job)
    handler = step_handler.StepHandler(THREAD, {"model": "test/model"}, broadcast, _TURN.turn_id)
    handler.bind_turn_identity(_TURN)
    handler.tool_step_id = STEP
    handler.tool_calls = [{
        "id": CALL, "name": "bash", "args": json.dumps(arguments), "result": None,
    }]
    return handler


def _stored_tool_metadata() -> dict:
    from infra import database

    db = database.get_db()
    try:
        [row] = db.execute(
            "SELECT metadata FROM messages WHERE thread_id=? AND role='tool'", (THREAD,),
        ).fetchall()
    finally:
        db.close()
    return json.loads(row["metadata"])


def test_the_stored_row_for_error_shaped_output_is_not_an_error(native_bash, monkeypatch, tmp_path):
    _stub_process(monkeypatch, _ERROR_LINE)
    result = asyncio.run(_run(tmp_path))

    portable = asyncio.run(native_bash.handle("tool_complete", {
        "id": CALL, "name": "bash", "result": result,
    }))

    assert _stored_tool_metadata().get("is_error") is not True
    assert portable.is_error is False
    assert native_bash.tool_calls[0]["outcome"] == "done"


# --- display: the row read back on reload and on the harness path -----------

_ARGS = {"command": "grep -h '^Error' app.log"}
_REFUSAL = "Error: Agent Safehouse 0.11.1 or newer is required (found 0.9.0)."


def _stored_tool_row() -> tuple[str, dict]:
    from infra import database

    db = database.get_db()
    try:
        [row] = db.execute(
            "SELECT content,metadata FROM messages WHERE thread_id=? AND role='tool'", (THREAD,),
        ).fetchall()
    finally:
        db.close()
    return row["content"], json.loads(row["metadata"])


def _reload_outcome() -> str | None:
    """Project the stored row the way a reloaded chat does."""
    from tools.tool_display import settled_display_call

    content, metadata = _stored_tool_row()
    return settled_display_call({"name": "bash", "args": dict(_ARGS)}, content, metadata).get("outcome")


def _harness_outcome(content: str) -> str | None:
    """Persist through the harness bridge and project its bound result, as a CC/Codex row does."""
    from subagents.harness_tool_bridge import _persist_delivery
    from tools.tool_display import SettledResult, project_tool_display

    delivery = _persist_delivery(
        thread_id=THREAD, turn_identity=_TURN, invocation_id="shell-typed-invocation",
        provider_tool_call_id=CALL, assistant_step_id=STEP, name="bash",
        arguments=dict(_ARGS), content=content,
    )
    return project_tool_display("bash", _ARGS, SettledResult.from_result(delivery)).outcome


def _native_complete(handler, result: str) -> None:
    asyncio.run(handler.handle("tool_complete", {"id": CALL, "name": "bash", "result": result}))


def test_error_shaped_output_reads_done_on_reload(native_bash, monkeypatch, tmp_path):
    _stub_process(monkeypatch, _ERROR_LINE)
    _native_complete(native_bash, asyncio.run(_run(tmp_path)))

    assert _reload_outcome() == "done"
    metadata = _stored_tool_row()[1]
    assert metadata["is_error_from_tool"] is True and "is_error" not in metadata


def test_error_shaped_output_reads_done_on_the_harness_path(native_bash):
    from infra.tool_result_errors import ToolResultText

    assert _harness_outcome(ToolResultText(_ERROR_LINE, failed=False)) == "done"
    # A later read of the stored row, as a reload or a replayed bind sees it.
    assert _reload_outcome() == "done"


def test_a_shell_refusal_reads_failed_on_reload_and_the_harness_path(native_bash):
    from infra.tool_result_errors import ToolResultText

    assert _harness_outcome(ToolResultText(_REFUSAL, failed=True)) == "failed"
    assert _reload_outcome() == "failed"
    metadata = _stored_tool_row()[1]
    assert metadata["is_error"] is True and metadata["is_error_from_tool"] is True


def test_an_untyped_error_row_still_reads_failed_and_stores_no_marker(native_bash):
    assert _harness_outcome("Error: no such page") == "failed"
    assert _reload_outcome() == "failed"
    assert "is_error_from_tool" not in _stored_tool_row()[1]
