"""Frozen vendor identity at Turn and detached checkpoint dispatch boundaries."""
from __future__ import annotations

from connections.vendor_accounts import VENDORS
from connections import fact_memo
from infra.database import get_db


@fact_memo.memoized_reader
def model_vendor(model: str, *, db) -> str | None:
    """Identify an exact catalog model's harness; unknown/native stays unknown."""
    from llm.resolution import _target_row

    model = model.strip()
    if not model:
        # A thread with no model has no vendor; never read the catalog for it.
        return None
    row = _target_row(model, db=db)
    harness = row.get("harness") if row else None
    return str(harness) if harness in VENDORS else None


def admitted_model_state(thread_id: str, state, *, db, movable: bool = False) -> tuple[int, str, bool] | None:
    """Hold model-less or ineligible input before freezing a paid Turn.

    With ``movable``, a hold that is only the project not permitting the thread's account
    (rollover on) is passed through and flagged, for the claim to try a move and re-check.
    """
    from connections.account_holds import refresh_model_hold

    if state is None or not str(state["model"] or "").strip():
        return None
    model = str(state["model"])
    hold = refresh_model_hold(thread_id, model, wake=False, db=db)
    passed = False
    if hold:
        from connections.account_rollover import movable_hold

        if not (movable and movable_hold(thread_id, model, hold, db=db)):
            return None
        passed = True
    return int(state["execution_epoch"]), model, passed


def selected_account_id(thread_id: str, provider: str, *, model: str | None = None, db) -> str | None:
    """Use the shared project-aware selection owner in the Turn transaction."""
    from connections.account_policy import select_account

    return select_account(thread_id, provider, wake=False, model=model, db=db)


def turn_account_id(thread_id: str, model: str, *, db) -> str | None:
    provider = model_vendor(model, db=db)
    return selected_account_id(thread_id, provider, model=model, db=db) if provider else None


def fork_account_id(thread_id: str, writer_harness: str, model: str, *, db=None) -> str | None:
    """The account a detached fork of ``model`` runs on: the one a new turn of it would take.

    That is the thread's binding, moved where rollover is on for the thread's scope
    (its project, else the workspace) and the bound account cannot run ``model``. An account a
    person chose during a running turn is not taken: it applies from the thread's next claim,
    and the checkpoint fold gate checks the bound account. Fork admission does not rebind the
    source thread. Runtime passes this same frozen identity to the launch owner,
    which refuses it if it is unusable.
    """
    if writer_harness not in VENDORS:
        return None
    connection = db or get_db()
    try:
        from connections.account_policy import scoped_turn_account, thread_binding, thread_project_scopes

        # A thread whose project row is gone refuses here, as admission will.
        project = thread_project_scopes(thread_id, None, db=connection)[0]
        row = thread_binding(thread_id, writer_harness, db=connection)
        binding = None if row is None else {"account_id": row["account_id"], "pending_account_id": None}
        identity, _reason = scoped_turn_account(writer_harness, thread_id=thread_id, project=project,
                                                account_id=None, model=model, db=connection, binding=binding)
        return identity
    finally:
        if db is None:
            connection.close()
