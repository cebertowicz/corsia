"""Continue the work of a Turn whose account login ended, on another ready account (#3566).

A login can be found signed out before its Turn settles or after it. Before: the Turn's
terminal queues the continue and its successor claim moves the chat. After: the sign-out
queues it for each chat that login's end stopped, then offers those chats to the idle driver.
Neither queues anything unless rollover is on and another account can take the work now.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from functools import partial

from core.stop_causes import LOGIN_ENDED_REASON
from infra.plan_limit_continue import _queue_continue

_ID_PREFIX = "login-ended-continue:"


def login_ended_message_id(turn_id: str) -> str:
    """Stable id of the one continue input written for a Turn whose login ended."""
    return f"{_ID_PREFIX}{turn_id}"


def queue_ended_login_continue(db: sqlite3.Connection, turn_id: str, thread_id: str) -> bool:
    """Queue the continue of an errored Turn whose account is now signed out; False when it leaves none.

    Each continue needs one more signed-in account, so a chain ends when none is left. A Turn a
    restart ended has its own recovery, and a chat since switched to another vendor, or being
    deleted, is left alone.
    """
    from connections.account_policy import thread_scope
    from connections.account_rollover import rollover_destination
    from connections.vendor_accounts import get_account
    from infra.admission_fence import is_fenced
    from infra.thread_recovery import RESTART_TURN_ERROR
    from infra.vendor_turn_binding import model_vendor
    from llm.model_status import harness_base_row

    turn = db.execute(
        "SELECT a.vendor_account_id AS account_id,t.model FROM active_turns a JOIN threads t ON t.id=a.thread_id "
        "WHERE a.id=? AND a.status='error' AND COALESCE(a.error,'')<>? "
        "AND a.vendor_account_id IS NOT NULL AND t.lifecycle_state='active'",
        (turn_id, RESTART_TURN_ERROR),
    ).fetchone()
    if turn is None or is_fenced(thread_id):
        return False
    account = get_account(str(turn["account_id"]), db=db)
    provider, model = account["provider"], str(turn["model"] or "")
    if account["state"] != "signed_out" or model_vendor(model, db=db) != provider:
        return False
    project = thread_scope(thread_id, db=db)["project_id"]
    if rollover_destination(provider, account["id"], harness_base_row(model, db=db), project,
                            db=db, thread_id=thread_id) is None:
        return False
    _queue_continue(db, turn_id, thread_id, cause=LOGIN_ENDED_REASON, summary=None,
                    message_id=login_ended_message_id(turn_id))
    return True


def login_last_answered(provider: str, account_id: str, *, db: sqlite3.Connection) -> datetime | None:
    """When the account's vendor last answered a usage read; a sign-out clears it, so read it first."""
    from connections.harness_usage import stored_usage
    from connections.usage_verdicts import verdicts
    from connections.usage_windows import parse_time

    usage = stored_usage(provider=provider, account_id=account_id, db=db)
    times = [parse_time(item.get("observed_at")) for item in verdicts(usage).values()] if usage else []
    return max((time for time in times if time is not None), default=None)


#: The latest Turn of each chat bound to the account, where that Turn failed. ``turn_order`` is the
#: row id, so the thread index finds a chat's latest Turn in one seek, however many it ran.
_STOPPED_SQL = (
    "SELECT b.thread_id,t.id AS turn_id,t.ended_at FROM thread_vendor_accounts b "
    "JOIN active_turns t ON t.turn_order=(SELECT MAX(turn_order) FROM active_turns WHERE thread_id=b.thread_id) "
    "WHERE b.account_id=? AND t.status='error'"
)


def _stopped_turns(receipt, answered_at: datetime | None) -> list[tuple[str, str]]:
    """The (chat, Turn) pairs the end of ``receipt``'s login stopped, read without the write lock."""
    from connections.usage_windows import parse_time
    from infra.database import get_db
    from infra.vendor_login import read_turn_receipt

    stopped: list[tuple[str, str]] = []
    with closing(get_db()) as db:
        for row in db.execute(_STOPPED_SQL, (receipt.account_id,)).fetchall():
            ended = parse_time(row["ended_at"])
            if answered_at is not None and ended is not None and ended <= answered_at:
                continue
            if read_turn_receipt(str(row["turn_id"]), db=db) == receipt:
                stopped.append((str(row["thread_id"]), str(row["turn_id"])))
    return stopped


def continue_ended_login(receipt, answered_at: datetime | None) -> None:
    """Continue each chat whose latest Turn failed on the login ``receipt`` names, since it last answered.

    Runs once the sign-out has committed, so a failure here never undoes it. A Turn that failed
    before the login last answered failed for another reason and stays as it is.
    """
    from infra.connection_limit_drive import schedule_limited_heads
    from infra.database import write_transaction
    from infra.write_effects import after_commit

    stopped = _stopped_turns(receipt, answered_at)
    if not stopped:
        return
    queued: list[str] = []
    with write_transaction(None, scope="ended_login_continue") as db:
        for thread_id, turn_id in stopped:
            # The chat may have run again or moved since the read.
            still = db.execute(_STOPPED_SQL + " AND b.thread_id=? AND t.id=?",
                               (receipt.account_id, thread_id, turn_id)).fetchone()
            if still is not None and queue_ended_login_continue(db, turn_id, thread_id):
                queued.append(thread_id)
        if queued:
            after_commit(db, partial(schedule_limited_heads, queued))
