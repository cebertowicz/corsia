"""The one continue input a Turn's terminal cause leaves behind.

An error that leaves none withdraws the unread plan liveness reminder instead.

Six causes share it: CORSIA's own plan-limit Stop (#2477 amendment 12), a
vendor's usage-limit refusal, a login that ended
(``infra.ended_login_continue``), and three re-runs: a harness provider refusing the
Turn for size, Claude Code reporting its login failed while it still
answers, and a fault of CORSIA's own ending a Claude Code Turn (#1853).
Written inside the terminal transaction, before the successor claim,
so the claim rolls it to a usable account or the held scope keeps it queued
until the limit is lifted; a size refusal's successor starts in a fresh session
whose boundary folds what no longer fits. A re-run answers for its Turn, so the
Turn's failure notice is written only if the re-run fails before it runs.
"""

from __future__ import annotations

import sqlite3

from core.stop_causes import (
    CLAUDE_LOGIN_RACE_REASON, CONTEXT_OVERFLOW_REASON, CORSIA_FAULT_REASON, LOGIN_ENDED_REASON,
    PLAN_LIMIT_REASON, VENDOR_LIMIT_REFUSAL_REASON, ClaudeLoginRaceEnd, ContextOverflowEnd, CorsiaFaultEnd, PlanLimitStop,
)

#: The transcript chip line for the continue input (approved copy).
CONTINUE_CHIP = "Resumed after plan limit pause"
_CONTENT = (
    "CORSIA paused your previous turn because the plan limit was reached and "
    "spending past it is off. Continue the work that turn was doing."
)
_VENDOR_CONTENT = (
    "CORSIA stopped your previous turn because its account reached a usage limit. "
    "Continue the work that turn was doing."
)
_LOGIN_ENDED_CONTENT = (
    "Your previous turn ended because its account was signed out. "
    "Continue the work that turn was doing."
)
_OVERFLOW_CONTENT = (
    "The provider refused your previous turn because the chat no longer fit its "
    "context window. Continue the work that turn was doing."
)
_LOGIN_RACE_CONTENT = (
    "Your previous turn ended when Claude Code briefly reported its login as failed; "
    "the login still works. Continue the work that turn was doing."
)
_CORSIA_FAULT_CONTENT = (
    "CORSIA ended your previous turn on an internal error of its own. "
    "Continue the work that turn was doing."
)
_CONTENT_BY_CAUSE = {
    PLAN_LIMIT_REASON: _CONTENT,
    VENDOR_LIMIT_REFUSAL_REASON: _VENDOR_CONTENT,
    LOGIN_ENDED_REASON: _LOGIN_ENDED_CONTENT,
    CONTEXT_OVERFLOW_REASON: _OVERFLOW_CONTENT,
    CLAUDE_LOGIN_RACE_REASON: _LOGIN_RACE_CONTENT,
    CORSIA_FAULT_REASON: _CORSIA_FAULT_CONTENT,
}


_CONTINUE_ID_PREFIX = "overage-continue:"
#: The re-run input's id prefix by cause.
_RERUN_ID_PREFIX = {
    CONTEXT_OVERFLOW_REASON: "overflow-continue:",
    CLAUDE_LOGIN_RACE_REASON: "login-race-continue:",
    CORSIA_FAULT_REASON: "corsia-fault-continue:",
}
#: The held notice's id prefix by cause, written when that cause's re-run is refused.
_UNANSWERED_ID_PREFIX = {
    CONTEXT_OVERFLOW_REASON: "overflow-unanswered:",
    CLAUDE_LOGIN_RACE_REASON: "login-race-unanswered:",
    CORSIA_FAULT_REASON: "corsia-fault-unanswered:",
}


def continue_message_id(turn_id: str) -> str:
    """Stable id of the one continue input written for a limit-stopped turn."""
    return f"{_CONTINUE_ID_PREFIX}{turn_id}"


def rerun_message_id(cause: str, turn_id: str) -> str:
    """Stable id of the one re-run input written for a Turn that ended on ``cause``."""
    return f"{_RERUN_ID_PREFIX[cause]}{turn_id}"


def _rerun_of(message_id: str) -> tuple[str, str] | None:
    """``(cause, re-run Turn id)`` of a re-run input id, else None."""
    for cause, prefix in _RERUN_ID_PREFIX.items():
        if message_id.startswith(prefix):
            return cause, message_id[len(prefix):]
    return None


def _turn_starting_input_queued(db: sqlite3.Connection, thread_id: str) -> bool:
    from infra.thread_input_rows import starts_turn

    rows = db.execute(
        "SELECT role,metadata FROM messages WHERE thread_id=? AND delivery_state='queued' "
        "AND active_turn_id IS NULL AND input_order IS NOT NULL",
        (thread_id,),
    ).fetchall()
    return any(starts_turn(row) for row in rows)


def queue_plan_limit_continue(db: sqlite3.Connection, turn_id: str, thread_id: str) -> None:
    """Queue the continue input for a Turn CORSIA stopped at the plan limit with overage off."""
    _queue_continue(db, turn_id, thread_id, cause=PLAN_LIMIT_REASON, summary=CONTINUE_CHIP)


def _queue_continue(
    db: sqlite3.Connection, turn_id: str, thread_id: str, *, cause: str, summary: str | None,
    message_id: str | None = None,
) -> None:
    """Queue one system continue input unless real input already restarts the thread.

    A held prefix is delivered as one batch, so a continue input beside real
    input adds nothing. The deterministic id makes a second Stop a duplicate.
    """
    if _turn_starting_input_queued(db, thread_id):
        return
    from infra.input_admission import accept_thread_input

    metadata = {
        "type": "context_event",
        "event_type": cause,
        "event_disposition": "wake",
        "sender_kind": "system",
        "cause": cause,
        "stopped_turn_id": turn_id,
    }
    if summary is not None:
        metadata["summary"] = summary
    accept_thread_input(
        thread_id,
        role="system",
        content=_CONTENT_BY_CAUSE[cause],
        intent="apply_now",
        message_id=message_id or continue_message_id(turn_id),
        metadata=metadata,
        delivery_options={"native_mode": "event", "attachments": []},
        db=db,
    )


def _repeats_refusal_on_same_login(db: sqlite3.Connection, turn_id: str) -> bool:
    """True when a continue started this Turn on the very login its stopped Turn was refused on.

    Admission judged that login usable and the vendor refused it again, so a
    further continue would only cycle: the thread stops visibly instead. A
    refusal on a different login (a rollover moved the work) is not a repeat.
    """
    from infra.vendor_login import read_turn_receipt

    row = db.execute(
        "SELECT json_extract(metadata,'$.stopped_turn_id') AS stopped FROM messages "
        "WHERE active_turn_id=? AND id LIKE ?",
        (turn_id, f"{_CONTINUE_ID_PREFIX}%"),
    ).fetchone()
    if row is None or row["stopped"] is None:
        return False
    refused = read_turn_receipt(str(row["stopped"]), db=db)
    return refused is not None and refused == read_turn_receipt(turn_id, db=db)


def _refusal_chain_reached_account_cap(db: sqlite3.Connection, turn_id: str) -> bool:
    """Bound one uninterrupted refusal chain to one continue per account of its provider.

    The chain counts the original Turn, so N accounts allow N continues: the
    last one is held when every account is limited and resumes at the reset.
    """
    from connections.account_policy import thread_scope
    from connections.account_rollover import rollover_accounts
    from connections.provider_policy import effective_policy
    from connections.vendor_accounts import get_account
    from infra.vendor_login import read_turn_receipt

    receipt = read_turn_receipt(turn_id, db=db)
    if receipt is None:
        return True
    provider = str(get_account(receipt.account_id, db=db)["provider"])
    turn = db.execute("SELECT thread_id FROM active_turns WHERE id=?", (turn_id,)).fetchone()
    if turn is None:
        return True
    project = thread_scope(str(turn["thread_id"]), db=db)["project_id"]
    accounts = rollover_accounts(provider, project, effective_policy(project, provider, db=db), db=db)
    if accounts is None:
        return False
    cap = len(accounts)
    previous = turn_id
    seen: set[str] = set()
    count = 0
    while previous not in seen:
        seen.add(previous)
        count += 1
        row = db.execute(
            "SELECT json_extract(metadata,'$.stopped_turn_id') AS stopped FROM messages "
            "WHERE active_turn_id=? AND id LIKE ?",
            (previous, f"{_CONTINUE_ID_PREFIX}%"),
        ).fetchone()
        if row is None or row["stopped"] is None:
            break
        previous = str(row["stopped"])
    return count > cap


def queue_limit_refusal_continue(db: sqlite3.Connection, turn_id: str, thread_id: str) -> None:
    """Queue the continue input for a Turn whose account the vendor refused for a usage limit.

    The caller has the account recorded limited, so the successor claim either
    rolls the continue to a usable sibling account or holds it on the limit.
    """
    if _repeats_refusal_on_same_login(db, turn_id) or _refusal_chain_reached_account_cap(db, turn_id):
        return
    _queue_continue(db, turn_id, thread_id, cause=VENDOR_LIMIT_REFUSAL_REASON, summary=CONTINUE_CHIP)


def rerun_queued(turn_id: str, *, db: sqlite3.Connection | None = None) -> bool:
    """True when the Turn left its re-run: its notice then waits on that run."""
    from infra.database import get_db

    ids = tuple(rerun_message_id(cause, turn_id) for cause in _RERUN_ID_PREFIX)
    return (db or get_db()).execute(
        f"SELECT 1 FROM messages WHERE id IN ({','.join('?' * len(ids))})", ids,
    ).fetchone() is not None


def queue_rerun(db: sqlite3.Connection, turn_id: str, thread_id: str, cause: str) -> None:
    """Queue the one re-run of a Turn that ended on ``cause``; never for a Turn that is itself a re-run.

    A re-run that fails again ends visibly: another run would only repeat it.
    """
    patterns = tuple(f"{prefix}%" for prefix in _RERUN_ID_PREFIX.values())
    rerun = db.execute(
        "SELECT 1 FROM messages WHERE active_turn_id=? AND ("
        + " OR ".join("id LIKE ?" for _ in patterns) + ")",
        (turn_id, *patterns),
    ).fetchone()
    if rerun is None:
        _queue_continue(
            db, turn_id, thread_id, cause=cause,
            message_id=rerun_message_id(cause, turn_id), summary=None,
        )


def _held_notice_metadata(cause: str, model: str | None, error: str) -> dict:
    """The metadata the Turn's own failure notice would have carried."""
    from llm.error_cause import cause_fields, cause_kind

    if cause == CONTEXT_OVERFLOW_REASON:
        return {
            "type": "llm_error", "model": model,
            "cause": "context_window_exceeded", "cause_kind": cause_kind("context_window_exceeded"),
        }
    if cause == CORSIA_FAULT_REASON:
        # The process-exit notice ``surface_exit_error`` would have written.
        return {
            "cc": True, "type": "cc_error", "event_type": "harness.error", "harness": "claude-code",
            **cause_fields("claude-code", "process_exited", error),
        }
    return {
        "cc": True, "type": "cc_error", "event_type": "harness.error", "harness": "claude-code",
        **cause_fields("claude-code", None, error, model=model, login_answered=True),
    }


def record_unanswered_rerun(db: sqlite3.Connection, message_id: str) -> None:
    """Write the re-run Turn's notice once its re-run input ended failed.

    The failed Turn wrote no notice because its re-run would answer; a re-run
    refused before it ran answers nothing, so the notice the Turn held back is
    written now, in the settlement's transaction. The continue input itself
    stays undrawn.
    """
    rerun = _rerun_of(message_id)
    if rerun is None:
        return
    cause, turn_id = rerun
    notice_id = f"{_UNANSWERED_ID_PREFIX[cause]}{turn_id}"
    if db.execute("SELECT 1 FROM messages WHERE id=?", (notice_id,)).fetchone():
        return
    turn = db.execute(
        "SELECT thread_id,model,error FROM active_turns WHERE id=?", (turn_id,),
    ).fetchone()
    if turn is None or not turn["error"]:
        # Raising here would undo the settlement and leave the input queued.
        from loguru import logger

        logger.error("re-run turn {} has no recorded error; no notice written", turn_id)
        return
    from infra.queries import insert_message
    from infra.turn_errors import insert_turn_error

    insert_turn_error(
        insert_message, str(turn["thread_id"]), str(turn["error"]),
        _held_notice_metadata(cause, turn["model"], str(turn["error"])),
        turn_id=turn_id, msg_id=notice_id, db=db,
    )


def unanswered_rerun_notices(message_ids: tuple[str, ...]) -> list[tuple[str, str]]:
    """(thread, notice) for each failed re-run in ``message_ids`` whose notice was written."""
    from infra.database import get_db

    found: list[tuple[str, str]] = []
    for message_id in message_ids:
        rerun = _rerun_of(message_id)
        if rerun is None:
            continue
        notice_id = f"{_UNANSWERED_ID_PREFIX[rerun[0]]}{rerun[1]}"
        row = get_db().execute("SELECT thread_id FROM messages WHERE id=?", (notice_id,)).fetchone()
        if row is not None:
            found.append((str(row["thread_id"]), notice_id))
    return found


def queue_continue_or_withdraw_wake(
    db: sqlite3.Connection, turn_id: str, thread_id: str, *,
    outcome: str, error: object, limit_recorded: bool, user_stop: bool = False,
) -> None:
    """Queue the continue input a Turn's terminal cause leaves behind, if it leaves one.

    A user's Stop leaves none and ends the plan liveness reminder, armed or queued.

    Any other error leaves none and withdraws the plan liveness reminder the
    Turn never read (``plan_liveness_terminal.withdraw_unread_wake``), so it
    cannot start the successor before the backoff.
    """
    if user_stop:
        from automation.plan_liveness import cancel_plan_wake
        from infra.queued_input_settlement import cancel_queued_liveness_wakes

        cancel_plan_wake(thread_id, db=db)
        cancel_queued_liveness_wakes(db, thread_id)
    elif outcome == "cancelled" and isinstance(error, PlanLimitStop):
        queue_plan_limit_continue(db, turn_id, thread_id)
    elif outcome == "error" and limit_recorded:
        queue_limit_refusal_continue(db, turn_id, thread_id)
    elif outcome == "error" and isinstance(error, (ContextOverflowEnd, ClaudeLoginRaceEnd, CorsiaFaultEnd)):
        queue_rerun(db, turn_id, thread_id, error.cause)
    elif outcome == "error":
        from automation.plan_liveness_terminal import withdraw_unread_wake
        from infra.ended_login_continue import queue_ended_login_continue

        if not queue_ended_login_continue(db, turn_id, thread_id):
            withdraw_unread_wake(db, thread_id, error=error)
