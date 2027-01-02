"""The delegation and API tools say when nothing was done, whatever their first word.

Their failures here don't start with "Error", so the prefix rule read them as done
(corsia#4149): a corsia_api call answered with an error status or a refused read,
delegate_status refused a thread outside the caller's scope, delegate_stop left a
turn running, delegate_task could not start a Claude Code worker, event_rules
refused a rule, user_presence could not be read, project_create refused or failed.
Each now reports failed itself. Their answers that did the job still read done.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cc_runtime_fixtures import _seed_parent, cc_target, child_db  # noqa: F401
from delegation_fixtures import deleg_db  # noqa: F401
from infra.tool_result_errors import is_error_result, reported_failure
from tests.test_delegate_stop import _run_turn, _stop, tree  # noqa: F401
from tests.test_history_reads_project_fence import (  # noqa: F401
    CALLER_ALPHA, T_ALPHA, T_SECRET, USER, world,
)

_HINT = "Analyze the error above"


def _failed(result: str) -> None:
    assert reported_failure(result) is True
    assert is_error_result(result)


def _done(result: str) -> None:
    assert reported_failure(result) is False
    assert not is_error_result(result)


async def _through_registry(monkeypatch, tool, params: dict) -> str:
    """One call through ``ToolRegistry.execute``; thread identity and the reply reminder are faked."""
    from tools.registry import ToolRegistry

    registry = ToolRegistry()
    registry.register(tool)

    async def _context(self):
        return {"id": "thread-CUR", "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    return await registry.execute(tool.name, params)


# corsia_api: an error status or a refused read is failed; an answered call is done.

def _api_answer(monkeypatch, answer: dict) -> None:
    import tools.corsia_api as api_tool

    async def answered(*_args):
        return answer

    async def owner(*_args):
        return "user"

    monkeypatch.setattr(api_tool, "call_application", answered)
    monkeypatch.setattr(api_tool, "run_in_db", lambda fn, *args: owner())


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, failed", [
    ({"status": 404, "error": "API request failed; check the route schema, target and current state"}, True),
    ({"status": 422, "error": "API request failed", "validation_errors": []}, True),
    ({"status": 200, "data": {"restricted": True, "restriction_reason": "only its final result"}}, True),
    ({"status": 200, "data": {"messages": [], "restricted": True, "restriction_reason": "outside"}}, True),
    ({"status": 200, "data": {"ok": True}}, False),
    ({"status": 204, "data": None}, False),
    # Only the refused-read pair marks a refusal; a payload that merely has the key is data.
    ({"status": 200, "data": {"restricted": True}}, False),
    ({"status": 200, "data": [{"restricted": True, "restriction_reason": "x"}]}, False),
])
async def test_corsia_api_verdict_follows_the_answer(monkeypatch, answer, failed):
    from tools.corsia_api import CorsiaApiTool

    _api_answer(monkeypatch, answer)
    result = await CorsiaApiTool().execute("GET", "/api/agents", _thread_id="actor")
    assert json.loads(result) == answer  # the text an agent reads is unchanged
    (_failed if failed else _done)(result)


@pytest.mark.asyncio
async def test_corsia_api_refused_read_is_failed_through_the_real_routes(deleg_db):
    """Through the real handlers: an untrusted worker's transcript read by another thread is
    failed, its spawner included; the worker reading its own, done."""
    from main import app
    from tests.test_untrusted_surface_boundary import _internal_read_routes, _plant
    from tools.corsia_api import _scope, call_application, call_failed

    _plant(deleg_db)
    verdicts: dict[tuple[str, str], bool] = {}
    for caller in ("isolated", "sender-self", "unrelated"):
        for route in _internal_read_routes(app):
            if route.path != "/api/threads/{thread_id}/messages" and "status" not in route.path:
                continue
            path = route.path.format(thread_id="isolated")
            scope, payload = _scope("GET", path, {}, None, actor=caller)
            verdicts[(caller, route.path)] = call_failed(
                await call_application(app, scope, payload, "u-test", caller))
    assert verdicts == {
        ("isolated", "/api/threads/{thread_id}/messages"): False,
        ("isolated", "/api/delegation/threads/{thread_id}/status"): False,
        ("sender-self", "/api/threads/{thread_id}/messages"): True,
        ("sender-self", "/api/delegation/threads/{thread_id}/status"): False,
        ("unrelated", "/api/threads/{thread_id}/messages"): True,
        # Status shares an untrusted worker's final result with anyone: that read is done.
        ("unrelated", "/api/delegation/threads/{thread_id}/status"): False,
    }


@pytest.fixture
def planted_with_agent(deleg_db):
    """The untrusted worker's thread, with the unrelated peer as the CORSIA agent."""
    from infra.corsia_agent import set_corsia_agent
    from tests.test_untrusted_surface_boundary import _plant

    _plant(deleg_db)
    assert set_corsia_agent("unrelated", db=deleg_db)
    return deleg_db


@pytest.mark.asyncio
async def test_corsia_api_tool_reports_the_refused_read_failed(planted_with_agent):
    """End to end: the CORSIA agent asking for an untrusted worker's transcript is refused."""
    from tools.corsia_api import CorsiaApiTool

    tool = CorsiaApiTool()
    refused = await tool.execute("GET", "/api/threads/isolated/messages", _thread_id="unrelated")
    assert json.loads(refused)["data"]["restricted"] is True
    _failed(refused)
    status = await tool.execute("GET", "/api/delegation/threads/isolated/status", _thread_id="unrelated")
    assert json.loads(status)["status"] == 200
    _done(status)


@pytest.mark.asyncio
async def test_corsia_api_failure_gets_no_generic_hint(monkeypatch):
    from tools.corsia_api import CorsiaApiTool

    _api_answer(monkeypatch, {"status": 409, "error": "API request failed"})
    result = await _through_registry(monkeypatch, CorsiaApiTool(), {"method": "GET", "path": "/api/agents"})
    _failed(result)
    assert _HINT not in result


# delegate_status: a thread outside the caller's scope is refused, and the refusal is failed.

@pytest.mark.asyncio
async def test_delegate_status_refusal_is_failed(world):
    from tools.delegation import DelegateStatusTool

    out = await DelegateStatusTool().execute(T_SECRET, messages=5, _thread_id=CALLER_ALPHA, _user_id=USER)
    assert "outside your scope" in out
    _failed(out)


@pytest.mark.asyncio
async def test_delegate_status_of_a_readable_thread_is_done(world):
    from tools.delegation import DelegateStatusTool

    out = await DelegateStatusTool().execute(T_ALPHA, messages=5, _thread_id=CALLER_ALPHA, _user_id=USER)
    assert json.loads(out)["thread_id"] == T_ALPHA
    _done(out)


# delegate_stop: failed only when a turn is left running.

def _outcomes(monkeypatch, by_thread: dict[str, str]) -> None:
    async def stop(sid, turn_id, *, plan_limit=True):
        return SimpleNamespace(outcome=by_thread.get(sid, "stopped"))

    monkeypatch.setattr("ws.stop_control.stop_turn_for_cause", stop)


@pytest.mark.asyncio
async def test_delegate_stop_with_a_turn_still_running_is_failed(tree, monkeypatch):
    _outcomes(monkeypatch, {"grand": "stale_active"})
    _run_turn(tree.db, "worker")
    _run_turn(tree.db, "grand")
    out = await _stop("parent", "worker")
    assert "worker: stopped mid-turn" in out
    assert "grand: could not stop (stop outcome: stale_active)" in out
    _failed(out)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["stopped", "already_terminal", "no_active_turn"])
async def test_delegate_stop_with_nothing_left_running_is_done(tree, monkeypatch, outcome):
    """A turn that ended before the stop reached it, or had none, leaves nothing running."""
    _outcomes(monkeypatch, {"worker": outcome})
    _run_turn(tree.db, "worker")
    out = await _stop("parent", "worker")
    _done(out)


@pytest.mark.asyncio
async def test_delegate_stop_of_an_idle_worker_is_done(tree):
    out = await _stop("parent", "worker")
    assert "worker: was idle" in out
    _done(out)


# delegate_task: a Claude Code worker that could not start is failed.

@pytest.mark.asyncio
async def test_delegate_task_missing_working_dir_is_failed(child_db, monkeypatch):
    import connections.models as cm
    from subagents import cc_runtime
    from subagents.cc_runtime_helpers import CCWorkingDirMissing
    from tools import delegate_task

    _seed_parent(child_db)
    monkeypatch.setattr(cm, "get_connection", lambda provider, db=None: {"config": {}})
    monkeypatch.setattr(delegate_task.delegation, "_resolve_cc_target", lambda _m: cc_target("sonnet"))
    monkeypatch.setattr(cc_runtime, "spawn", AsyncMock(side_effect=CCWorkingDirMissing("/gone", "proj-x")))

    refused = await delegate_task._spawn_claude_code_child(
        parent_thread_id="parent", task="review", title=None, model_id="claude-code/sonnet",
    )
    assert refused.startswith("Cannot delegate to Claude Code: ")
    _failed(refused)


@pytest.mark.asyncio
async def test_delegate_task_passes_the_typed_refusal_on(monkeypatch):
    """_spawn hands the worker's refusal back as it came, so delegate_task reports it failed."""
    from infra.tool_result_errors import ToolResultText
    from tools import delegate_task

    refusal = ToolResultText("Cannot delegate to Claude Code: gone", failed=True)
    monkeypatch.setattr(delegate_task, "_spawn_claude_code_child", AsyncMock(return_value=refusal))
    monkeypatch.setattr(delegate_task, "eligible_delegation_model", lambda model, **_: (model, None))
    monkeypatch.setattr(delegate_task, "run_in_db", AsyncMock(side_effect=lambda fn, *a, **k: fn(*a, **k)))
    monkeypatch.setattr(delegate_task.delegation, "_is_cc_model", lambda _m: True)
    started = await delegate_task._spawn("parent", {}, "task", {"model": "claude-code/sonnet"})
    assert started == "Cannot delegate to Claude Code: gone"
    _failed(started)


# event_rules: a refused rule is failed; an answered operation is done.

def _rules(monkeypatch, run) -> None:
    import tools.event_rules as er

    monkeypatch.setattr(er, "_context", lambda kwargs: ("owner", {"project_id": None}))
    monkeypatch.setattr(er, "run_in_db", AsyncMock(side_effect=lambda fn, *a, **k: fn(*a, **k)))
    monkeypatch.setattr(er, "_run", run)


@pytest.mark.asyncio
async def test_event_rules_refusal_is_failed(monkeypatch):
    from events.rule_actions import RuleRefused
    from tools.event_rules import EventRulesTool

    def refuse(*_args):
        raise RuleRefused("to is self, registered_owner or thread:<agent id>")

    _rules(monkeypatch, refuse)
    out = await EventRulesTool().execute(operation="create")
    assert out == "Refused: to is self, registered_owner or thread:<agent id>"
    _failed(out)


@pytest.mark.asyncio
async def test_event_rules_refusal_reads_the_same_through_the_registry(monkeypatch):
    from events.rule_actions import RuleRefused
    from tools.event_rules import EventRulesTool

    def refuse(*_args):
        raise RuleRefused("connector and event_type are required")

    _rules(monkeypatch, refuse)
    out = await _through_registry(monkeypatch, EventRulesTool(), {"operation": "create"})
    _failed(out)
    assert out == "Refused: connector and event_type are required"


@pytest.mark.asyncio
async def test_event_rules_answer_is_done(monkeypatch):
    from tools.event_rules import EventRulesTool

    _rules(monkeypatch, lambda *_args: {"rules": [], "rule_sets": []})
    out = await EventRulesTool().execute(operation="list")
    assert json.loads(out) == {"rules": [], "rule_sets": []}
    _done(out)


# user_presence: an unreadable presence is failed, and its own next step stands alone.

@pytest.mark.asyncio
async def test_user_presence_unreadable_is_failed_without_the_generic_hint(monkeypatch):
    import infra.presence_view
    from tools.user_presence import UserPresenceTool

    def _boom(*_args, **_kwargs):
        raise RuntimeError("locked")

    monkeypatch.setattr(infra.presence_view, "user_presence_payload", _boom)
    direct = await UserPresenceTool().execute(_thread_id="any")
    _failed(direct)
    routed = await _through_registry(monkeypatch, UserPresenceTool(), {})
    _failed(routed)
    assert routed.startswith("User presence could not be read just now (")
    assert routed.endswith("call user_presence again, or treat presence as unknown.")
    assert _HINT not in routed


@pytest.mark.asyncio
async def test_user_presence_without_a_caller_is_failed():
    from tools.user_presence import UserPresenceTool

    _failed(await UserPresenceTool().execute())


@pytest.mark.asyncio
async def test_user_presence_read_is_done(monkeypatch):
    import infra.presence_view
    from tools.user_presence import UserPresenceTool

    monkeypatch.setattr(infra.presence_view, "user_presence_payload",
                        lambda *_args, **_kwargs: {"present": False})
    out = await _through_registry(monkeypatch, UserPresenceTool(), {})
    assert json.loads(out) == {"present": False}
    _done(out)


# project_create: every refusal or failure is failed; a created project is done.

class _Kept:
    def __init__(self, conn):
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        pass


@pytest.fixture
def project_db(monkeypatch):
    import infra.database
    from infra.project_policy_schema import PROJECT_INFERENCE_POLICY_TABLE_SQL

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE projects (id TEXT, name TEXT)")
    conn.execute("CREATE TABLE threads (id TEXT, user_id TEXT, model TEXT, project_id TEXT, local_only INTEGER DEFAULT 0)")
    conn.execute(PROJECT_INFERENCE_POLICY_TABLE_SQL)
    conn.execute("INSERT INTO projects VALUES ('aaaaaaaa', 'taken')")
    conn.execute("INSERT INTO threads (id, user_id, model) VALUES ('caller', 'u', 'claude-code/sonnet')")
    conn.commit()
    monkeypatch.setattr(infra.database, "get_db", lambda: _Kept(conn))
    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model", lambda selector: (selector, None))
    # This hand-built schema has no project records; test_project_setup_fence covers the check on a real one.
    monkeypatch.setattr("tools.project_fence.setup_refusal", lambda *_args, **_kwargs: None)
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize("params, words", [
    ({"name": "fresh", "status": "bogus"}, "Invalid status 'bogus'"),
    ({"name": "taken", "_thread_id": "caller"}, "Project 'taken' already exists"),
    ({"name": "fresh"}, "no calling thread was provided"),
    ({"name": "fresh", "_thread_id": "ghost"}, "Calling thread not found: ghost"),
])
async def test_project_create_refusals_are_failed(project_db, params, words):
    from tools.projects import CreateProjectTool

    out = await CreateProjectTool().execute(**params)
    assert out.startswith("❌") and words in out
    _failed(out)


@pytest.mark.asyncio
async def test_project_create_unbindable_model_is_failed(project_db, monkeypatch):
    from tools.projects import CreateProjectTool

    monkeypatch.setattr("llm.delegation_model.eligible_delegation_model",
                        lambda selector: (None, "It is not loaded."))
    out = await CreateProjectTool().execute(name="fresh", _thread_id="caller")
    assert out.startswith("❌ The project's conductor runs on your current model")
    _failed(out)


@pytest.mark.asyncio
async def test_project_create_failure_is_failed(project_db, monkeypatch):
    import api.project_scaffolding
    from tools.projects import CreateProjectTool

    def broken(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(api.project_scaffolding, "initialize_project", broken)
    out = await CreateProjectTool().execute(name="fresh", _thread_id="caller")
    assert out == "❌ Failed to create project: disk full"
    _failed(out)


@pytest.mark.asyncio
async def test_project_create_repository_refusal_is_failed(project_db, monkeypatch, tmp_path):
    import tools.projects as projects

    monkeypatch.setattr(projects, "repo_config_refusal", lambda path: "That repository runs code on open.")
    out = await projects.CreateProjectTool().execute(name="fresh", repo_path=str(tmp_path))
    assert out == "❌ That repository runs code on open."
    _failed(out)


@pytest.mark.usefixtures("signed_in_defaults")  # the conductor's model needs a signed-in Default
def test_project_create_that_creates_the_project_is_done(monkeypatch, isolated_db, tmp_path):
    import llm.delegation_model as delegation_model
    from api import project_scaffolding
    from infra import accounts
    from infra.database import get_db
    from infra.platform_paths import WorkspaceSelection
    from tools.projects import CreateProjectTool

    workspace = tmp_path / "workspace"
    monkeypatch.setattr(project_scaffolding.config, "WORKSPACE", workspace)
    monkeypatch.setattr(
        project_scaffolding.config, "WORKSPACE_SELECTION",
        WorkspaceSelection(workspace_id="w", root=workspace, name="W"),
    )
    monkeypatch.setattr(project_scaffolding, "sync_bootload_documents", lambda *a, **k: None)
    monkeypatch.setattr(delegation_model, "eligible_delegation_model", lambda selector: (selector, None))
    accounts.create_user("owner", "long-enough-password")
    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,created_at,updated_at)"
            " VALUES ('thread-CUR','owner','Caller','claude-code/sonnet','t','t')"
        )
        db.commit()
    finally:
        db.close()

    out = asyncio.run(_through_registry(monkeypatch, CreateProjectTool(), {"name": "Made"}))
    assert json.loads(out)["conductor_model"] == "claude-code/sonnet"
    _done(out)
    assert _HINT not in out
