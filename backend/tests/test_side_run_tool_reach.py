"""What a comment side run's tools can reach: every catalog tool sorted open or closed, the scope of the
open ones, the shell's protected guard, and the account reads' own checks under the agent's thread."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from doc_feedback_helpers import feedback_nodes
from doceditor import page_claims
from infra.database import get_db
from page_claim_helpers import side_run_page

# Every catalog tool a side run can't call. Adding a tool to the catalog fails this test until it is sorted.
CLOSED = frozenset({
    # Writes other than the page, and the record of the agent's own work.
    "write_file", "artifact_register", "artifact_update", "artifact_reconcile", "artifact_relocate",
    "artifact_rehome", "artifact_release", "promote_artifact", "draft_withdraw", "workspace_commit",
    "worktree_create", "write_knowledge", "continuity_edit", "skill_library", "agent_import",
    "coordination_instruction_file_create", "coordination_instruction_file_replace", "agent_roster_update",
    "project_create", "project_repo_register", "conversation_set_project", "project_discovery_list",
    "measure_key", "measure_sync", "event_rules", "attention_rank", "bulletin_disposition",
    "automation_schedule", "automation_cancel", "keep_file", "approval_record",
    # Starting, stopping or changing workers.
    "delegate_task", "delegate_create_thread", "delegate_stop", "delegate_set_model",
    # Plan writes the scope can't narrow to a follow-up on the page's task.
    "plan_ensure", "plan_decision",
    # Acting on the person, or on what the main run may be using.
    "post_update", "document_open", "doc_feedback_send", "doc_review_request", "request_checkpoint",
    "restart_resume", "request_host_access", "release_host_access", "github_agent_account",
    "managed_process_stop", "process_signal",
    "browser_open", "browser_close", "browser_click", "browser_eval", "browser_fill", "browser_input",
    "browser_person_step", "browser_run_steps", "browser_screenshot", "browser_snapshot", "browser_upload",
    "browser_wait",
    # Sends, drafts, uploads and connecting accounts.
    "email_send", "email_draft", "calendar_draft_invite", "calendar_send_invite", "messages_send",
    "messages_draft", "microsoft_mail_send", "microsoft_mail_draft", "microsoft_calendar_create",
    "microsoft_calendar_draft", "microsoft_calendar_update", "microsoft_files_upload",
    "google_connect", "microsoft_connect", "messages_connect", "mail_host_connect",
    # Reads and writes in one tool, with nothing that says which a call is before it runs.
    "google_workspace",
    # The wrapper: only the side run's own tools are unwrapped from it.
    "tool_call",
})
ACCOUNT_READS = frozenset({
    "email_read", "email_search", "calendar_list", "messages_chats", "messages_read", "messages_search",
    "microsoft_mail_read", "microsoft_mail_search", "microsoft_calendar_list", "microsoft_files_list",
    "microsoft_files_read", "google_status", "microsoft_status", "corsia_api",
})


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(page_claims, "start_side_run", calls.append)
    return calls


class Reached:
    """A registry that records each call that reached it, and answers ``ran``."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, name, arguments, **_run):
        self.calls.append((name, arguments))
        return "ran"


def _setup():
    db = get_db()
    try:
        _artifact, _root, page, fork_id = side_run_page(db)
        (busy,) = [str(node["id"]) for node in feedback_nodes(db, "owner") if str(node["id"]) != page]
        return page, busy, fork_id
    finally:
        db.close()


def _call(registry, fork_id: str, name: str, arguments: dict) -> str:
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_tools import execute_fork_tool

    request = SimpleNamespace(fork_id=fork_id, thread_id="owner", working_dir="/workspace", turn_identity=None,
                              target=SimpleNamespace(catalog_id="cloud/model"))
    return asyncio.run(execute_fork_tool(COMMENT_SIDE_RUN_KIND, request, registry, asyncio.Event(), name, arguments))


def test_every_catalog_tool_is_sorted_open_or_closed_for_side_runs():
    from core.comment_side_run_kind import SIDE_RUN_TOOL_ALLOWLIST
    from tools.catalog_entries import TOOL_CATALOG

    catalog = set(TOOL_CATALOG)
    assert SIDE_RUN_TOOL_ALLOWLIST <= catalog
    assert not SIDE_RUN_TOOL_ALLOWLIST & CLOSED
    assert sorted(catalog - SIDE_RUN_TOOL_ALLOWLIST - CLOSED) == []
    assert sorted(CLOSED - catalog) == []
    assert ACCOUNT_READS <= SIDE_RUN_TOOL_ALLOWLIST


def test_the_shell_messaging_and_any_task_s_read_reach_their_tools_and_other_writes_never_do(isolated_db, started):
    page, busy, fork_id = _setup()
    registry = Reached()
    reached = (
        ("bash", {"command": "git log -1"}),
        ("delegate_send", {"thread_id": "other", "message": "What does the page's figure count?"}),
        ("plan_read", {"node_id": busy}),
        ("email_search", {"query": "invoice"}),
        ("email_read", {"message_id": "m1"}),
        ("corsia_api", {"method": "GET", "path": "/api/threads"}),
    )
    for name, arguments in reached:
        assert _call(registry, fork_id, name, arguments) == "ran"
    assert [name for name, _ in registry.calls] == [name for name, _ in reached]

    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    registry.calls.clear()
    for name, arguments in (
            ("delegate_task", {"task": "x"}), ("delegate_create_thread", {"name": "x"}),
            ("write_file", {"path": "shared/elsewhere.md", "content": "x"}),
            ("plan_update", {"operation": "close_node", "params": {"node_id": busy}}),
            ("email_send", {"draft_id": "d"}), ("google_workspace", {"args": ["gmail", "users", "messages", "list"]}),
            ("corsia_api", {"method": "POST", "path": "/api/threads"}),
            ("email_read", {"message_id": "m1", "save_attachments": True})):
        result = _call(registry, fork_id, name, arguments)
        assert result.startswith("A side run ") or result == COMMENT_SIDE_RUN_KIND.tool_refusal, (name, result)
    assert registry.calls == []


def _required(tool) -> dict:
    """The smallest arguments the tool's own schema accepts."""
    schema = tool.parameters
    values = {"string": "x", "integer": 1, "boolean": False, "number": 1, "object": {}, "array": []}
    arguments = {}
    for key in schema.get("required", ()):
        kind = schema["properties"][key].get("type", "string")
        arguments[key] = values[kind if isinstance(kind, str) else kind[0]]
    if tool.name == "corsia_api":
        arguments["method"] = "GET"
    return arguments


def _account_read_tools():
    from tools.calendar_list import CalendarListTool
    from tools.corsia_api import CorsiaApiTool
    from tools.email_read import EmailReadTool, EmailSearchTool
    from tools.google_account import GoogleStatusTool
    from tools.messages_tools import MessagesChatsTool, MessagesReadTool, MessagesSearchTool
    from tools.microsoft_account import MicrosoftStatusTool
    from tools.microsoft_actions import (
        MicrosoftCalendarListTool,
        MicrosoftFilesListTool,
        MicrosoftFilesReadTool,
        MicrosoftMailReadTool,
        MicrosoftMailSearchTool,
    )

    return [tool_type() for tool_type in (
        EmailReadTool, EmailSearchTool, CalendarListTool, MessagesChatsTool, MessagesReadTool, MessagesSearchTool,
        MicrosoftMailReadTool, MicrosoftMailSearchTool, MicrosoftCalendarListTool, MicrosoftFilesListTool,
        MicrosoftFilesReadTool, GoogleStatusTool, MicrosoftStatusTool, CorsiaApiTool)]


def test_each_account_read_runs_as_the_agent_s_own_thread(isolated_db, started, monkeypatch):
    """Each account tool's own check reads ``_thread_id``; a side run's call carries the agent's thread, the
    identity the main run's call carries."""
    from tools.registry import ToolRegistry

    _page, _busy, fork_id = _setup()
    seen: dict[str, object] = {}
    registry = ToolRegistry()
    tools = _account_read_tools()
    assert {tool.name for tool in tools} == ACCOUNT_READS
    for tool in tools:
        async def execute(_name=tool.name, **kwargs):
            seen[_name] = kwargs.get("_thread_id")
            return "ran"

        monkeypatch.setattr(tool, "execute", execute)
        registry.register(tool)
    for tool in tools:
        assert _call(registry, fork_id, tool.name, _required(tool)) == "ran", tool.name
    assert seen == dict.fromkeys(ACCOUNT_READS, "owner")


def test_an_account_read_s_own_account_check_refuses_the_side_run_as_it_does_the_agent(isolated_db, started,
                                                                                        monkeypatch):
    from connections import mail_accounts
    from tools import email_read
    from tools.registry import ToolRegistry

    _page, _busy, fork_id = _setup()
    asked: list[object] = []

    def resolve(selector, thread_id, **kwargs):
        asked.append(thread_id)
        return mail_accounts.resolve_for_thread(selector, thread_id, **kwargs)

    monkeypatch.setattr(email_read, "resolve_for_thread", resolve)
    registry = ToolRegistry()
    registry.register(email_read.EmailSearchTool())
    result = _call(registry, fork_id, "email_search", {"query": "invoice"})
    assert asked == ["owner"]
    assert result.startswith("Error: ") and mail_accounts.NO_EMAIL_ACCOUNT in result


def test_the_shell_runs_without_the_agent_s_host_lease(isolated_db, started, monkeypatch, tmp_path):
    """A host-scope shell call from a side run is refused for want of a lease, and the agent's lease is
    never looked up; the same call from the agent looks it up. A default call runs in the protected
    envelope either way (``host_access_gate.authorize_host_action``: host:false bash never takes a lease)."""
    from infra import state
    from tools import host_access_gate
    from tools.registry import ToolRegistry
    from tools.shell import BashTool

    _page, _busy, fork_id = _setup()
    looked_up: list[object] = []

    async def lease(thread_id, *_args, **_kwargs):
        looked_up.append(thread_id)
        return None

    monkeypatch.setattr(host_access_gate, "_resolve_active_lease", lease)
    registry = ToolRegistry()
    registry.register(BashTool(working_dir=str(tmp_path)))
    host_call = {"command": "touch /tmp/side-run-host-write", "host": True}
    refused = _call(registry, fork_id, "bash", host_call)
    assert "no host-access lease is active" in refused
    assert looked_up == []

    marker = state._current_thread_id.set("owner")
    try:
        asyncio.run(registry.execute("bash", host_call))
    finally:
        state._current_thread_id.reset(marker)
    assert looked_up == ["owner"]
