"""Stop and retire workers when a workflow run closes."""

from loguru import logger

from infra.database import TransactionOwnershipError
from infra.write_effects import after_commit_merged

_WORKER_STOPS = object()  # one merged stop call per transaction


def _submit_worker_stops(stops: list[tuple[str, str]]) -> None:
    if not stops:
        return
    import infra.app_loop as app_loop

    async def stop_all() -> None:
        from ws.stop_control import stop_turn_for_cause

        for sid, turn_id in stops:
            await stop_turn_for_cause(sid, turn_id, plan_limit=False)

    try:
        app_loop.submit(stop_all())
    except app_loop.AppLoopUnavailable:
        logger.debug("worker stop left unsent: app loop unavailable")


def stop_worker_turn(db, sid: str, *, reason: str) -> bool:
    """Schedule a stop of the current turn after the caller's write succeeds."""
    if not db.in_transaction:
        raise TransactionOwnershipError("stop_worker_turn requires a write transaction")
    row = db.execute(
        "SELECT id FROM active_turns WHERE thread_id = ? AND status = 'running' "
        "ORDER BY turn_order DESC LIMIT 1", (sid,),
    ).fetchone()
    stops = [] if row is None else [(sid, str(row["id"]))]
    if stops:
        after_commit_merged(db, _WORKER_STOPS, stops, _submit_worker_stops)
    return bool(stops)


def end_worker(db, sid: str, *, reason: str) -> bool:
    """Stop and archive a spawned non-roster worker within the caller's write."""
    from core.thread_lifecycle_workers import _retire_worker

    row = db.execute("SELECT spawned_by, agent_enabled FROM threads WHERE id = ?", (sid,)).fetchone()
    if row is None or row["spawned_by"] is None or row["agent_enabled"]:
        return False
    stopped = stop_worker_turn(db, sid, reason=reason)
    archived = _retire_worker(db, sid, archived_reason="run_closed", withdraw_reason=reason, now=None)
    return bool(archived) or stopped
