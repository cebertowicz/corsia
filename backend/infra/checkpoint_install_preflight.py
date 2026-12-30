"""Read normal checkpoint-install snapshots before the writer starts."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

from infra.database import get_db

logger = logging.getLogger(__name__)


#: (presence line, artifact snapshot JSON, plan status JSON, plan status stamp).
#: Either prepared snapshot is None when it was not prepared, so the writer
#: computes that column inside as before.
InstallPreflight = tuple[str | None, str, str | None, tuple | None]


def prepare_install_preflight(
    checkpoint_id: str,
    installed_at: str,
    db: sqlite3.Connection | None,
    required_record: Callable,
) -> tuple[InstallPreflight | None, Exception | None]:
    """Capture normal-install views, deferring errors until eligibility is known.

    An outer transaction remains authoritative and captures at commit. A
    preflight failure cannot select a stale checkpoint's terminal outcome, so
    the installer replays it only after eligibility is confirmed.
    """
    if db is not None and db.in_transaction:
        # An enclosing transaction remains the atomic snapshot boundary.
        return None, None
    try:
        connection = db if db is not None else get_db()
        record = required_record(connection, checkpoint_id)
        from infra.checkpoint_receipts import _presence_line_at
        from infra.checkpoint_snapshots import capture_artifact_snapshot

        return (
            _presence_line_at(connection, record.thread_id, record.id, installed_at),
            capture_artifact_snapshot(connection, record.thread_id),
            *_plan_status_view(connection, record.thread_id),
        ), None
    except Exception as error:
        return None, error


def _plan_status_view(
    connection: sqlite3.Connection, thread_id: str,
) -> tuple[str | None, tuple | None]:
    """The plan status JSON and its stamp, read in one snapshot off the writer.

    ``plans.status_drain._read_owed`` does the same for the digest: one read
    snapshot (a deferred transaction that takes no write lock) holds the
    projection and the stamp it depends on at one committed state. The writer
    keeps the projection only while its own stamp read is unchanged.

    ``(None, None)``, logged, when the plan read fails the way the in-writer
    capture already degrades on: the writer then computes the status inside
    and stores its own failure marker, so a preflight read failure can neither fail an
    install that succeeds today nor become the preflight error. Any other
    error propagates to the preflight error, replayed only once eligibility
    is confirmed.
    """
    from infra.checkpoint_snapshots import _EXPECTED_CAPTURE_FAILURES, prepared_status_stamp
    from plans.public import PlanActor, read_checkpoint_status, render_status as render

    connection.execute("BEGIN")
    try:
        thread = connection.execute(
            "SELECT user_id, project_id FROM threads WHERE id=?", (thread_id,),
        ).fetchone()
        if thread is None:
            return None, None
        actor = PlanActor(thread_id, str(thread["user_id"]), thread["project_id"])
        try:
            status = read_checkpoint_status(actor=actor, db=connection)
            return (
                render(status) if status is not None else "null",
                prepared_status_stamp(connection, thread_id, status),
            )
        except _EXPECTED_CAPTURE_FAILURES:
            logger.warning(
                "checkpoint plan status not prepared for thread %s; the install builds it"
                " inside its write", thread_id, exc_info=True,
            )
            return None, None
    finally:
        connection.execute("ROLLBACK")



def finish_preflight(
    preflight: InstallPreflight | None,
    record,
    thread_row: sqlite3.Row,
    installed_at: str,
    connection: sqlite3.Connection,
) -> None:
    """Publish the exact presence value frozen before the normal writer."""
    from infra.checkpoint_receipts import publish_install

    model = str(thread_row["model"] or "")
    if preflight is None:
        publish_install(record, model, installed_at, connection)
    else:
        publish_install(
            record, model, installed_at, connection, presence_line=preflight[0],
        )
