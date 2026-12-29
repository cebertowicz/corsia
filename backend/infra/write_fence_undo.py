"""Take back a provider-write fence whose start is proved to have written nothing."""

from __future__ import annotations

import sqlite3

from core.stop_causes import PLAN_LIMIT_REASON
from infra.app_loop import shutting_down
from infra.database import write_transaction
from infra.delivery_retry import retried_inputs
from infra.input_sequencing import sequence_attempt
from infra.thread_input_types import ClaimedBatch
from infra.vendor_login import without_login_sql


def lift_batch_fence(
    batch: ClaimedBatch,
    *,
    attempt_id: str,
    keep: bool = True,
    may_be_sent: bool = False,
    db: sqlite3.Connection | None = None,
) -> bool:
    """Undo a committed begin that never reached dispatch, keeping the Turn's claim.

    Returns whether the inputs still wait to run. Without ``keep`` an open fence is left for
    the caller to settle; a Stop that already saved is answered either way, unless the
    input ``may_be_sent``: then what the Stop saved stands.
    """
    with write_transaction(db, scope="lift_batch_fence") as connection:
        uncertain = connection.execute(
            "SELECT id,thread_id,active_turn_id FROM messages WHERE delivery_attempt_id=? "
            "AND write_outcome='ambiguous' ORDER BY input_order", (attempt_id,),
        ).fetchall()
        if uncertain:
            return not may_be_sent and settle_proved_unwritten(connection, uncertain)
        if not keep:
            return False
        lifted = connection.execute(
            "UPDATE messages SET delivery_attempt_id=NULL,write_started_at=NULL "
            "WHERE thread_id=? AND active_turn_id=? AND delivery_attempt_id=? "
            "AND delivery_state='queued' AND write_outcome IS NULL",
            (batch.thread_id, batch.turn_id, attempt_id),
        ).rowcount
        if lifted not in (0, len(batch.items)):
            raise RuntimeError(f"input write fence changed before lift: {attempt_id}")
    return True


def settle_proved_unwritten(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> bool:
    """Replace a Stop's "maybe written" once the start proves it wrote nothing; whether it is queued again.

    The Stop had only the open fence to go by. The input now ends as any unwritten
    input of that Turn does: back in the queue after a plan limit or a shutdown, otherwise
    cancelled. A shutdown's cancel stores no reason; a person's Stop does, and still cancels.
    It returns as if never tried, on the thread's current model: the Turn's end may have
    committed a model switch, and a queued input for the old one would block all after it.
    An input the person has retried meanwhile stays as the Stop left it: its copy runs instead.
    """
    turn = db.execute("SELECT status,error FROM active_turns WHERE id=?", (rows[0]["active_turn_id"],)).fetchone()
    if turn is not None and (
        turn["error"] == PLAN_LIMIT_REASON or (tuple(turn) == ("cancelled", None) and shutting_down())
    ):
        retried = retried_inputs(db, [str(row["id"]) for row in rows])
        db.executemany(
            f"UPDATE messages SET metadata={without_login_sql()},active_turn_id=NULL,delivery_attempt_id=NULL,"
            "write_started_at=NULL,write_outcome=NULL,delivery_state='queued',delivery_error=NULL,seq=NULL,"
            "(target_model,target_execution_epoch)="
            "(SELECT model,execution_epoch FROM threads WHERE id=messages.thread_id),"
            "delivery_revision=delivery_revision+1 WHERE id=?",
            [(row["id"],) for row in rows if row["id"] not in retried],
        )
        # The Turn that ended has already chosen what runs next, without this input.
        from events.delivery import start_idle_after_commit

        start_idle_after_commit(db, rows[0]["thread_id"])
        return True
    sequence_attempt(db, rows, state="cancelled", outcome="proved_no_write", error=None)
    return False
