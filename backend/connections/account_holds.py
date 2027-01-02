"""Project account ineligibility into durable holds without moving bindings."""
from __future__ import annotations

import json

from connections.account_policy import (
    NOT_CONFIGURED, PROJECT_POLICY_MISSING, AccountAdmissionError, account_reason, missing_project_reason,
    thread_scope,
    require_claim,
)
from connections.vendor_accounts import get_account
from infra.time import utc_now_iso

ACCOUNT_HOLD_REASONS = (
    "account_project_denied", "account_removed", "account_signed_out", "account_runtime_pending",
    "account_model_not_discovered", "account_login_unverified", "account_home_mismatch",
    "codex_auth_projection_changed", "codex_auth_source_missing", PROJECT_POLICY_MISSING, NOT_CONFIGURED,
)

_UNREAD_HOLD = object()


def _binding_hold(binding, *, missing: str | None, project: str | None, model: str, provider: str | None, db):
    """The one evaluator of a bound account's hold reason for a thread, or None when it may run."""
    account = get_account(str(binding["account_id"]), db=db)
    return missing or account_reason(
        account, provider=binding["provider"], project_ids=[project], execution=True,
        model=model if binding["provider"] == provider else None, db=db)


def _sync_thread_vendor_account_hold(thread_id: str, binding, reason: str | None, *, db,
                                      stored=_UNREAD_HOLD) -> None:
    """Make one durable hold row match its evaluator result, writing only on change."""
    provider = str(binding["provider"])
    if stored is _UNREAD_HOLD:
        row = db.execute("SELECT account_id,reason FROM thread_vendor_account_holds "
                         "WHERE thread_id=? AND provider=?", (thread_id, provider)).fetchone()
        stored = None if row is None else (str(row["account_id"]), str(row["reason"]))
    desired = None if reason is None else (str(binding["account_id"]), reason)
    if stored == desired:
        return
    if desired is None:
        db.execute("DELETE FROM thread_vendor_account_holds WHERE thread_id=? AND provider=?",
                   (thread_id, provider))
        return
    db.execute("""INSERT INTO thread_vendor_account_holds(thread_id,provider,account_id,reason,updated_at)
        VALUES (?,?,?,?,?) ON CONFLICT(thread_id,provider) DO UPDATE SET
        account_id=excluded.account_id,reason=excluded.reason,updated_at=excluded.updated_at""",
        (thread_id, provider, desired[0], desired[1], utc_now_iso()))


def refresh_thread_holds(thread_id: str, *, wake: bool = True, db) -> None:
    """Update per-vendor holds in the lifecycle/policy/rehome writer transaction."""
    scope = thread_scope(thread_id, db=db)
    missing = missing_project_reason(scope, db=db)
    saved = db.execute('SELECT model FROM threads WHERE id=?', (thread_id,)).fetchone()
    model = str(saved['model'] or '')
    from infra.vendor_turn_binding import model_vendor

    provider = model_vendor(model, db=db)
    rows = db.execute("SELECT provider,account_id FROM thread_vendor_accounts WHERE thread_id=?", (thread_id,)).fetchall()
    for binding in rows:
        reason = _binding_hold(binding, missing=missing, project=scope["project_id"], model=model,
                               provider=provider, db=db)
        _sync_thread_vendor_account_hold(thread_id, binding, reason, db=db)
    from infra.queued_input_settlement import refresh_account_input_holds

    refresh_account_input_holds(db, thread_id)
    if wake and provider is not None and model_account_hold(thread_id, model, db=db) is None:
        from infra.unavailable_model_recovery import held_head_kind_sql
        from infra.write_effects import after_commit
        from infra.state.ws import schedule_models_changed

        held = db.execute(f"SELECT {held_head_kind_sql(':thread')} AS kind", {'thread': thread_id}).fetchone()
        if held['kind'] == 'account':
            after_commit(db, schedule_models_changed)


def affected_thread_ids(account_id: str, *, db) -> list[str]:
    """Current subjects resolved through the one account-selection owner.

    One read names every candidate with its project and its binding row, and the owner answers from
    those facts. A candidate whose next turn moved off the account it is bound to is then also
    judged by that account's hold reason, which costs one account read and one policy read per such
    candidate: both answer from the scoped read memo the caller already opened, and only an account
    still signed in reaches the readiness evaluator's home check.

    Given the binding row it already read, the owner's answer for a candidate depends only on its
    project, its model and that binding, so each distinct combination is judged once and the
    answer applies to every candidate that shares it.

    Where the owner ranks accounts it counts every thread assigned to each of them. This walk
    writes nothing, so that count is read once and passed to every combination.
    """
    from connections.account_spread import assignment_counts

    account = get_account(account_id, db=db)
    provider = account['provider']
    rows = db.execute("""SELECT t.id,t.model,t.project_id,b.account_id AS bound,b.pending_account_id AS pending
        FROM threads t LEFT JOIN thread_vendor_accounts b ON b.thread_id=t.id AND b.provider=?
        WHERE t.model IS NOT NULL AND trim(t.model)<>''
          AND EXISTS (SELECT 1 FROM models m WHERE m.harness=?
                      AND (m.id=trim(t.model) OR m.litellm_model=trim(t.model)))
          AND (b.thread_id IS NOT NULL
               OR EXISTS (SELECT 1 FROM messages m WHERE m.thread_id=t.id
                          AND m.input_order IS NOT NULL AND m.delivery_state='queued'
                          AND m.active_turn_id IS NULL))""", (provider, provider)).fetchall()
    counts = assignment_counts(provider, user_id=None, db=db) if rows else {}
    judged: dict[tuple, bool] = {}
    affected = []
    for row in rows:
        key = (row['project_id'], str(row['model']), row['bound'], row['pending'])
        if key not in judged:
            judged[key] = _is_subject(account_id, provider, *key, counts=counts, db=db)
        if judged[key]:
            affected.append(str(row['id']))
    return affected


def _is_subject(account_id: str, provider: str, project, model: str, bound, pending, *, counts, db) -> bool:
    """Whether a candidate with this project, model and binding is a subject of ``account_id``'s change.

    The canonical selection reads nothing of the thread beyond these once its binding is given.
    ``counts`` is the caller's one read of how many threads each account is assigned.
    """
    from connections.account_policy import scoped_turn_account

    binding = None if bound is None else {'account_id': bound, 'pending_account_id': pending}
    selected, _ = scoped_turn_account(provider, thread_id=None, project=project,
                                       account_id=None, model=model, db=db, binding=binding, counts=counts)
    if selected == account_id:
        return True
    if project != '' and bound is not None and str(bound) == account_id:
        # The claim moves off its own account only for a project denial or a usage limit, so any
        # other reason keeps this thread on the account being changed: it is a subject of the
        # change even though the next turn runs elsewhere. A literal empty project is left to
        # the canonical selection, which already answers it as a missing project, not a subject.
        from connections.account_rollover import NOT_PERMITTED

        reason = _binding_hold({'account_id': account_id, 'provider': provider}, missing=None,
                               project=project, model=model, provider=provider, db=db)
        return reason not in (None, NOT_PERMITTED)
    return False


def workspace_policy_thread_ids(provider: str, *, db) -> list[str]:
    """Threads whose effective provider policy follows the workspace."""
    return [str(row["id"]) for row in db.execute("""
        SELECT t.id FROM threads t
        LEFT JOIN project_policy_overrides o ON o.project_id=t.project_id
        WHERE o.project_id IS NULL AND (
          EXISTS (SELECT 1 FROM thread_vendor_accounts b WHERE b.thread_id=t.id AND b.provider=:provider)
          OR EXISTS (SELECT 1 FROM messages m WHERE m.thread_id=t.id AND m.input_order IS NOT NULL
                     AND m.delivery_state='queued' AND m.active_turn_id IS NULL))
        """, {"provider": provider}).fetchall()]


def policy_thread_ids(project_id: str, provider: str, *, db) -> list[str]:
    """Project threads a provider policy change can re-hold, found in one query.

    Holds exist only for bound accounts and queued input, so a thread with
    neither has nothing for the change to update.
    """
    return [str(row["id"]) for row in db.execute("""
        SELECT t.id FROM threads t WHERE t.project_id=:project AND (
          EXISTS (SELECT 1 FROM thread_vendor_accounts b WHERE b.thread_id=t.id AND b.provider=:provider)
          OR EXISTS (SELECT 1 FROM messages m WHERE m.thread_id=t.id AND m.input_order IS NOT NULL
                     AND m.delivery_state='queued' AND m.active_turn_id IS NULL))
        """, {"project": project_id, "provider": provider}).fetchall()]


def _hold_facts(thread_ids: list[str], *, db) -> tuple[dict, dict, dict]:
    """Every fact an unqueued thread's holds depend on, read in three statements per chunk.

    Returns each thread's row with whether it has an unclaimed queued input, its
    bindings, and its stored holds.
    """
    threads: dict[str, dict] = {}
    bindings: dict[str, list] = {}
    holds: dict[tuple[str, str], tuple[str, str]] = {}
    for start in range(0, len(thread_ids), 1000):
        marks = json.dumps(thread_ids[start:start + 1000])
        for row in db.execute("""SELECT t.id,t.project_id,t.model,
              EXISTS (SELECT 1 FROM messages m WHERE m.thread_id=t.id AND m.input_order IS NOT NULL
                      AND m.delivery_state='queued' AND m.active_turn_id IS NULL) AS queued
            FROM threads t WHERE t.id IN (SELECT value FROM json_each(?))""", (marks,)):
            threads[str(row['id'])] = dict(row)
        for row in db.execute("""SELECT thread_id,provider,account_id FROM thread_vendor_accounts
            WHERE thread_id IN (SELECT value FROM json_each(?))""", (marks,)):
            bindings.setdefault(str(row['thread_id']), []).append(row)
        for row in db.execute("""SELECT thread_id,provider,account_id,reason FROM thread_vendor_account_holds
            WHERE thread_id IN (SELECT value FROM json_each(?))""", (marks,)):
            holds[(str(row['thread_id']), str(row['provider']))] = (str(row['account_id']), str(row['reason']))
    return threads, bindings, holds


def _refresh_unqueued_holds(thread_id: str, facts: tuple[dict, dict, dict], *, db) -> None:
    """``refresh_thread_holds`` for a thread with no unclaimed queued input, from facts already read.

    With nothing queued the input-hold marking, head notice and wake of the single-thread
    owner have nothing to act on, so only the per-vendor hold rows remain. Each is judged by
    the same evaluator and written only when it differs from the stored row, so a discovery
    that changes few holds writes few rows and an unchanged hold keeps its ``updated_at``.
    """
    from infra.vendor_turn_binding import model_vendor

    threads, bindings, holds = facts
    thread = threads[thread_id]
    missing = missing_project_reason({"project_id": thread["project_id"]}, db=db)
    model = str(thread["model"] or "")
    provider = model_vendor(model, db=db)
    for binding in bindings.get(thread_id, ()):
        reason = _binding_hold(binding, missing=missing, project=thread["project_id"], model=model,
                               provider=provider, db=db)
        stored = holds.get((thread_id, binding["provider"]))
        _sync_thread_vendor_account_hold(thread_id, binding, reason, stored=stored, db=db)


def refresh_account_holds(account_id: str, *, wake: bool = True, db) -> None:
    """Project every affected thread's holds, reading each global fact once.

    Discovery changes many threads' holds at once and every thread re-reads the same
    project policy, account and model facts through the canonical readers. One scoped
    read memo (``connections.fact_memo``) spans the affected-set walk and the fan-out,
    so those readers answer from their first read. The thread facts are read for the whole
    set in a few statements: a thread with an unclaimed queued input still goes through
    the single-thread owner, and any other thread has only its hold rows to judge, which
    are written only where they differ. Every evaluator stays the one this module already used.
    """
    from connections import fact_memo

    with fact_memo.fact_reads():
        thread_ids = affected_thread_ids(account_id, db=db)
        facts = _hold_facts(thread_ids, db=db)
        for thread_id in thread_ids:
            if facts[0][thread_id]["queued"]:
                refresh_thread_holds(thread_id, wake=wake, db=db)
            else:
                _refresh_unqueued_holds(thread_id, facts, db=db)


def refresh_model_hold(thread_id: str, model: str, *, wake: bool = True, db) -> str | None:
    """Refresh the durable projection and recheck the selected model together."""
    refresh_thread_holds(thread_id, wake=wake, db=db)
    return model_account_hold(thread_id, model, db=db)


def model_account_hold(thread_id: str, model: str, *, db) -> str | None:
    """Name an execution hold for the saved model without substituting it."""
    from infra.vendor_turn_binding import model_vendor

    provider = model_vendor(model, db=db)
    if provider is None:
        return None
    try:
        require_claim(provider, thread_id=thread_id, model=model, db=db)
    except AccountAdmissionError as exc:
        return exc.reason
    return None
