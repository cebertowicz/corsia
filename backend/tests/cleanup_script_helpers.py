"""Scripts registered to run, for the cleanup's tests: through the store's own functions."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from automation import script_schedules as store


def register_script(db, thread_id: str, path: Path, *, cadence: int | None = 3600) -> str:
    """Register an active script; without a ``cadence`` only an event rule or a plan step starts it.

    Its hash is made up, because a removal may hold the file aside at that moment.
    """
    schedule = store.create_script(
        thread_id, "__workspace__", script_path=path, script_sha256="0" * 64, cadence_seconds=cadence,
        series=[], timeout_seconds=60, now=datetime.now(timezone.utc).isoformat(), db=db)
    db.commit()
    return schedule.id


def pause_script(db, schedule_id: str, at: datetime) -> None:
    store.stop_runs(schedule_id, status="hash_mismatch", error="changed on disk", now=at.isoformat(), db=db)
    db.commit()
