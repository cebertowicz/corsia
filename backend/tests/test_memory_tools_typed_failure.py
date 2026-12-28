"""The context and memory tools say when nothing was done, whatever their first word.

Their failures here don't start with "Error", so the prefix rule read them as done
(corsia#4149): agent_import's refusals, a read that read nothing and an install where
no pick was installed or already here, a history or checkpoint read refused at a
project wall or an untrusted agent's thread, an exact checkpoint that isn't there, a
conversation or project that isn't there, lesson_report's errors, and an instruction
saved but not delivered. Each now
reports failed itself. The Harbor eval tools pass container output through, so
output that starts with "Error" is done. Answers that did the job still read done.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from delegation_fixtures import deleg_db  # noqa: F401
from infra.tool_result_errors import is_error_result, reported_failure
from tests.test_agent_import_tool import _consent, _execute, wired  # noqa: F401
from tests.test_history_reads_project_fence import (  # noqa: F401
    CALLER_ALPHA, CALLER_BETA, CORSIA_AGENT, P_ALPHA, T_ALPHA, T_BETA, T_OPEN, USER,
    _checkpoint, _checkpoints, _history, _message, _search, world,
)
from tests.test_lesson_report_adapters import report_target  # noqa: F401
from tests.test_plan_decisions import db  # noqa: F401 - wired's plan database
from tests.test_untrusted_surface_boundary import _plant
from tools.agent_import import NO_MODEL, NO_TOOLS, NOT_HERE, AgentImportTool

# benchmarks/ sits at the repository root, outside backend/ (as in test_harbor_bridge).
sys.path.append(str(Path(__file__).resolve().parents[2]))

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


# agent_import: a refusal, an unresolved model, a read that read nothing and an install
# where no pick was installed or already here are failed; the card, a read and an
# install are done. already_here means the name or the content is already taken here;
# the call can't tell which, so it stays done as before.

@pytest.mark.asyncio
async def test_agent_import_refusals_are_failed_without_the_generic_hint(wired, monkeypatch):
    monkeypatch.setattr("tools.agent_import._allowed", lambda _tid, _project: False)
    direct = await _execute()
    assert direct == f"❌ {NOT_HERE}"
    _failed(direct)
    monkeypatch.setattr("tools.delegation._current_thread_context",
                        lambda _tid: {"user_id": "user-1", "project_id": None})
    routed = await _through_registry(monkeypatch, AgentImportTool(), {})
    _failed(routed)
    assert routed == f"❌ {NOT_HERE}"


@pytest.mark.asyncio
async def test_agent_import_consent_refusals_are_failed(wired):
    declined = await _execute(consent_decision_id=_consent(wired, option_id="B"))
    assert declined.startswith("❌ ")
    _failed(declined)
    decision_id = _consent(wired)
    _done(await _execute(consent_decision_id=decision_id))
    again = await _execute(consent_decision_id=decision_id)
    assert "already used" in again
    _failed(again)
    for refusal in (await _execute(consent_decision_id=decision_id, mode="install"),
                    await _execute(consent_decision_id=decision_id, mode="install", item_ids=["nope"])):
        assert refusal.startswith("❌ ")
        _failed(refusal)


@pytest.mark.asyncio
async def test_agent_import_unresolved_model_is_failed_and_nothing_found_is_done(wired, monkeypatch):
    monkeypatch.setattr("tools.agent_import._card_facts", lambda _tid: NO_MODEL)
    unresolved = await _execute()
    assert json.loads(unresolved) == {"error": NO_MODEL}
    _failed(unresolved)
    # Nothing to bring over is an empty answer, as a read's nothing_found.
    monkeypatch.setattr("tools.agent_import._card_facts", lambda _tid: NO_TOOLS)
    _done(await _execute())


@pytest.mark.asyncio
async def test_agent_import_first_call_and_unmatched_names_stay_done(wired):
    card = await _execute()
    assert "raise the import consent decision first" in json.loads(card)["error"]
    _done(card)
    none_named = await _execute(tools=["hermes"])
    assert json.loads(none_named)["error"].startswith("none of the tools the person named were found")
    _done(none_named)


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable, result", [(True, "read_failed"), (False, "nothing_found")])
async def test_agent_import_read_that_read_nothing(wired, monkeypatch, unreadable, result):
    from onboarding import agent_import, agent_import_skills

    skipped = [{"path": "~/.claude/CLAUDE.md", "reason": "couldn't read", "unread": True}] if unreadable else []
    monkeypatch.setattr(agent_import, "read_memory",
                        lambda *_args, **_kwargs: agent_import.MemoryRead(skipped=skipped, failed=unreadable))
    monkeypatch.setattr(agent_import_skills, "skill_offers", lambda *_args, **_kwargs: [])
    out = await _execute(consent_decision_id=_consent(wired))
    assert json.loads(out)["result"] == result
    (_failed if unreadable else _done)(out)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcomes, failed", [
    (["installed"], False),
    (["installed", "failed"], False),
    (["failed"], True),
    (["already_here"], False),
    (["already_here", "failed"], False),
    (["changed"], True),
    (["name_clash"], True),
])
async def test_agent_import_install_is_failed_only_when_no_pick_is_held(wired, monkeypatch, outcomes, failed):
    from onboarding import agent_import_skills

    decision_id = _consent(wired)
    item_id = json.loads(await _execute(consent_decision_id=decision_id))["skills"][0]["item_id"]
    rows = [{"item_id": item_id, "name": "rfc-writer", "outcome": outcome} for outcome in outcomes]
    monkeypatch.setattr(agent_import_skills, "install_skills", lambda *_args, **_kwargs: rows)
    out = await _execute(consent_decision_id=decision_id, mode="install", item_ids=[item_id])
    assert json.loads(out)["installed"] == outcomes.count("installed")
    (_failed if failed else _done)(out)


@pytest.mark.asyncio
async def test_agent_import_install_after_the_other_tools_are_gone_is_failed(wired, monkeypatch):
    decision_id = _consent(wired)
    item_id = json.loads(await _execute(consent_decision_id=decision_id))["skills"][0]["item_id"]
    monkeypatch.setattr("tools.agent_import._card_facts", lambda _tid: NO_TOOLS)
    out = await _execute(consent_decision_id=decision_id, mode="install", item_ids=[item_id])
    assert json.loads(out) == {"error": NO_TOOLS}
    _failed(out)
    _done(await _execute(consent_decision_id=decision_id))


# get_thread_history, search_history, get_checkpoints: a refused read is failed and
# its text is unchanged; a read, an empty read and a found checkpoint are done.

@pytest.mark.asyncio
async def test_history_read_across_the_project_wall_is_failed(world, monkeypatch):
    from tools.query_projects import GetThreadHistoryTool

    _message(T_BETA, 1, "beta private decision")
    refused = await _history(T_BETA, caller=CALLER_ALPHA)
    assert "outside your scope" in refused
    _failed(refused)
    _message(T_ALPHA, 1, "keep the plan")
    _done(await _history(T_ALPHA, caller=CALLER_ALPHA))
    _done(await _history(T_OPEN))
    # The registry's caller is unknown, so it fails closed; the refusal gains no hint.
    routed = await _through_registry(monkeypatch, GetThreadHistoryTool(), {"thread_id": T_BETA})
    assert "outside your scope" in routed and "beta private decision" not in routed
    _failed(routed)
    assert _HINT not in routed


@pytest.mark.asyncio
async def test_search_of_a_thread_across_the_project_wall_is_failed(world):
    _message(T_BETA, 1, "routingplan for beta")
    refused = await _search("routingplan", caller=CALLER_ALPHA, thread_id=T_BETA)
    assert "outside your scope" in refused and "routingplan for beta" not in refused
    _failed(refused)
    _done(await _search("routingplan", caller=CALLER_BETA, thread_id=T_BETA))
    _done(await _search("nothing matches this", caller=CALLER_ALPHA))


@pytest.mark.asyncio
async def test_checkpoint_reads_refused_or_missing_are_failed(world):
    from tools.query_checkpoints import GetCheckpointsTool

    cid = _checkpoint(T_BETA, narrative="We chose event routing.")
    listed = await _checkpoints(T_BETA, caller=CALLER_ALPHA)
    assert "outside your scope" in listed and "event routing" not in listed
    _failed(listed)
    missing = await GetCheckpointsTool().execute(checkpoint_id="no-such-checkpoint", _thread_id=CALLER_ALPHA, _user_id=USER)
    assert missing.endswith("(error_code=not_found)")
    _failed(missing)
    found = await GetCheckpointsTool().execute(checkpoint_id=cid, _thread_id=CALLER_BETA, _user_id=USER)
    assert "event routing" in found
    _done(found)
    _done(await _checkpoints(T_BETA, caller=CALLER_BETA))
    empty = await _checkpoints(T_ALPHA, caller=CALLER_ALPHA)
    assert empty == "No retained checkpoint generations for this thread."
    _done(empty)


@pytest.mark.asyncio
async def test_reads_of_an_untrusted_agents_thread_are_failed(deleg_db):  # noqa: F811
    from infra.thread_confinement import RESTRICTED_READ
    from tools.query_checkpoints import GetCheckpointsTool
    from tools.query_projects import GetThreadHistoryTool

    _plant(deleg_db)
    for refused in (await GetCheckpointsTool().execute(thread_id="isolated", _thread_id="sender-self"),
                    await GetThreadHistoryTool().execute("isolated", _thread_id="sender-self")):
        assert refused == RESTRICTED_READ.reason
        _failed(refused)
    _done(await GetCheckpointsTool().execute(thread_id="isolated", _thread_id="isolated"))
    _done(await GetThreadHistoryTool().execute("isolated", _thread_id="isolated"))


# conversation_set_project: a conversation or project that isn't there is failed.

@pytest.mark.asyncio
async def test_set_project_on_a_missing_conversation_or_project_is_failed(world):
    from tools.conversation_project import SetConversationProjectTool

    tool = SetConversationProjectTool()
    no_conversation = await tool.execute("no-such-thread", project_id=P_ALPHA, _thread_id=CORSIA_AGENT)
    assert no_conversation == "Conversation 'no-such-thread' not found"
    _failed(no_conversation)
    no_project = await tool.execute(T_OPEN, project_id="no-such-project", _thread_id=CORSIA_AGENT)
    assert no_project == "Project 'no-such-project' not found"
    _failed(no_project)
    _done(await tool.execute(T_OPEN, project_id=P_ALPHA, _thread_id=CORSIA_AGENT))
    _failed(await tool.execute(T_OPEN, project_id=P_ALPHA, _thread_id=CALLER_ALPHA))


# lesson_report: every error it writes is failed and carries its own next step.

@pytest.mark.asyncio
async def test_lesson_report_errors_are_failed_without_the_generic_hint(report_target, monkeypatch):  # noqa: F811
    _db, _app, tool = report_target
    for error in (await tool.execute(_thread_id="missing"), await tool.execute(_thread_id="owner", range="bad")):
        assert set(json.loads(error)) == {"error", "next"}
        _failed(error)
    _done(await tool.execute(_thread_id="owner"))
    routed = await _through_registry(monkeypatch, tool, {})
    assert "caller identity" in json.loads(routed)["error"]
    _failed(routed)
    assert _HINT not in routed


# coordination_instruction_file_create: saved but not delivered is failed.

@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_instruction_saved_but_not_delivered_is_failed(monkeypatch, delivered):
    import tools.conductor_instruction_create as instruction_create

    receipt = {"ok": delivered, "changed": False, "path": "/w/RESPONSIBILITY.md",
               "error": None if delivered else instruction_create._undelivered_error("responsibility")}

    async def installed(*_args):
        return receipt

    monkeypatch.setattr(instruction_create, "run_in_db", installed)
    out = await instruction_create.ConductorInstructionFileCreateTool().execute(
        "target", "responsibility", "absent", "# Responsibility\n", _thread_id="actor",
    )
    assert json.loads(out) == receipt
    (_done if delivered else _failed)(out)


# harbor_*: the container's output is the result, whatever its first word; a bridge
# refusal is failed.

class _Container:
    """A fake Harbor environment whose output and files start with "Error"."""

    def __init__(self, root: Path) -> None:
        self.root = root

    async def exec(self, command, **_kwargs):
        return f"Error: {command} printed this and exited 0"

    async def upload_file(self, source_path, target_path):
        target = self.root / target_path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(Path(source_path).read_bytes())

    async def download_file(self, source_path, target_path):
        Path(target_path).write_bytes((self.root / source_path.lstrip("/")).read_bytes())


class _Sink:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


class _Connection(_Sink):
    """One tool connection answered by the real bridge's handler, with no socket.

    The protected test shell may not bind a Unix socket, so the request line goes
    straight to ``HarborBridge._handle`` and its reply line comes back.
    """

    def __init__(self, bridge) -> None:
        super().__init__()
        self._bridge = bridge
        self._reply = b""

    async def drain(self) -> None:
        request = asyncio.StreamReader()
        request.feed_data(self.data)
        request.feed_eof()
        reply = _Sink()
        await self._bridge._handle(request, reply)
        self._reply = reply.data

    async def readline(self) -> bytes:
        return self._reply


@pytest.mark.asyncio
async def test_harbor_output_starting_with_error_is_done_and_a_refusal_is_failed(tmp_path, monkeypatch):
    from benchmarks.harbor.bridge import HarborBridge
    from eval.harbor_tools import _SOCKET_ENV, HarborBridgeTool

    (tmp_path / "box" / "app").mkdir(parents=True)
    (tmp_path / "box" / "app" / "log.txt").write_text("Error log line one\n")
    bridge = HarborBridge(_Container(tmp_path / "box"), tmp_path / "b.sock", tmp_path / "trace.jsonl",
                          staging_dir=tmp_path / "staging")

    async def connect(path):
        assert path == str(tmp_path / "b.sock")
        connection = _Connection(bridge)
        return connection, connection

    monkeypatch.setenv(_SOCKET_ENV, str(tmp_path / "b.sock"))
    monkeypatch.setattr("eval.harbor_tools.asyncio", SimpleNamespace(open_unix_connection=connect))
    ran = await HarborBridgeTool("exec").execute(command="make")
    read = await HarborBridgeTool("read").execute(path="/app/log.txt")
    refused = await HarborBridgeTool("read").execute(path="relative.txt")
    assert ran == "Error: make printed this and exited 0"
    _done(ran)
    assert read == "Error log line one\n"
    _done(read)
    assert refused.startswith("Error: Harbor bridge refused read:")
    assert is_error_result(refused)
