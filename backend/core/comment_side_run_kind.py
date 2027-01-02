"""The comment side run's fork policy: what it may call, and where each call may reach.

A side run can find things out and ask: every lookup tool, reads of the person's connected accounts, the
shell, and messaging another agent; plus
the page writes (``edit_file``, ``multi_edit``), the comment tools, the two plan tools a follow-up needs,
and ``tools_load`` to read its tools' schemas. Every other tool is closed: other writes, starting or
stopping workers, and other plan writes. Every call goes through ``doceditor.side_run_scope``, bound to
the run's claim and page: comment writes and page writes reach only the page, and the only plan write it
lets through adds a follow-up to the page's task. Page writes run through the same registry, and so the
same live-editor merge, as a foreground agent's write. The shell runs under the normal protected guard
with no host lease; that it only finds things out is the instruction's, not this kind's.
"""

from __future__ import annotations

from typing import Any

from core.checkpoint_fork_kind import FORK_STEP_LIMITS
from core.fork_failures import provider_failure
from core.fork_runtime import ForkKind, ForkToolRefused
from doceditor.comment_visibility import COMMENT_READER_TOOLS
from prompts.comment_side_run import OVER_ROOM_TEXT, TOOL_REFUSAL

# The lookups: reads of files, history, knowledge, the web, artifacts, agents, plans, processes and logs.
_LOOKUPS = frozenset({
    "read_file", "list_dir", "glob", "grep",
    "get_thread_history", "search_history", "get_checkpoints", "read_tool_result", "workspace_history",
    "user_presence",
    "list_knowledge", "search_knowledge", "lesson_report",
    "web_search", "web_fetch",
    "artifact_list", "artifact_resolve",
    "agent_roster", "agent_roster_entry", "delegate_status", "model_catalog",
    "plan_read", "doc_comments_list",
    "managed_process_list", "managed_process_status", "managed_process_logs", "host_cpu_top", "process_discover",
    "log_read", "audit_read",
    "automation_list", "measure_status", "coordination_instruction_file_read",
    "project_list", "project_repos", "model_sources",
})
# Reads of the person's connected accounts. Each runs under the agent's own thread, so the tool's own
# account check decides what it may reach, as it does for the main run. Sends, drafts, uploads and
# connecting stay closed. ``corsia_api`` is a read only as GET, the line its own path check draws.
_ACCOUNT_READS = frozenset({
    "email_read", "email_search", "calendar_list",
    "messages_chats", "messages_read", "messages_search",
    "microsoft_mail_read", "microsoft_mail_search", "microsoft_calendar_list",
    "microsoft_files_list", "microsoft_files_read",
    "google_status", "microsoft_status",
    "corsia_api",
})
SIDE_RUN_TOOL_ALLOWLIST = _LOOKUPS | _ACCOUNT_READS | frozenset({
    "bash", "delegate_send",
    "edit_file", "multi_edit",
    "doc_comment_create", "doc_comment_update",
    "plan_update",
    "tools_load",
})
_PAGE_WRITES = frozenset({"edit_file", "multi_edit"})
_RECORDED = _PAGE_WRITES | {"doc_comment_create", "doc_comment_update"}


def unwrap_side_run_tool(name: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Resolve only the side run's own tools an agent may reach through ``tool_call``."""
    if (name == "tool_call" and isinstance(arguments, dict)
            and set(arguments) == {"name", "arguments"}
            and arguments["name"] in SIDE_RUN_TOOL_ALLOWLIST
            and isinstance(arguments["arguments"], dict)):
        return arguments["name"], arguments["arguments"]
    return name, arguments


async def execute_side_run_tool(
    agent: Any, name: str, arguments: dict[str, Any], cancel_event: Any, request: Any,
) -> str:
    """Run a permitted tool as the agent, refused once the claim is gone or off the page. One place for
    all three harnesses: the first non-refused result at or after 25 minutes carries the run's one
    wrap-up line below it, and a refusal — which never reaches a result here — waits for the next."""
    from core.comment_side_run_runtime import record_step, owed_wrap_up
    from core.fork_native_tools import await_or_cancel
    from doceditor.side_run_scope import authorize_tool
    from infra.db_async import run_in_db
    from infra.state.context import tool_invocation_context
    from infra.tool_result_errors import is_error_result
    from tools.host_action_admission import without_host_lease
    from tools.result_sanitizer import carry_result

    target, target_arguments = unwrap_side_run_tool(name, arguments)
    try:
        narrowed = await run_in_db(authorize_tool, request, target, target_arguments)
    except PermissionError as error:
        # The scope refusal is whole: it names the page, so the general line is not added.
        raise ForkToolRefused(str(error)) from error
    if narrowed is not None:
        name, arguments = target, narrowed
    # The run keeps the model it was launched on, which the agent's own row stops naming once the agent
    # switches. No model reads as a cloud one.
    reader = {"reader_model": request.target.catalog_id or ""} if target in COMMENT_READER_TOOLS else {}
    with tool_invocation_context(None), without_host_lease():
        result = await await_or_cancel(agent.tools.execute(name, arguments, **reader), cancel_event)
    if not is_error_result(result):
        if target == "plan_update":  # the scope let through only add_follow_up on the page's task
            added = _follow_up(result)
            if added is not None:
                await record_step(request.fork_id, "add_follow_up", added)
        elif target in _RECORDED:
            await record_step(request.fork_id, target, target_arguments)
    # The wrap-up is recorded against the raw result above, then carried below it: the run's one turn,
    # consumed here even where a harness replaces an over-room result with its own finish-now text.
    wrap_up = owed_wrap_up(request.fork_id)
    return carry_result(result, f"{result}\n\n{wrap_up}") if wrap_up is not None else result


def _follow_up(result: str) -> dict[str, str] | None:
    """The follow-up a successful add_follow_up created, by its id and title, from the plan's reply."""
    import json

    try:
        created = json.loads(result)["follow_up"]
        return {"id": str(created["id"]), "title": str(created["title"])}
    except (ValueError, TypeError, KeyError):
        return None


async def _end(fork_id: str, result=None) -> None:
    from core.comment_side_run_runtime import ended

    await ended(fork_id, result)


async def _failed(fork_id: str, error=None, **_kwargs) -> None:
    from core.comment_side_run_runtime import failed

    await failed(fork_id, error)


async def _shutdown(fork_id: str) -> None:
    """Leave the claim to startup's reconcile; shutdown wakes no one."""


async def _bind_usage(request):
    from core.comment_side_run_runtime import bind_usage

    return await bind_usage(request)


COMMENT_SIDE_RUN_KIND = ForkKind(
    name="comment_side_run",
    tool_allowlist=SIDE_RUN_TOOL_ALLOWLIST,
    tool_refusal=TOOL_REFUSAL,
    over_room_text=OVER_ROOM_TEXT,
    tool_executor=execute_side_run_tool,
    step_limits=FORK_STEP_LIMITS,
    end_handler=_end,
    limit_or_failure_handler=_failed,
    usage_binder=_bind_usage,
    shutdown_handler=_shutdown,
    provider_failure=provider_failure,
)
