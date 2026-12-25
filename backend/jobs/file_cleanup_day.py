"""The local-day record and claim for nightly cleanup (FK8)."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta

from automation.update_schedule import possible_trigger
from core.file_cleanup_state import load_state
from infra.database import write_transaction
from infra.settings import get_update_schedule

_PREFIX = "file-cleanup:"
_END = "file-cleanup;"
#: FK8, approved file keep and cleanup design, project owner's decision 2026-12-01: a failed night retries once.
MAX_ATTEMPTS = 2


def record_key(day: date) -> str:
    return f"{_PREFIX}{day.isoformat()}"


def planned_start(day: date, activated_at: str) -> datetime:
    """When the night's cleanup may start: after the default 03:00 update. It is due from then until midnight."""
    offset = int(hashlib.sha256(activated_at.encode()).hexdigest(), 16) % 60
    return datetime.combine(day, time(4, 10)) + timedelta(minutes=offset)


def is_due(db, now: datetime, activated_at: str) -> bool:
    return (now.replace(tzinfo=None) >= planned_start(now.date(), activated_at)
            and possible_trigger(get_update_schedule(db=db), now=now, attempted_today=False) is None)


def latest(db) -> tuple[str, str, dict] | None:
    row = db.execute(
        "SELECT run_date,status,result_json FROM fact_extraction_runs WHERE run_date>=? AND run_date<? "
        "ORDER BY run_date DESC LIMIT 1", (_PREFIX, _END),
    ).fetchone()
    return (row[0], row[1], json.loads(row[2] or "{}")) if row else None


def eligible(record, today: str) -> bool:
    return (record is None or record[0] < today or
            (record[0] == today and record[1] == "error" and record[2]["attempt"] < MAX_ATTEMPTS))


def claim(db, now: datetime) -> dict | None:
    """Claim a due attempt atomically. The caller holds the cross-process run lock."""
    with write_transaction(db, scope="claim_file_cleanup") as connection:
        activated = load_state(connection).get("activated_at")
        if not activated or not is_due(connection, now, activated):
            return None
        key = record_key(now.date())
        record = latest(connection)
        if not eligible(record, key):
            return None
        result = record[2] if record and record[0] == key else {}
        result["attempt"] = result.get("attempt", 0) + 1
        save(connection, key, "running", result, now)
        return result


def save(db, key: str, status: str, result: dict, now: datetime) -> None:
    db.execute(
        "INSERT INTO fact_extraction_runs(run_date,status,result_json,ran_at) VALUES (?,?,?,?) "
        "ON CONFLICT(run_date) DO UPDATE SET status=excluded.status,result_json=excluded.result_json,"
        "ran_at=excluded.ran_at",
        (key, status, json.dumps(result, sort_keys=True), now.isoformat()),
    )


def night_label(key: str) -> str:
    return key.removeprefix(_PREFIX)
