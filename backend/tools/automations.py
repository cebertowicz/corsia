"""Actor-bound bounded automation schedule tools."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from functools import partial
from typing import Any

from automation import schedules, script_schedules
from infra.database import get_db
from infra.db_async import run_in_db
from tools.base import Tool


def _require_context(kwargs: dict[str, Any]):
    from tools.delegation import _require_context as require_context

    return require_context(kwargs)


def _schema(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required,
    }


_SERIES_ITEM = _schema(
    {
        "key": {"type": "string"},
        "unit": {"type": "string"},
        "min": {"type": "number"},
        "max": {"type": "number"},
        "worse": {
            "type": "string", "enum": ["up", "down"],
            "description": "Which direction is worse; recorded but not acted on yet.",
        },
        "reduce": {
            "type": "string",
            "enum": ["last", "mean", "max"],
            "description": "How a period's readings reduce; recorded but not acted on yet (default last).",
        },
    },
    ["key"],
)

_SAVED_ITEMS = {
    "type": "array",
    "description": (
        "script kind, with authenticated=true: the saved items the script uses. "
        "{\"name\": <Settings › Credentials item>, \"place\": <host>}: CORSIA sends it, only to "
        "https://<host>; {\"name\": <Settings › Credentials item>, \"given\": true}: the script reads it with "
        "corsia item; {\"login\": <saved login id>}: its password, sent only to the login's "
        "own site. Changing the list means registering the script again."
    ),
    "items": _schema(
        {
            "name": {"type": "string"}, "login": {"type": "string"},
            "place": {"type": "string"}, "given": {"type": "boolean"},
        },
        [],
    ),
}


def _check_workflow(thread_id: str, project_id: str | None, workflow: Any) -> None:
    """Refuse a script schedule's workflow that is not one of the owner's own workflow skills."""
    from infra.measure_registry import workflow_problem
    from tools.workflow_owners import workflow_owners

    db = get_db()
    try:
        problem = workflow_problem(workflow_owners(thread_id, project_id, db), thread_id, str(workflow))
    finally:
        db.close()
    if problem:
        raise ValueError(f"{problem} The schedule was not registered; leave workflow out for agent-level measures.")


def _listed(thread_id: str, project_id: str | None, items: list) -> list[dict]:
    """Each schedule as a dict; a script schedule naming a workflow also shows workflow_stale,
    true when that workflow is no longer one the owner may use (read live, never stored).
    A script with no cadence (stored with no next run) says only event rules start it."""
    from infra.measure_registry import workflow_problem
    from tools.workflow_owners import workflow_owners

    listed = [asdict(item) for item in items]
    for entry in listed:
        if entry["kind"] == script_schedules.SCRIPT_KIND and entry["next_run_at"] is None:
            entry["runs_from"] = "event rules only: it has no cadence and runs when a run_script rule matches"
    named = [entry for entry in listed if (entry.get("payload") or {}).get("workflow") and entry["kind"] == script_schedules.SCRIPT_KIND]
    if named:
        db = get_db()
        try:
            owners = workflow_owners(thread_id, project_id, db)
        finally:
            db.close()
        for entry in named:
            entry["workflow_stale"] = workflow_problem(owners, thread_id, str(entry["payload"]["workflow"])) is not None
    return listed


def _script_schedule(thread_id: str, scope_id: str, params: dict, project_id: str | None = None,
                     reviewed=None) -> dict:
    """Register one model-free script run for the current thread."""
    from infra.config import WORKSPACE

    if params.get("script_path") is None:
        raise ValueError("script_path is required for a script schedule")
    series = script_schedules.parse_series(params.get("series", []))
    if params.get("workflow") is not None:
        _check_workflow(thread_id, project_id, params["workflow"])
    if reviewed is None:
        from automation.script_items import declared

        declared(thread_id, params.get("saved_items"), authenticated=False)  # refused: needs authenticated=true
        path, sha256 = script_schedules.pin_script(str(params["script_path"]), workspace=WORKSPACE)
        authentication = None
    else:
        path, sha256, authentication = reviewed
    schedule = script_schedules.create_script(
        thread_id,
        scope_id,
        script_path=path,
        script_sha256=sha256,
        cadence_seconds=params.get("cadence_seconds"),
        series=series,
        timeout_seconds=params.get(
            "timeout_seconds", script_schedules.DEFAULT_TIMEOUT_SECONDS,
        ),
        workflow=params.get("workflow"),
        authentication=authentication,
        settle_name=params.get("settle_name"),
        now=datetime.now(timezone.utc).isoformat(),
        db=None,
    )
    return {"schedule": _listed(thread_id, project_id, [schedule])[0]}


def _operate(thread_id, actor_row, operation: str, params: dict, reviewed=None):
    if operation == "schedule":
        scope_id = actor_row["project_id"] or "__workspace__"
        if params.get("kind") == script_schedules.SCRIPT_KIND:
            return _script_schedule(thread_id, scope_id, params, actor_row["project_id"], reviewed)
        if params.get("settle_name") is not None:
            raise ValueError("settle_name is only for script schedules")
        for name in ("spec", "max_runs"):
            if params.get(name) is None:
                raise ValueError(f"{name} is required for a clock or cadence schedule")
        return {
            "schedule": asdict(
                schedules.create(
                    thread_id,
                    scope_id,
                    thread_id,
                    kind=params["kind"],
                    spec=params["spec"],
                    max_runs=params["max_runs"],
                    payload=params.get("payload"),
                    now=datetime.now(timezone.utc).isoformat(),
                    db=None,
                )
            )
        }
    if operation == "cancel":
        return {
            "cancelled": schedules.cancel(
                params["schedule_id"],
                thread_id=thread_id,
                actor_id=thread_id,
                db=None,
            )
        }
    return {
        "schedules": _listed(
            thread_id,
            actor_row["project_id"],
            schedules.list_for_actor(
                thread_id=thread_id,
                actor_id=thread_id,
                db=get_db(),
            ),
        )
    }


async def _execute(kwargs: dict[str, Any], operation: str) -> str:
    context = _require_context(kwargs)
    if isinstance(context, str):
        return context
    thread_id, actor_row = context
    params = {
        key: value
        for key, value in kwargs.items()
        if not key.startswith("_")
    }
    try:
        reviewed = None
        if operation == "schedule" and params.get("kind") == "script" and params.get("authenticated"):
            if params.get("settle_name") is not None:
                from automation.public import coordinator_scope
                from infra.conductor import get_scope_coordinator

                coordinator = await run_in_db(partial(
                    get_scope_coordinator, coordinator_scope(actor_row["project_id"]),
                ))
                if coordinator != thread_id:
                    raise ValueError("Ask the scope coordinator to register the script with this settle name.")
            from automation.script_access import review_script
            reviewed = await review_script(thread_id, params)
        # The approval notice's row is read before the schedule is committed, so
        # nothing suspends between the commit and the notice's admission submit.
        thread_row = None
        if reviewed is not None:
            from infra.queries import get_thread

            thread_row = await run_in_db(get_thread, thread_id)
        result = await run_in_db(
            partial(_operate, thread_id, actor_row, operation, params, reviewed)
        )
        if reviewed is not None:
            from host_access.change_nudge import changed_message
            from infra import state
            schedule_id = result["schedule"]["id"]
            state.broadcast_to_user(actor_row["user_id"], changed_message({
                "id": schedule_id, "root_thread_id": thread_id,
            }))
            if reviewed[2]["state"] == "approved":
                from events.delivery import deliver_to_thread
                await deliver_to_thread(thread_id, "script_access.approved", "Authenticated script approved.",
                                        {"schedule_id": schedule_id},
                                        delivery_id=f"script-access:{schedule_id}:approved",
                                        thread_row=thread_row)
        return json.dumps(result, sort_keys=True)
    except ValueError as exc:
        return f"Error: {exc}"


class AutomationScheduleTool(Tool):
    @property
    def name(self) -> str:
        return "automation_schedule"

    @property
    def description(self) -> str:
        return (
            "Schedule work for the current thread. kind=clock or cadence is a "
            "bounded wake of you: spec and max_runs are mandatory, and clock "
            "requires max_runs=1. kind=script runs a file you wrote on a "
            "cadence with no model turn, in your own sandbox: use it to watch "
            "a number (a count, a duration, a cost) cheaply. The script prints "
            "one JSON object per line, {\"series\": \"<key>\", \"value\": "
            "<number>}, for each series you registered, and exits 0. It may also "
            "print measure lines for events declared in a measures.yaml you "
            "synced with measure_sync: {\"measure\": {\"event.name\": \"<event>\", "
            "\"attributes\": {<name>: <value>}, \"time\": \"<ISO 8601, optional>\"}}; "
            "measure_status shows what was recorded or refused and why. You are "
            "woken once per series per day when a reading leaves its min/max, "
            "the script fails or times out, or the file changes after "
            "registration; readings inside bounds reach you as a passive "
            "update. A scheduled run reads nothing on stdin; a run an event_rules "
            "run_script rule starts reads the event as one JSON object, {\"type\", "
            "\"id\", \"rule_id\", \"facts\"}, and may print nothing. Leave out "
            "cadence_seconds for a script only rules start: it never runs on its own "
            "and never reports no data. A script schedule "
            "has no expiry: cancel it with "
            "automation_cancel. Check its last_status with automation_list. "
            "For authenticated commands set authenticated=true, purpose, and user_request quoting "
            "the person's request. Once approved, scripts run corsia tool <name> '<json>' as their "
            "agent; tools needing a live conversation, such as shell and sends, are refused. "
            "corsia github <gh args> runs as the agents' GitHub account. "
            "A script that uses a saved item or saved login lists it in saved_items; the person always "
            "approves it. corsia send <METHOD> <https-url> [-H 'Name: value']... [--data <text>|@file|-] "
            "sends a request with {{corsia-item:<name>}} or {{corsia-login:<id>}} in a header or a JSON "
            "body, and CORSIA puts the value in, only for that item's place. corsia item <name> prints "
            "an item given to the script."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return _schema(
            {
                "kind": {
                    "type": "string", "enum": ["clock", "cadence", "script"],
                },
                "spec": {
                    "type": "string",
                    "description": (
                        "ISO-8601 future time for clock, or integer seconds "
                        "for cadence. Not used by script."
                    ),
                },
                "max_runs": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": schedules.MAX_SCHEDULE_RUNS,
                    "description": "Required for clock and cadence; not used by script.",
                },
                "payload": {"type": "object"},
                "authenticated": {
                    "type": "boolean", "description": "Request authenticated commands for a script run."
                },
                "purpose": {
                    "type": "string", "description": "Required when authenticated: why the script needs access."
                },
                "user_request": {
                    "type": "string", "description": "Required when authenticated: quote the person's request."
                },
                "script_path": {
                    "type": "string",
                    "description": (
                        "script kind: a file you wrote (.py, .sh or .js, or an "
                        "executable). Its sha256 is pinned at registration."
                    ),
                },
                "cadence_seconds": {
                    "type": "integer",
                    "minimum": script_schedules.MIN_CADENCE_SECONDS,
                    "description": f"script kind: seconds between runs, at least "
                                   f"{script_schedules.MIN_CADENCE_SECONDS}; leave it "
                                   "out for a script only event_rules run_script rules start.",
                },
                "series": {
                    "type": "array",
                    "minItems": 0,
                    "maxItems": script_schedules.MAX_SERIES,
                    "description": (
                        "script kind: the readings the script may print. min "
                        "and max are your own bounds; a reading outside them wakes you; a series with no bounds never wakes you."
                    ),
                    "items": _SERIES_ITEM,
                },
                "settle_name": {
                    "type": "string",
                    "description": "Script kind: a scope coordinator can name a script for step settlement.",
                },
                "workflow": {
                    "type": "string",
                    "description": (
                        "script kind: optional. The name of a workflow skill you own: one in your own "
                        ".threads skills, or one whose corsia.yaml sets `owner:` under `workflow:` to "
                        "your thread id. Each accepted measure line is recorded with this workflow_ref "
                        "and the skill's current version. A refusal lists the workflows you own. "
                        "Leave it out for agent-level measures."
                    ),
                },
                "saved_items": _SAVED_ITEMS,
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": script_schedules.MAX_TIMEOUT_SECONDS,
                    "description": "script kind: stop a run after this long. Default 60.",
                },
            },
            ["kind"],
        )

    async def execute(self, **kwargs: Any) -> str:
        return await _execute(kwargs, "schedule")


class AutomationCancelTool(Tool):
    @property
    def name(self) -> str:
        return "automation_cancel"

    @property
    def description(self) -> str:
        return "Cancel one automation schedule owned by the current thread."

    @property
    def parameters(self) -> dict[str, Any]:
        return _schema(
            {"schedule_id": {"type": "string", "minLength": 1}},
            ["schedule_id"],
        )

    async def execute(self, **kwargs: Any) -> str:
        return await _execute(kwargs, "cancel")


class AutomationListTool(Tool):
    @property
    def name(self) -> str:
        return "automation_list"

    @property
    def description(self) -> str:
        return (
            "List automation schedules owned by the current thread. A script "
            "schedule shows state, last_status (ok, breach, no_data, error, "
            "timeout, hash_mismatch, interrupted), last_error, last_run_at, "
            "last_measures (the last run's measure lines recorded and refused) and, "
            "when it names a workflow, workflow_stale (true when that workflow is no longer yours)."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return _schema({}, [])

    async def execute(self, **kwargs: Any) -> str:
        return await _execute(kwargs, "list")
