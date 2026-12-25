"""Read-only lesson report; the registry supplies the caller identity."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from core.lesson_report_pool import report_for_tool
from infra.database import get_db
from infra.db_async import run_in_db
from infra.tool_result_errors import ToolResultText
from tools.base import Tool
from tools.tool_execution_context import native_turn_stop


def _readable(caller: str, report: dict[str, Any]) -> dict[str, Any]:
    """``report`` without the words of Local only work this caller may not read, as ``corsia_api`` returns it."""
    from plans.public import Withheld
    from tools.conductor_api_measurement_words import lessons
    from tools.withheld_documents import document_words

    db = get_db()
    try:
        return lessons(Withheld(caller, db=db), report, documents=document_words(caller, db=db))
    finally:
        db.close()


class LessonReportTool(Tool):
    def __init__(self, workspace: Path):
        self._workspace = workspace

    @property
    def name(self) -> str:
        return "lesson_report"

    @property
    def description(self) -> str:
        return (
            "Read current lesson versions, due-first review work and recorded evidence. Defaults to self and 12w; "
            "evidence covers completed weeks only, excluding the current week even for range=all. "
            "all/project/agent are existing same-user view filters. Lists 20 rows, preview 5; "
            "pass next_cursor with the same filters for more. state=watch|trial lists only those; rows carry a one-line statement from the validated lesson body. Detail needs lesson_id and preferably version. "
            "Indexed offers (per call, older installs), task-start deliveries and body reads prove exposure, not use or benefit. "
            "Rows carry project_ids, the projects of their owners. Unknowns stay null with reasons. "
            "Unidentified body receipts preserve raw hashes/references without guessing a behavioral version. "
            "A changed snapshot requires starting again without cursor. No lifecycle writes or model call."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object", "additionalProperties": False,
            "properties": {
                "scope": {"type": "string", "enum": ["self", "all", "project", "agent"]},
                "project": {"type": "string", "description": "Project id for project/agent scope; all otherwise."},
                "agent": {"type": "string", "description": "Agent id for agent scope."},
                "range": {"type": "string", "enum": ["12w", "26w", "all"]},
                "lesson_id": {"type": "string"}, "version": {"type": "string"},
                "cursor": {"type": "string", "maxLength": 1024}, "preview": {"type": "boolean"},
                "evidence": {"type": "string", "enum": ["unidentified_reads"]},
                "state": {"type": "string", "enum": ["watch", "trial"]},
            },
        }

    async def execute(self, **kwargs: Any) -> str:
        from core.fork_native_tools import await_or_cancel
        from core.turns_steps import USER_INTERRUPTION_TOOL_RESULT

        stop = native_turn_stop(kwargs)
        thread = kwargs.pop("_thread_id", None)
        kwargs.pop("_thread_project_id", None)
        kwargs.pop("_host_access_turn_identity", None)

        try:
            report = report_for_tool(workspace=self._workspace, caller_thread_id=thread, **kwargs)
            result = await (report if stop is None else await_or_cancel(report, stop))
        except asyncio.CancelledError:
            # A native Stop ends the report, not this task, so the loop still records a result.
            # It is a failed one: the report was cut off and returned nothing.
            task = asyncio.current_task()
            if stop is None or not stop.is_set() or (task is not None and task.cancelling()):
                raise
            return ToolResultText(USER_INTERRUPTION_TOOL_RESULT, failed=True)
        except (ValueError, PermissionError) as exc:
            if isinstance(exc, PermissionError):
                next_step = "Caller identity comes from the runtime; restore the caller's existing thread identity."
            elif "scope differs" in str(exc):
                next_step = "Retry without cursor using the intended scope and filters."
            elif "cursor" in str(exc) or "report changed" in str(exc):
                next_step = "Refresh without cursor using the same scope and filters."
            else:
                next_step = "Use the reported cause and tool schema to correct the request."
            return ToolResultText(json.dumps({"error": str(exc), "next": next_step}, separators=(",", ":")), failed=True)
        return json.dumps(await run_in_db(_readable, thread, result), separators=(",", ":"))
