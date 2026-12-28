"""Passive connected-app state notices for threads reached by an app."""

import sqlite3

from connections.app_reach import AppReach, _reach
from infra.database import write_transaction

def append_app_notice(
    app_id: str,
    summary: str,
    *,
    db: sqlite3.Connection,
    state: str | None = None,
    reach_before: AppReach | None = None,
    reach_after: AppReach | None = None,
    removed: bool = False,
) -> None:
    """Journal one app state change once; each chat decides concern when it reads.

    The row carries the before and after reach snapshots this call has, so a
    chat's digest applies the availability rule to it: without a ``before``
    snapshot the chat is reached by ``after``; with one, the chat's
    reachability differs between the two snapshots. That lets a project that
    remains on avoid an irrelevant notice while both sides of a removal hear
    it, at one row's cost whatever the chat count. Nothing is written when
    neither snapshot exists.
    """
    before = reach_before
    after = None if removed else reach_after or _reach(app_id, db=db)
    if before is None and after is None:
        return
    from infra.passive_changes import append_change

    details: dict[str, object] = {"path": f"connected_apps/{app_id}", "app_id": app_id}
    if state is not None:
        details["state"] = state
    if before is not None:
        details["reach_before"] = before.as_dict()
    if after is not None:
        details["reach_after"] = after.as_dict()
    append_change(
        db,
        object_kind="connected_app",
        object_id=app_id,
        change_kind="updated",
        summary=summary,
        details=details,
    )


def record_runtime_app_state(app_id: str, state: dict[str, object]) -> None:
    """Atomically journal one live runtime state once for every chat to read."""
    from infra.database import get_db

    db = get_db()
    try:
        with write_transaction(db, scope="connected_app_runtime_notice") as conn:
            row = conn.execute("SELECT name FROM connected_apps WHERE id=?", (app_id,)).fetchone()
            if row is None:
                return
            name = row["name"]
            app_state = state.get("state")
            tool_count = state.get("tool_count")
            if not isinstance(name, str) or not isinstance(app_state, str):
                return
            suffix = f" ({tool_count} actions)" if app_state == "working" and isinstance(tool_count, int) else ""
            append_app_notice(
                app_id,
                f"{name}: {app_state}{suffix}",
                db=conn,
                state=app_state,
            )
    finally:
        db.close()
