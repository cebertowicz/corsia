"""Whether a script schedule's owner can take its run, and who hears it when the owner is gone."""

from __future__ import annotations

import uuid

from automation import script_schedules as store
from automation.schedules import Schedule
from infra.queries import get_thread, thread_gone_for_good, thread_unavailable_reason

OWNER_GONE_EVENT = "script.owner_gone"


def owner_available(connection, schedule: Schedule, now: str) -> bool:
    """Hold unavailable owners; cancel and report only when they are gone for good."""
    row = get_thread(schedule.thread_id, db=connection)
    if thread_unavailable_reason(row) is None:
        return True
    if thread_gone_for_good(row):
        store.cancel_for_missing_owner(schedule.id, now=now, db=connection)
        _report_owner_gone(connection, schedule, row)
    return False


def _report_owner_gone(connection, schedule: Schedule, row) -> None:
    """Tell the nearest live parent and start it if idle; with none, park it for the workspace health sink."""
    from events import dead_letter
    from events.delivery import enqueue_event_wake, start_idle_after_commit
    from events.health_sink import is_health_sink, resolve_live_health_owner

    chain = [row["parent_thread_id"], row["spawned_by"]] if row is not None else []
    sink = resolve_live_health_owner(chain, db=connection)
    summary = (
        f"Script schedule {schedule.id} was cancelled because its owner "
        f"{schedule.thread_id} is no longer available."
    )
    details = {"schedule_id": schedule.id, "owner": schedule.thread_id}
    if not is_health_sink(sink):
        try:
            enqueue_event_wake(
                sink, OWNER_GONE_EVENT, summary, details,
                message_id=str(uuid.uuid5(
                    uuid.NAMESPACE_URL, f"corsia-script-owner-gone:{schedule.id}",
                )),
                db=connection,
            )
        except ValueError:
            pass
        else:
            start_idle_after_commit(connection, sink)
            return
    dead_letter.park(
        OWNER_GONE_EVENT, {**details, "summary": summary},
        "owner_inactive", schedule.id, db=connection, code_named=True,
    )
