"""Continue the work of a Turn whose account login ended, on another ready account (#3566).

A login can be found signed out before its Turn settles or after it. Before: the Turn's
terminal queues the continue and its successor claim moves the chat. After: the sign-out
queues it for each chat that login's end stopped, then offers those chats to the idle driver.
Neither queues anything unless rollover is on and another account can take the work now.
"""

from __future__ import annotations

import sqlite3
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
    restart ended has its own recovery, and a chat since switched to another vendor is left alone.
    """
    from connections.account_policy import thread_scope
    from connections.account_rollover import rollover_destination
    from connections.vendor_accounts import get_account
    from infra.thread_recovery import RESTART_TURN_ERROR
    from infra.vendor_turn_binding import model_vendor
    from llm.model_status import harness_base_row

    turn = db.execute(
        "SELECT a.vendor_account_id AS account_id,t.model FROM active_turns a JOIN threads t ON t.id=a.thread_id "
        "WHERE a.id=? AND a.status='error' AND COALESCE(a.error,'')<>? "
        "AND a.vendor_account_id IS NOT NULL AND t.lifecycle_state='active'",
        (turn_id, RESTART_TURN_ERROR),
    ).fetchone()
    if turn is None:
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


def continue_ended_login(receipt, answered_at: datetime | None) -> None:
    """Continue each chat whose latest Turn failed on the login ``receipt`` names, since it last answered.

    Runs once the sign-out has committed, so a failure here never undoes it. A Turn that failed
    before the login last answered failed for another reason and stays as it is.
    """
    from connections.usage_windows import parse_time
    from infra.connection_limit_drive import schedule_limited_heads
    from infra.database import write_transaction
    from infra.vendor_login import read_turn_receipt
    from infra.write_effects import after_commit

    queued: list[str] = []
    with write_transaction(None, scope="ended_login_continue") as db:
        bound = db.execute("SELECT thread_id FROM thread_vendor_accounts WHERE account_id=?",
                           (receipt.account_id,)).fetchall()
        for row in bound:
            thread_id = str(row["thread_id"])
            turn = db.execute("SELECT id,status,ended_at FROM active_turns WHERE thread_id=? "
                              "ORDER BY turn_order DESC LIMIT 1", (thread_id,)).fetchone()
            if turn is None or turn["status"] != "error":
                continue
            ended = parse_time(turn["ended_at"])
            if answered_at is not None and ended is not None and ended <= answered_at:
                continue
            if read_turn_receipt(str(turn["id"]), db=db) != receipt:
                continue
            if queue_ended_login_continue(db, str(turn["id"]), thread_id):
                queued.append(thread_id)
        if queued:
            after_commit(db, partial(schedule_limited_heads, queued))
