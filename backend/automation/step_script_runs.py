"""Claims and terminal settlement for scripts that settle workflow steps."""

from __future__ import annotations

from dataclasses import dataclass

from automation import script_schedules as store
from automation.schedules import Schedule, get
from infra.database import write_transaction
from infra.queries import get_thread, thread_gone_for_good, thread_unavailable_reason


@dataclass(frozen=True)
class StepRun:
    run_id: str
    stdin: bytes

    @property
    def key(self) -> str:
        return f"step:{self.run_id}"


def end(connection, run_id: str, *, verdict: dict[str, str] | None = None,
        cause: str | None = None, package_wide: bool = False) -> bool:
    """Settle exactly once, in the same write as the plan owner's callback.

    The row is deleted: its outcome and cause live on the plan's events, and nothing reads it after.
    """
    import plans.public

    row = connection.execute(
        "SELECT node_id, attempt_id FROM step_script_runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        return False
    connection.execute("DELETE FROM step_script_runs WHERE run_id = ?", (run_id,))
    # The sweep that ran the script drives only the script's owner; whoever the settlement woke is driven here.
    woken: list[str] = []
    with plans.public.collect_wake_recipients(connection, woken):
        plans.public.settle_step_from_script(
            connection, node_id=row["node_id"], attempt_id=row["attempt_id"], run_id=run_id,
            verdict=verdict["result"] if verdict else None,
            findings=verdict["findings"] if verdict else None,
            version=verdict["version"] if verdict else None, cause=cause, package_wide=package_wide,
        )
    plans.public.drive_after_commit(connection, woken)
    return True


def claim(now: str, capacity: int, live_keys: set[str], db) -> list[tuple[Schedule, StepRun]]:
    """End lost runs and claim available queued runs under their schedule's claim.

    A run is held by a pause of the plan that owns its step, not by a pause of
    the agent that registered the script.
    """
    from plans.public import node_owner_thread, thread_paused_since

    claimed: list[tuple[Schedule, StepRun]] = []
    with write_transaction(db, scope="step_script_claim") as connection:
        for row in connection.execute("SELECT run_id FROM step_script_runs WHERE state = 'running'").fetchall():
            if f"step:{row['run_id']}" not in live_keys:
                end(connection, row["run_id"], cause="stopped")
        if capacity <= 0:
            return claimed
        rows = connection.execute(
            "SELECT * FROM step_script_runs WHERE state = 'queued' ORDER BY created_at, run_id"
        ).fetchall()
        for row in rows:
            if len(claimed) >= capacity:
                break
            try:
                schedule = get(row["script_id"], db=connection)
            except KeyError:
                schedule = None
            owner = get_thread(row["thread_id"], db=connection)
            if schedule is None or schedule.state != "active" or thread_gone_for_good(owner):
                end(connection, row["run_id"], cause=f"script_refused:{row['script_id']}", package_wide=True)
                continue
            if thread_unavailable_reason(owner) is not None:
                continue
            owner_thread = node_owner_thread(row["node_id"], db=connection)
            if owner_thread is not None and thread_paused_since(connection, owner_thread) is not None:
                continue
            if not store.claim_for_rule(schedule.id, now, db=connection):
                continue
            connection.execute(
                "UPDATE step_script_runs SET state = 'running', started_at = ?, stdin = NULL WHERE run_id = ?",
                (now, row["run_id"]),
            )
            claimed.append((schedule, StepRun(row["run_id"], row["stdin"])))
    return claimed
