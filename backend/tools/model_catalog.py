"""The agent-facing read-only model catalog."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC
from typing import Any

from infra.db_async import run_in_db
from llm.capabilities import snapshot_active_threads
from tools.base import Tool


def _known(fields: dict[str, Any]) -> dict[str, Any]:
    """The fields that say something: an absent fact costs an agent no tokens."""
    return {key: value for key, value in fields.items() if value is not None}


def _minute(timestamp: Any) -> str | None:
    """A stored time in UTC to the minute, which is all a wait is planned on; None when unreadable."""
    from connections.usage_windows import parse_time

    parsed = parse_time(timestamp)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ") if parsed else None


def _entry_state(entry: dict) -> dict[str, Any]:
    """What one account can do with one model: status, why not, and when that resets."""
    return _known({
        "status": entry["status"], "status_reason": entry.get("status_reason"),
        "resets_at": _minute(entry.get("resets_at")),
    })


def _runnable(row: dict) -> dict:
    """The projection's answer for the model on any permitted account; a local row is its own."""
    return row.get("runnable") or row


def _turn_state(row: dict) -> dict[str, Any]:
    """Whether a worker started on this row now would run, by the two checks a start passes.

    First ``effective_status``, its account's answer. Then the local-only policy, which refuses a
    cloud worker as its thread is created: there the account still reads ready and only
    ``runnable`` carries the refusal.
    """
    from llm.account_catalog import effective_status, turn_entry

    if effective_status(row)[0] == "ready" and _runnable(row)["status"] != "ready":
        return _entry_state(_runnable(row))
    return _entry_state(turn_entry(row) or row)


def _model_line(row: dict) -> dict[str, Any]:
    """One model, with only what choosing it needs.

    A model no permitted account can run starts no worker, so it says only what it is and why not.
    """
    from llm.account_catalog import turn_entry
    from llm.locality import row_server_id

    identity = row.get("resolved_identity")
    line = {"selector": row["selector"], **_turn_state(row),
            "resolved_identity": None if row["selector"].endswith(f"/{identity}") else identity}
    if _runnable(row)["status"] != "ready":
        return _known(line)
    capabilities = row.get("capabilities") or {}
    reasoning = capabilities.get("reasoning_config") or {}
    return _known({
        **line,
        "is_local": True if row.get("is_local") else None,
        "account": (turn_entry(row) or {}).get("account_id"),
        # An omlx@<server id>/ selector names its server already, and the load is keyed by that id.
        "server": None if row_server_id(row) else row.get("server_name") or None,
        # The resolved window: an account's row also keeps the vendor's raw one, which CORSIA may cap.
        "context_window": capabilities.get("context_window_max"),
        "effort": reasoning.get("values") or None,
        "vision": None if capabilities.get("supports_vision") else False,
        "tools": None if capabilities.get("supports_tools", True) else False,
    })


def _limits(entries: list[dict]) -> dict[str, str]:
    """Each plan limit's use and reset, once per limit across the account's models.

    A limit whose reset has passed since it was read is left out: its old percentage is not
    current usage.
    """
    limits: dict[str, str] = {}
    for entry in entries:
        for window in (entry.get("usage") or {}).get("windows") or ():
            if window.get("state") == "reported" and window.get("used_percent") is not None:
                reset = _minute(window.get("resets_at"))
                used = f"{window['used_percent']:g}% used"
                limits[window["kind"]] = f"{used}, resets {reset}" if reset else used
    return limits


def _withdrawn(row: dict) -> bool:
    """Whether no permitted account offers the model at all, as opposed to having spent its limit."""
    from llm.model_status import USAGE_LIMITED

    return all(entry["status"] != "ready" and entry["status_reason"] != USAGE_LIMITED for entry in row["runs_on"])


def _account_lines(rows: list[dict]) -> dict[str, dict[str, dict]]:
    """Each permitted account once, under its connection: its state, limits and any model it treats differently.

    The state is the one most of its models share. A model withdrawn for every account says so
    on its own line, so it only counts here when the account has no other.
    """
    by_account: dict[str, list[tuple[dict, dict]]] = {}
    for row in rows:
        for entry in row.get("runs_on") or ():
            by_account.setdefault(entry["account_id"], []).append((row, entry))
    lines: dict[str, dict[str, dict]] = {}
    for account_id, pairs in by_account.items():
        offered = [pair for pair in pairs if not _withdrawn(pair[0])] or pairs
        states = [(row["selector"], _entry_state(entry)) for row, entry in offered]
        shared = json.loads(Counter(json.dumps(state) for _, state in states).most_common(1)[0][0])
        lines.setdefault(offered[0][0]["connection"], {})[account_id] = _known({
            **shared,
            "limits": _limits([entry for _, entry in offered]) or None,
            "except": {selector: state for selector, state in states if state != shared} or None,
        })
    return lines


def agent_model_view(payload: dict) -> dict[str, Any]:
    """The catalog as an agent choosing a model needs it: models, accounts and servers once each.

    ``GET /api/models`` repeats every account's whole usage record under every model, for the
    screens that show it. An agent sees about 4,000 tokens of a tool result, so that payload hid
    most models from it. This grows with models plus accounts, not models times accounts.
    An alias row is left out: pickers offer the row it points to. A server's models that are not
    loaded are names only, so a disk full of models costs one selector each.
    """
    rows = [row for row in payload["models"] if not row.get("alias_of")]
    return {
        "models": [_model_line(row) for row in rows if row["status"] != "available"],
        "not_loaded": [row["selector"] for row in rows if row["status"] == "available"],
        "accounts": _account_lines(rows),
        "active_local_threads": payload.get("active_local_threads", 0),
        "local_server_load": payload.get("local_server_load") or {},
    }


class ModelCatalogTool(Tool):
    """Return a short view of the live projection behind ``GET /api/models``."""

    @property
    def name(self) -> str:
        return "model_catalog"

    @property
    def description(self) -> str:
        return (
            "Read the live model catalog before selecting a delegation target. Takes no arguments. "
            "models: one line per model. Pass its selector as the model; status ready can start a worker "
            "now. status_reason and resets_at say why not and until when. resolved_identity is the exact "
            "model a short name runs. effort lists the levels the model takes. vision or tools appears only "
            "as false, when the model lacks it. account is the account a Claude Code or Codex worker in this "
            "project runs on unless you pass another, and status is that account's answer for the model. "
            "accounts: each Claude Code (claude-code) and Codex (codex) account once, with its status, the "
            "use and reset of each plan limit, and under except any model it treats differently. A model "
            "whose account is limited still starts now if you pass another account under the same connection "
            "that is ready for it as account_id. "
            "active_local_threads: recently active CORSIA chats on an oMLX model. "
            "local_server_load: active and waiting requests on each oMLX server, keyed by the <server id> "
            "in omlx@<server id>/ selectors, as of read_at; state unreadable means the last read proved nothing. "
            "not_loaded: models on a server but not loaded, so no worker can start on them now."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}, "additionalProperties": False}

    async def execute(self, **_kwargs: Any) -> str:
        from llm.delegation_model import caller_dispatch_scope
        from llm.model_catalog_projection import model_catalog_projection

        thread_id = _kwargs.get("_thread_id")
        if thread_id is None:
            payload = await run_in_db(model_catalog_projection, snapshot_active_threads())
        elif not isinstance(thread_id, str) or not thread_id:
            return "Error: model_catalog requires a valid server-side thread context"
        else:
            # A child binds to the project's account, not to the caller's own binding.
            scope = await run_in_db(caller_dispatch_scope, thread_id)
            payload = await run_in_db(model_catalog_projection, snapshot_active_threads(), **scope)
        # Spaced, not minified: a long run without spaces counts as one token per character in
        # core.token_estimation, so minified JSON would be cut at a third of the size.
        return json.dumps(agent_model_view(payload))
