"""The comment side run's fork policy: what it may call, and where each call may reach (O3).

The tool list is the review kind's read tools, the page writes (``edit_file``, ``multi_edit``) and
the comment tools; no plan tools and no other writes (O33 fix 1). Every call goes through
``doceditor.side_run_scope``, bound to the run's claim and page. Page writes run through the same
registry, and so the same live-editor merge, as a foreground agent's write (condition 2).
"""

from __future__ import annotations

from typing import Any

from core.checkpoint_fork_kind import FORK_STEP_LIMITS
from core.fork_runtime import ForkKind
from core.fork_types import ProviderForkRejected
from prompts.comment_side_run import OVER_ROOM_TEXT, TOOL_REFUSAL

SIDE_RUN_TOOL_ALLOWLIST = frozenset({
    "read_file", "list_dir", "glob", "grep",
    "edit_file", "multi_edit",
    "doc_comments_list", "doc_comment_create", "doc_comment_update",
})
_WRAPPED = frozenset({"doc_comments_list", "doc_comment_create", "doc_comment_update"})
_PAGE_WRITES = frozenset({"edit_file", "multi_edit"})


class SideRunUsageLimit(ProviderForkRejected):
    """The side run stopped at an account usage limit: its page is blocked until the next break (O16)."""


def unwrap_side_run_tool(name: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Resolve only the comment tools a foreground agent reaches through ``tool_call``."""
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
        await run_in_db(authorize_tool, request, target, target_arguments)
    except PermissionError as error:
        # The scope refusal is whole: it names the page, so the general line is not added (O40).
        return str(error)
    with tool_invocation_context(None), without_host_lease():
        result = await await_or_cancel(agent.tools.execute(name, arguments), cancel_event)
    if not is_error_result(result) and (target in _PAGE_WRITES or target in _WRAPPED - {"doc_comments_list"}):
        await record_step(request.fork_id, target, target_arguments)
    return result


def provider_failure(harness: str, detail: str, cause: str | None = None) -> None:
    """A provider error never counts as a clean end; an account usage limit is named as one."""
    from llm.error_cause import harness_cause_kind

    if harness_cause_kind(harness, cause, detail) == "usage_limit":
        raise SideRunUsageLimit(detail)
    raise ProviderForkRejected(detail)


async def _end(fork_id: str, result=None) -> None:
    from core.comment_side_run_runtime import ended

    await ended(fork_id, result)


async def _failed(fork_id: str, error=None, **_kwargs) -> None:
    from core.comment_side_run_runtime import failed

    await failed(fork_id, error)


async def _shutdown(fork_id: str) -> None:
    """Leave the claim to startup's reconcile; shutdown wakes no one (MAP 3.6)."""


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
