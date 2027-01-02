"""CORSIA-agent and conductor reads of CORSIA's own captured backend log records.

The tool is registered on the shared registry, so it is listed for every
thread; the current thread from ``ToolRegistry`` must be a designated
CORSIA agent or a project conductor, or the call is refused. The response is
bounded to ``MAX_RESPONSE_BYTES`` of UTF-8 JSON and says when it was cut.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from infra.config import RUNTIME_DIR
from infra.db_async import run_in_db, run_off_db
from infra.otel_logs.capture import SEVERITY_NUMBERS
from infra.otel_logs.lifecycle import capture_status, default_store_path
from infra.otel_logs import store as log_store
from infra.otel_logs.store import (
    ReadQuery,
    ReadTimeout,
    StoreUnavailable,
    read_records,
)
from infra.sqlite_deadline import interrupt_at
from llm.providers import omlx_server_log
from llm.providers.omlx_process import pid_path
from llm.providers.omlx_spawn_settings import recorded_settings
from tools.base import Tool

MAX_RESPONSE_BYTES = 16 * 1024
MESSAGE_MAX_CHARS = 1_500
EXCEPTION_MAX_CHARS = 1_500
DEFAULT_WINDOW = timedelta(hours=1)
DEFAULT_LIMIT = 30
MAX_LIMIT = 100
LEVELS = ("INFO", "WARNING", "ERROR", "CRITICAL")


class LogReadError(ValueError):
    """A refusal the model can act on."""


def _parse_time(value: str | None, name: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LogReadError(f"{name} must be an ISO 8601 time such as 2026-09-28T21:00:00Z") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(ts_ns: int) -> str:
    moment = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _tail(text: str | None, limit: int) -> str | None:
    """Keep an exception's last lines, where the error and innermost frame are."""
    if text is None or len(text) <= limit:
        return text
    return "…" + text[-limit:]


def _head(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …[cut]"


def _render(row: dict) -> dict:
    where = row["file_path"] or "?"
    if row["line"] is not None:
        where = f"{where}:{row['line']}"
    return {
        "time": _iso(row["ts_ns"]),
        "level": row["severity_text"],
        "logger": row["logger"],
        "message": _head(row["body"], MESSAGE_MAX_CHARS),
        "exception": _tail(row["exception"], EXCEPTION_MAX_CHARS),
        "at": where,
    }


def bounded_response(rows: list[dict], limit: int, window: list[str], status: dict) -> str:
    """Serialize newest-first records under ``MAX_RESPONSE_BYTES``, noting any cut."""
    more_matching = len(rows) > limit
    result: dict[str, Any] = {
        "window": window,
        "records": [],
        "more_matching": more_matching,
        "truncated_for_size": False,
        "capture": status,
    }
    for row in rows[:limit]:
        result["records"].append(_render(row))
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_RESPONSE_BYTES - 400:
            result["records"].pop()
            result["truncated_for_size"] = True
            break
    records = result["records"]
    if result["truncated_for_size"] or more_matching:
        oldest = records[-1]["time"] if records else window[1]
        result["note"] = (
            f"Showing {len(records)} newest matching records"
            + (" (cut to stay under 16 KiB)" if result["truncated_for_size"] else "")
            + f". For older ones call again with until={oldest}, or narrow the "
            "filters (min_level, logger, contains)."
        )
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _require_conductor(thread_id: str) -> None:
    from infra.conductor import get_coordination_scopes

    if not get_coordination_scopes(thread_id):
        raise LogReadError(
            "not_conductor: log_read is only for the CORSIA agent or a "
            "designated project conductor. This is final: do not retry or "
            "request a host lease; ask the CORSIA agent or your project's conductor to read the logs"
        )


def _find_server(thread_id: str, server_id: str) -> tuple[omlx_server_log.Known, dict | None]:
    """The caller check, then what CORSIA has on record for one server it runs."""
    from infra.database import get_db
    from llm.managed_omlx_binary import is_corsia_managed_server
    from llm.network_discovery import get_server
    from llm.network_row_identity import served_model_id

    _require_conductor(thread_id)
    server = get_server(server_id)
    if server is None or server.get("status") == "removed":
        raise LogReadError(
            f"unknown_server: no local model server has the id {server_id[:80]}. Use the <id> in "
            "an omlx@<id>/ selector from model_catalog")
    if not is_corsia_managed_server(server):
        raise LogReadError(
            "not_run_by_corsia: CORSIA doesn't run this server, so its log isn't here; "
            "read it on the machine that runs it")
    prefix = f"omlx@{server_id}/"
    rows = get_db().execute(
        "SELECT litellm_model FROM models WHERE substr(litellm_model, 1, ?) = ?",
        (len(prefix), prefix),
    ).fetchall()
    started_with = recorded_settings(pid_path(RUNTIME_DIR, server_id))
    known = omlx_server_log.Known(
        models=frozenset(served_model_id(row["litellm_model"]) for row in rows),
        cache_folder=(started_with or {}).get("paged_ssd_cache_dir"),
    )
    return known, started_with


async def _read_server(thread_id: str, server_id: str, query: omlx_server_log.LogQuery) -> str:
    from llm.managed_omlx_binary import managed_omlx_paths

    known, started_with = await run_in_db(lambda: _find_server(thread_id, server_id))
    # Plain file reads: off the event loop, and without holding a database worker.
    return await run_off_db(
        omlx_server_log.read_server_log,
        managed_omlx_paths().base_path / "logs", query, known,
        started_with=started_with, window=[_iso_of(query.since), _iso_of(query.until)],
        max_bytes=MAX_RESPONSE_BYTES,
    )


def _iso_of(moment: datetime) -> str:
    return _iso(int(moment.timestamp() * 1_000_000_000))


class LogReadTool(Tool):
    """Read CORSIA's own backend log records, newest first."""

    self_describing_errors = True

    @property
    def name(self) -> str:
        return "log_read"

    @property
    def description(self) -> str:
        return (
            "CORSIA agent and project conductors only. Read CORSIA's own backend log records (the "
            "platform server's warnings, errors and info lines) without a host "
            "lease; other threads get a not_conductor error. Records come "
            "newest first as time (UTC), level, logger, message, exception and "
            "at (file:line). Defaults: the last hour, min_level WARNING, 30 "
            "records. Filter with since/until (UTC ISO 8601), min_level, logger "
            "(a module-name prefix such as core.turn) and contains "
            "(case-insensitive text in the message or exception). The response "
            "stays under 16 KiB: when more_matching or truncated_for_size is "
            "true, follow the note (call again with until set to the oldest "
            "time shown, or narrow the filters). Records are kept about 14 "
            "days. Not captured: DEBUG lines, HTTP access lines, print output, "
            "and lines before capture starts or after it stops; those exist "
            "only in backend.log. capture.state other than on means this "
            "instance is not capturing (test instances are off by design). "
            "With server, reads that local model server's own log instead (about 7 days; the "
            "same callers, and capture doesn't apply). It returns five kinds of line, rewritten "
            "in fixed words with numbers and known names: cache on disk, memory, model load, "
            "refused or failed requests, and the speed of each answer. Speed, model load and "
            "cache start lines are INFO: pass min_level INFO to see them. below_min_level counts "
            "lines of these kinds that min_level hid. left_out counts, by level, all other lines; "
            "agents can't read those here or in the log file, so report the count and don't look "
            "for the text. When note names an until, call again with exactly that until for older "
            "lines. started_with is what CORSIA started the running server with. logger there is "
            "an omlx module, such as omlx.server."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "since": {
                    "type": "string",
                    "description": "Inclusive start, UTC ISO 8601. Default: one hour before until.",
                },
                "until": {
                    "type": "string",
                    "description": "Exclusive end, UTC ISO 8601. Default: now.",
                },
                "min_level": {
                    "type": "string", "enum": list(LEVELS),
                    "description": "Lowest level returned. Default WARNING.",
                },
                "logger": {
                    "type": "string", "minLength": 1, "maxLength": 200,
                    "description": "Logger name prefix, e.g. core or infra.database.",
                },
                "contains": {
                    "type": "string", "minLength": 1, "maxLength": 200,
                    "description": "Case-insensitive text in the message or exception.",
                },
                "limit": {
                    "type": "integer", "minimum": 1, "maximum": MAX_LIMIT,
                    "description": f"Most records to return. Default {DEFAULT_LIMIT}.",
                },
                "server": {
                    "type": "string",
                    "description": (
                        "Read the log of a local model server CORSIA runs instead of CORSIA's own: "
                        "the <id> in its omlx@<id>/ model selectors (model_catalog lists them)."),
                },
            },
        }

    async def execute(self, **kwargs: Any) -> str:
        thread_id = kwargs.get("_thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            return "Error: current thread identity is unavailable; retry from a live turn."
        try:
            until = _parse_time(kwargs.get("until"), "until") or datetime.now(timezone.utc)
            since = _parse_time(kwargs.get("since"), "since") or until - DEFAULT_WINDOW
            if since >= until:
                raise LogReadError("since must be earlier than until")
            level = kwargs.get("min_level") or "WARNING"
            if level not in LEVELS:
                raise LogReadError(f"min_level must be one of {', '.join(LEVELS)}")
            limit = int(kwargs.get("limit") or DEFAULT_LIMIT)
            if not 1 <= limit <= MAX_LIMIT:
                raise LogReadError(f"limit must be 1 to {MAX_LIMIT}")
            server_id = kwargs.get("server")
            if server_id is not None:
                return await _read_server(thread_id, str(server_id), omlx_server_log.LogQuery(
                    since=since, until=until, min_level=level, limit=limit,
                    logger=kwargs.get("logger"), contains=kwargs.get("contains"),
                ))
            await run_in_db(lambda: _require_conductor(thread_id))
            query = ReadQuery(
                since_ns=int(since.timestamp() * 1_000_000_000),
                until_ns=int(until.timestamp() * 1_000_000_000),
                min_severity=SEVERITY_NUMBERS[level],
                logger_prefix=kwargs.get("logger"),
                contains=kwargs.get("contains"),
                limit=limit,
            )
            # The loop's own timer interrupts the read when the deadline passes, so a read whose
            # steps are slow stops near the deadline instead of running on (#4049). The timeout
            # is read from the module that owns it, so one value governs the read and its timer.
            async with interrupt_at(log_store.READ_DEADLINE_SECONDS) as deadline:
                rows = await run_in_db(
                    lambda: read_records(default_store_path(), query, deadline=deadline)
                )
        except LogReadError as exc:
            return f"Error: {exc}."
        except StoreUnavailable as exc:
            return (
                f"Error: store_unavailable: {exc}. capture={json.dumps(capture_status())}. "
                "This instance may not capture logs (test instances are off by design)."
            )
        except ReadTimeout:
            return (
                "Error: timeout: the read passed its 2 s deadline. Narrow since/until "
                "or add min_level or logger, then retry once."
            )
        window = [
            since.isoformat(timespec="seconds").replace("+00:00", "Z"),
            until.isoformat(timespec="seconds").replace("+00:00", "Z"),
        ]
        return bounded_response(rows, limit, window, capture_status())
