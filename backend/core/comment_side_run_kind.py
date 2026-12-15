"""The comment side run's fork policy: what it may call, and where each call may reach.

The tool list is the review kind's read tools, the page writes (``edit_file``, ``multi_edit``),
the comment tools and the two plan tools a follow-up needs, and ``tools_load`` to read those tools'
schemas; no other writes. Every call goes through
``doceditor.side_run_scope``, bound to the run's claim and page: the only plan calls it lets through
read the page's task and add a follow-up to it. Page writes run through the same
registry, and so the same live-editor merge, as a foreground agent's write.
"""

from __future__ import annotations

from typing import Any

from core.checkpoint_fork_kind import FORK_STEP_LIMITS
from core.fork_failures import provider_failure
from core.fork_runtime import ForkKind, ForkToolRefused
from prompts.comment_side_run import OVER_ROOM_TEXT, TOOL_REFUSAL

SIDE_RUN_TOOL_ALLOWLIST = frozenset({
    "read_file", "list_dir", "glob", "grep",
    "edit_file", "multi_edit",
    "doc_comments_list", "doc_comment_create", "doc_comment_update",
    "plan_read", "plan_update",
    "tools_load",
})
_WRAPPED = frozenset({"doc_comments_list", "doc_comment_create", "doc_comment_update", "plan_read", "plan_update"})
_PAGE_WRITES = frozenset({"edit_file", "multi_edit"})


def unwrap_side_run_tool(name: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Resolve only the comment and plan tools an agent may reach through ``tool_call``."""
    if (name == "tool_call" and isinstance(arguments, dict)
            and set(arguments) == {"name", "arguments"}
            and arguments["name"] in _WRAPPED
            and isinstance(arguments["arguments"], dict)):
        return arguments["name"], arguments["arguments"]
    return name, arguments


async def execute_side_run_tool(
    agent: Any, name: str, arguments: dict[str, Any], cancel_event: Any, request: Any,
) -> str:
    """Run a permitted tool as the agent, refused once the claim is gone or off the page."""
    from core.comment_side_run_runtime import record_step
    from core.fork_native_tools import await_or_cancel
    from doceditor.side_run_scope import authorize_tool
    from infra.db_async import run_in_db
    from infra.state.context import tool_invocation_context
    from infra.tool_result_errors import is_error_result
    from tools.host_action_admission import without_host_lease

    target, target_arguments = unwrap_side_run_tool(name, arguments)
    try:
        narrowed = await run_in_db(authorize_tool, request, target, target_arguments)
    except PermissionError as error:
        # The scope refusal is whole: it names the page, so the general line is not added.
        raise ForkToolRefused(str(error)) from error
    if narrowed is not None:
        name, arguments = target, narrowed
    with tool_invocation_context(None), without_host_lease():
        result = await await_or_cancel(agent.tools.execute(name, arguments), cancel_event)
    if is_error_result(result):
        return result
    if target == "plan_update":  # the scope let through only add_follow_up on the page's task
        added = _follow_up(result)
        if added is not None:
            await record_step(request.fork_id, "add_follow_up", added)
    elif target in _PAGE_WRITES or target in _WRAPPED - {"doc_comments_list", "plan_read"}:
        await record_step(request.fork_id, target, target_arguments)
    return result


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
