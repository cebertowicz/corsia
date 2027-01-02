"""One opt-in account-limit move before the canonical unwritten FIFO claim."""
from __future__ import annotations

import json
import uuid
from functools import partial

from connections.account_policy import account_reason, chosen_account_id, thread_scope
from connections.account_receipts import account_receipt
from connections.harness_usage import stored_usage
from connections.provider_policy import effective_policy, ordered_accounts
from connections.vendor_accounts import get_account


NOT_PERMITTED = 'account_project_denied'
LOGIN_UNVERIFIED = 'account_login_unverified'
SIGNED_OUT = 'account_signed_out'


def check_failed_account(account, reason: str | None) -> bool:
    """Whether this account's own login check failed for the login it holds now.

    Readiness answers ``account_login_unverified`` only while a completed check failed, so the
    move paths ask the same fact rather than a reason string alone.
    """
    from connections.account_evidence import current_check

    return (reason == LOGIN_UNVERIFIED
            and (check := current_check(account)) is not None and check.get('ok') is not True)


def _decision(account, base, project, *, db) -> dict | None:
    """The account's one per-account decision for the model, or ``None`` with no login to fence.

    A destination is ``ready`` and its vendor has said ``allowed``: a move never rests on unknown usage.
    """
    from llm.account_catalog import account_model_status

    if base is None or account_receipt(account) is None:
        return None
    return account_model_status(account, base, project_ids=[project], db=db, move=True)


def rollover_accounts(provider: str, project: str | None, policy: dict, *, db) -> list[str] | None:
    """The permitted signed-in accounts, or ``None`` when rollover is off."""
    if not policy['rollover']:
        return None

    return [item['id'] for item in ordered_accounts(provider, policy, db=db)
            if item['state'] == 'signed_in']


def rollover_destination(
    provider: str,
    source_id: str | None,
    base: dict | None,
    project: str | None,
    *,
    db,
    thread_id: str | None = None,
    counts: dict[str, int] | None = None,
) -> str | None:
    """Return the least-assigned eligible destination for an opt-in rollover.

    Explicit choices do not reach this path. When no destination qualifies,
    schedule usage reads for otherwise-ready unread accounts; an allowed read
    offers held heads again through ``offer_destination``.
    """
    destination, unread = _scan(provider, source_id, base, project, db=db, thread_id=thread_id, counts=counts)
    if destination is None:
        from connections.harness_usage_check import schedule_account_check

        for identity in unread:
            schedule_account_check(provider, identity)
    return destination


def awaits_usage_read(provider: str, source_id: str | None, base: dict | None, project: str | None, *, db) -> bool:
    """Whether rollover has no destination only because a ready candidate's usage is unread.

    ``rollover_destination`` asks for those reads; one that reads allowed is the destination.
    """
    destination, unread = _scan(provider, source_id, base, project, db=db)
    return destination is None and bool(unread)


def _scan(provider, source_id, base, project, *, db, thread_id=None, counts=None) -> tuple[str | None, list[str]]:
    """The least-assigned destination and otherwise-ready unread candidates."""
    from llm.model_status import USAGE_LIMITED

    policy = effective_policy(project, provider, db=db)
    permitted = rollover_accounts(provider, project, policy, db=db)
    if base is None or not permitted or source_id is None:
        return None, []
    if source_id in permitted:
        source = get_account(source_id, db=db)
        from llm.account_catalog import account_model_status

        reason = account_model_status(source, base, project_ids=[project], db=db)['status_reason']
        # A login whose own check failed has no reset to wait for either: its threads move too.
        if reason != USAGE_LIMITED and not check_failed_account(source, reason):
            return None, []
        candidates = [identity for identity in permitted if identity != source_id]
    else:
        candidates = permitted
    unread: list[str] = []
    eligible = []
    for identity in candidates:
        account = get_account(identity, db=db)
        decision = _decision(account, base, project, db=db)
        if decision is None or decision['status'] != 'ready':
            continue
        if decision['usage']['state'] == 'allowed':
            eligible.append(account)
        else:
            unread.append(identity)
    if not eligible:
        return None, unread
    from connections.account_spread import ranked_accounts

    user_id = thread_scope(thread_id, db=db)['user_id'] if thread_id else None
    return ranked_accounts(eligible, provider, user_id=user_id, db=db, counts=counts)[0]['id'], unread


def movable_hold(thread_id: str, model: str, reason: str | None, *, db) -> bool:
    """Whether a hold is a source rollover can take over: the project's denial, a failed login
    check, or a bound account that is signed out.

    A signed-out login is the failed check's definite answer (the check signs it out), so it has
    no reset to wait for either. The claim may plan a move after its pause and plan guards; any
    other hold, or rollover off, keeps the input queued as before.
    """
    if reason not in (NOT_PERMITTED, LOGIN_UNVERIFIED, SIGNED_OUT):
        return False
    from infra.vendor_turn_binding import model_vendor

    provider = model_vendor(model, db=db)
    if provider is None or not effective_policy(thread_scope(thread_id, db=db)['project_id'],
                                                provider, db=db)['rollover']:
        return False
    if reason == NOT_PERMITTED:
        return True
    source_id = chosen_account_id(thread_id, provider, db=db)
    if source_id is None:
        return False
    source = get_account(source_id, db=db)
    if reason == SIGNED_OUT:
        return source['state'] == 'signed_out'
    return check_failed_account(source, reason)


def _move_observation(source, reason: str | None, receipt, *, provider: str, project, model: str,
                      db) -> tuple[dict, dict, str] | None:
    """Why the bound account is left, as ``(limit, observation, move_reason)``, or ``None`` for no move.

    The observation anchors replay, so the same cause moves a head once.
    """
    if reason == SIGNED_OUT and receipt is None:
        # A signed-out login has no receipt: the sign-out's own lifecycle revision anchors replay,
        # so the same sign-out moves a head once and a later sign-in and sign-out can move it again.
        return {'resets_at': None}, {'reason': reason}, SIGNED_OUT
    if receipt is None:
        return None
    if reason == NOT_PERMITTED:
        # Policy denial has no usage limit to anchor on, so the policy revision does.
        observation = {'reason': reason, 'policy_revision': effective_policy(project, provider, db=db)['revision']}
        return {'resets_at': None}, observation, 'account_not_permitted'
    if check_failed_account(source, reason):
        # The account's own check did not prove its login: the check's own observation and fence
        # anchor replay, so a re-run of the same failed check cannot move the head twice.
        from connections.account_evidence import current_check

        check = current_check(source)
        observation = {'reason': reason, 'observed_at': check.get('observed_at'), 'receipt': check.get('receipt')}
        return {'resets_at': None}, observation, LOGIN_UNVERIFIED
    if reason:
        return None
    from connections.harness_usage import _now
    from connections.usage_verdicts import effective_verdict

    usage = stored_usage(provider=provider, account_id=source['id'], db=db)
    limit = effective_verdict(usage, model, _now(), provider).blocking
    if limit is None or not limit.get('observed_at'):
        return None
    observation = {key: limit.get(key) for key in ('state', 'observed_at', 'source', 'scope_model', 'reason', 'resets_at')}
    return limit, observation, 'account_limit'


def _unused_move_id(thread_id: str, source_id: str, cause: list, *, db) -> str | None:
    """The receipt id for leaving ``source_id`` over ``cause``, or ``None`` when that move was already made.

    A pick that put the chat back on the account after that move is a new binding, so it allows one more.
    """
    def move_id(parts: list) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, 'corsia-account-limit:' + json.dumps(parts, sort_keys=True)))

    def made(identity: str):
        return db.execute('SELECT seq FROM messages WHERE id=?', (identity,)).fetchone()

    first = move_id(cause)
    left = made(first)
    if left is None:
        return first
    pick = db.execute(
        "SELECT id FROM messages WHERE thread_id=? AND seq>? AND role='system' AND json_valid(metadata) "
        "AND json_extract(metadata,'$.type')='account_switch' AND json_extract(metadata,'$.reason')='account_pinned' "
        "AND json_extract(metadata,'$.to_account_id')=? ORDER BY seq DESC LIMIT 1",
        (thread_id, left['seq'], source_id),
    ).fetchone()
    if pick is None:
        return None
    again = move_id([*cause, pick['id']])
    return None if made(again) else again


def plan_rollover(thread_id: str, *, eligible_rows, db) -> dict | None:
    """Read a replay-safe rollover move plan without changing queue or binding state."""
    from infra.model_switch_inputs import switch_can_commit
    from infra.vendor_turn_binding import model_vendor

    row = db.execute('SELECT model,execution_epoch,switch_operation_id,switch_status,lifecycle_state FROM threads WHERE id=?',
                     (thread_id,)).fetchone()
    if row is None or row['lifecycle_state'] != 'active' or switch_can_commit(row) or db.execute(
            "SELECT 1 FROM active_turns WHERE thread_id=? AND status IN ('running','waiting_retry')", (thread_id,)).fetchone():
        return None
    eligible_ids = [str(item['id']) for item in eligible_rows]
    if not eligible_ids or len(set(eligible_ids)) != len(eligible_ids):
        return None
    placeholders = ','.join('?' for _ in eligible_ids)
    valid_rows = db.execute(
        f"SELECT COUNT(*) FROM messages WHERE thread_id=? AND id IN ({placeholders}) "
        "AND input_order IS NOT NULL AND delivery_state='queued' AND active_turn_id IS NULL "
        "AND write_started_at IS NULL AND delivery_attempt_id IS NULL "
        "AND (write_outcome IS NULL OR write_outcome='proved_no_write') "
        "AND target_model=? AND target_execution_epoch=?",
        (thread_id, *eligible_ids, row['model'], row['execution_epoch']),
    ).fetchone()[0]
    if valid_rows != len(eligible_ids):
        return None
    model, provider = row['model'], model_vendor(str(row['model'] or ''), db=db)
    if provider is None:
        return None
    project = thread_scope(thread_id, db=db)['project_id']
    # Opt-in guard first: with rollover off, an idle claim reads no account or catalog row.
    if not effective_policy(project, provider, db=db)['rollover']:
        return None
    source_id = chosen_account_id(thread_id, provider, db=db)
    from llm.model_status import harness_base_row

    destination_id = rollover_destination(provider, source_id, harness_base_row(str(model), db=db), project, db=db,
                                          thread_id=thread_id)
    if destination_id is None:
        return None
    source = get_account(source_id, db=db)
    reason = account_reason(source, provider=provider, project_ids=[project], execution=True, model=model, db=db)
    receipt = account_receipt(source)
    cause = _move_observation(source, reason, receipt, provider=provider, project=project, model=model, db=db)
    if cause is None:
        return None
    limit, observation, move_reason = cause
    fence = [source['revision'], None] if receipt is None else [receipt.account_revision, receipt.login_seq]
    message_id = _unused_move_id(thread_id, source_id, [thread_id, source_id, *fence, observation], db=db)
    if message_id is None:
        return None
    return {'thread_id': thread_id, 'provider': provider, 'destination_id': destination_id, 'reason': move_reason,
            'limit': limit, 'message_id': message_id}


def commit_rollover(plan: dict | None, *, db) -> dict | None:
    """Commit a plan after revalidating its FIFO replay anchor."""
    if plan is None:
        return None
    from connections.account_moves import commit_move

    if db.execute('SELECT 1 FROM messages WHERE id=?', (plan['message_id'],)).fetchone():
        return None
    return commit_move(plan['thread_id'], plan['provider'], plan['destination_id'], plan['reason'], limit=plan['limit'],
                       message_id=plan['message_id'], db=db)


def offer_destination(provider: str, account_id: str, *, db) -> None:
    """After an account may have become usable, offer every head it could now take over.

    Called inside the save that changed the account; the look-up runs once that save
    commits, so no other writer waits on it. A look-up that raises is logged by the
    after-commit runner and the save stands: the heads stay held until a later offer.
    """
    from infra.write_effects import after_commit_merged

    after_commit_merged(db, ('offer_destination', provider), [account_id],
                        partial(_offer_committed, provider))


def _offer_committed(provider: str, account_ids: list[str]) -> None:
    """Schedule the limit-held heads of each project that permits one of ``account_ids``.

    ``plan_rollover`` alone decides a move.
    """
    from infra.connection_limit_release import limited_project_threads, limited_workspace_threads
    from infra.connection_limit_drive import schedule_limited_heads
    from infra.database import get_db

    db = get_db()
    heads: dict[str, None] = {}
    # One read snapshot: each list and its per-chat reads must see the same chats.
    db.execute("BEGIN")
    try:
        projects = [None, *[str(row['id']) for row in db.execute("SELECT id FROM projects").fetchall()]]
        for project_id in projects:
            policy = effective_policy(project_id, provider, db=db)
            permitted = rollover_accounts(provider, project_id, policy, db=db)
            if set(account_ids).isdisjoint(permitted or []):
                continue
            if project_id is None:
                limited = limited_workspace_threads(provider, db=db)
            else:
                limited = limited_project_threads(project_id, provider, db=db)
            heads.update(dict.fromkeys(limited))
    finally:
        db.rollback()
    if heads:
        schedule_limited_heads(list(heads))
