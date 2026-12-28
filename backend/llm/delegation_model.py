"""Selection-only eligibility for agent-selected delegation models.

This deliberately does not alter ``resolve_execution_target``: existing pinned
threads may continue on an operator-hidden harness row. New selection starts on
a public catalog row whose current status is ready: the row an alias points to,
or the alias itself when only it is ready (``_row_to_start``). A model a newer
release took out of the list still starts by name; one a person switched off does not, except as
the chat's ``own`` model, which a rule-started worker runs on as the chat itself does.
"""

from __future__ import annotations

import json


def _raw_row(selector: str, db) -> tuple[dict | None, str | None]:
    from llm.harness_catalog import project_stored_rows

    rows = db.execute("SELECT * FROM models WHERE id = ?", (selector,)).fetchall() or db.execute(
        "SELECT * FROM models WHERE litellm_model = ?", (selector,)
    ).fetchall()
    if len(rows) == 1:
        return project_stored_rows(rows, db=db)[0], None
    if len(rows) > 1:
        return None, "ambiguous"
    return None, "unknown"


def _canonical_row(selector: str, db) -> tuple[dict | None, dict | None, str | None]:
    """Return requested and canonical rows without changing runtime resolution."""
    requested, error = _raw_row(selector, db)
    if error or requested is None:
        return None, None, error or "unknown"
    canonical: dict = requested
    seen = {str(canonical["id"])}
    while True:
        try:
            metadata = json.loads(canonical.get("metadata_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            return requested, None, "invalid alias metadata"
        alias = metadata.get("alias_of") if isinstance(metadata, dict) else None
        if not isinstance(alias, str) or not alias:
            return requested, canonical, None
        target, error = _raw_row(alias, db)
        if error or target is None:
            return requested, None, f"alias target is {error or 'unknown'}"
        canonical = target
        canonical_id = str(canonical["id"])
        if canonical_id in seen:
            return requested, None, "alias cycle"
        seen.add(canonical_id)


def _usage_summary(row: dict) -> str:
    """Render the shared row's usage payload without interpreting its schema."""
    usage = row.get("usage")
    return (
        f"usage {json.dumps(usage, sort_keys=True)}"
        if usage is not None else "usage unavailable"
    )


def _ready_rows(rows: list[dict]) -> list[dict]:
    """Every row whose next turn would run, up to eight.

    A second name for a listed model (``alias_of``) is left out, so each model is suggested once.
    """
    from llm.account_catalog import effective_status

    return [row for row in rows if effective_status(row)[0] == "ready" and not row.get("alias_of")][:8]


def _ready_alternatives(rows: list[dict]) -> str:
    """The ready rows as a refusal names them; a harness row names no usage, its account does."""
    ready = [row["id"] if "runs_on" in row else f"{row['id']} ({_usage_summary(row)})" for row in _ready_rows(rows)]
    return "; ".join(ready) if ready else "none"


def _scoped_rows(thread_id, project_id, account_id, started_by, **kept) -> tuple[list[dict] | None, str | None]:
    """Rows read on the account a scoped dispatch runs on; no scope keeps the workspace Default.

    ``kept`` also reads rows left out of the list: ``named=<id>`` one a newer release replaced,
    ``own=<id>`` a chat's own model whoever switched it off.
    """
    from llm.model_status import get_model_status_rows, scoped_status_rows

    if thread_id is None and project_id is None and account_id is None and not started_by:
        return get_model_status_rows(**kept), None
    from connections.vendor_accounts import AccountError

    try:
        return scoped_status_rows(thread_id=thread_id, project_id=project_id, account_id=account_id,
                                  started_by=started_by, **kept), None
    except AccountError as exc:
        return None, f"account {account_id!r} cannot be used: {exc}"


def dispatch_scope(kwargs: dict, project_id: str | None, *, started_by: tuple[str | None, ...] = ()) -> dict:
    """Eligibility scope for a dispatch: the account its child binds to, and the threads it starts from.

    ``project_accounts`` resolves it as the binding does (``turn_account``): the
    named account, else the actor project's default, else the workspace Default,
    checked against the project's allowlist. ``started_by`` names the threads whose
    Local only setting or project the child inherits (``inherited_cause``). Only a
    dispatch with none of the three keeps the unscoped read.
    """
    project = kwargs.get("project_id") or project_id
    if project is None and kwargs.get("account_id") is None and not started_by:
        return {}
    return {"account_id": kwargs.get("account_id"), "project_id": project, "started_by": started_by}


def caller_dispatch_scope(thread_id: str) -> dict:
    """The scope a delegated child of ``thread_id`` binds to, never the caller's own binding.

    The one place the caller becomes a dispatch scope, so the ``model_catalog`` read and
    eligibility admission agree.
    """
    from connections.account_policy import thread_scope
    from infra.database import get_db

    db = get_db()
    try:
        return dispatch_scope({}, thread_scope(thread_id, db=db)["project_id"], started_by=(thread_id,))
    finally:
        db.close()


def _account_label(account_id: str) -> str:
    """Name a scoped account with the same identity label the user sees."""
    from connections.account_profiles import account_label
    from connections.vendor_accounts import get_account

    return account_label(get_account(account_id))["text"]


def _row_to_start(original: dict, canonical: dict, rows: list[dict]) -> tuple[str, dict | None]:
    """The catalog row a start uses: the listed name, or the exact name asked for when only that one can run.

    Both names run the same model. The listed one can be hidden, or missing on the account the
    dispatch runs on, while the name asked for is offered as ready: a Claude Code update moves which
    of a model's names it lists, and a hidden row or an account not read since then stays behind.
    """
    from llm.account_catalog import effective_status

    by_id = {row.get("id"): row for row in rows}
    canonical_id, asked_id = str(canonical["id"]), str(original["id"])
    listed, asked = by_id.get(canonical_id), by_id.get(asked_id)
    if asked is not None and effective_status(asked)[0] == "ready" and (
            listed is None or effective_status(listed)[0] != "ready"):
        return asked_id, asked
    return canonical_id, listed


def eligible_delegation_row(
    selector: str | None, *, thread_id: str | None = None, project_id: str | None = None,
    account_id: str | None = None, started_by: tuple[str | None, ...] = (), own: bool = False,
) -> tuple[str | None, dict | None, str | None]:
    """Return the ready catalog id a start uses with its status row, or a repairable no-op refusal.

    That id is the row ``selector`` is an alias of, or ``selector``'s own row when only that one is
    ready, so it can carry ``alias_of``: pass it on as it is, never resolve it again.

    A thread, project or explicit ``account_id`` scopes the read to the account
    the dispatch will run on; without one, harness rows read the workspace Default.
    ``started_by`` names the threads a new one starts from, whose local-models-only settings it inherits.
    ``own`` says ``selector`` is the starting chat's own model, not a choice: a Claude Code or
    Codex model that is switched off still starts, as it does for the chat (``resolution._dispatchable``).
    """
    requested = str(selector or "").strip()
    if not requested:
        return None, None, "model is required; there is no silent default."

    from infra.database import get_db
    from llm.account_catalog import effective_status, turn_entry
    from llm.harness_catalog import off_only_by_default
    from llm.locality import LOCALITY_REFUSALS
    from prompts.cloud_off import local_only_text

    db = get_db()
    try:
        original, canonical, resolution_error = _canonical_row(requested, db)
    finally:
        db.close()
    kept = {"named": str(canonical["id"])} if canonical is not None and off_only_by_default(canonical) else {}
    own = own and original is not None and original["harness"] in ("claude-code", "codex")
    if own and original is not None:
        kept["own"] = str(original["id"])
    rows, account_error = _scoped_rows(thread_id, project_id, account_id, started_by, **kept)
    if rows is None:
        return None, None, account_error
    alternatives = _ready_alternatives(rows)
    if resolution_error == "unknown":
        return None, None, f"model {requested!r} is unknown; choose a ready selector: {alternatives}."
    if resolution_error == "ambiguous":
        return None, None, f"model {requested!r} is ambiguous; choose a ready selector: {alternatives}."
    if resolution_error or original is None or canonical is None:
        return None, None, (
            f"model {requested!r} cannot resolve to a canonical selector "
            f"({resolution_error}); choose a ready selector: {alternatives}."
        )
    start_id, status_row = _row_to_start(original, canonical, rows)
    if not original.get("enabled") and not own and not off_only_by_default(original):
        return None, None, (
            f"model {requested!r} resolves to {start_id!r} but is hidden and "
            f"cannot be selected; do not retry it. Choose a ready selector: {alternatives}."
        )
    if status_row is None:
        return None, None, (
            f"model {requested!r} resolves to {start_id!r} but is hidden and "
            f"cannot be selected; do not retry it. Choose a ready selector: {alternatives}."
        )
    on_account = f" on account {_account_label(account_id)!r} ({account_id})" if account_id is not None else ""
    status, status_reason = effective_status(status_row)
    selected = (turn_entry(status_row) or {}).get("account_id")
    if account_id is not None and status_row.get("connection") in ("codex", "claude-code") and (
            selected != account_id and status == "ready"):
        return None, None, f"model {requested!r} does not run{on_account}: it belongs to another vendor."
    if status_reason in LOCALITY_REFUSALS:
        # The same policy refuses every cloud row in this scope, so the ready ones left are local.
        return None, None, local_only_text(
            start_id, [str(row["id"]) for row in _ready_rows(rows)], cause=str(status_reason))
    if status != "ready":
        reason = status_reason or status or "unknown"
        return None, None, (
            f"model {requested!r} resolves to {start_id!r} but is "
            f"{status}{on_account} ({reason}); choose a ready selector: "
            f"{alternatives}."
        )
    return start_id, status_row, None


def eligible_delegation_model(
    selector: str | None, *, thread_id: str | None = None, project_id: str | None = None,
    account_id: str | None = None, started_by: tuple[str | None, ...] = (), own: bool = False,
) -> tuple[str | None, str | None]:
    """``eligible_delegation_row`` without its status row: the ready catalog id a start uses, or a refusal."""
    start_id, _row, refusal = eligible_delegation_row(
        selector, thread_id=thread_id, project_id=project_id, account_id=account_id, started_by=started_by, own=own,
    )
    return start_id, refusal


def eligible_switch_model(
    selector: str, *, thread_id: str, account_id: str | None = None,
) -> tuple[str | None, str | None]:
    """The ready catalog id an agent may move chat ``thread_id`` to, or a refusal.

    The one check for the set-model route and ``delegate_set_model``. A chat held to local models
    hears that first, as ``LocalityRefused``: the hold refuses every cloud model, so "hidden" or
    "not ready" would send the agent on to another one. A name no one model answers to is told so
    instead, with the models this chat can use; the route has refused such a name before it asks.
    """
    from connections.account_policy import thread_scope
    from connections.vendor_accounts import AccountError
    from infra.database import get_db
    from infra.local_only import require_startable_model
    from llm.resolution import catalog_row

    db = get_db()
    try:
        project_id = thread_scope(thread_id, db=db)["project_id"]
        listed = catalog_row(selector.strip(), db=db) is not None
    except AccountError:
        # The chat was deleted after the caller found it: no hold is left to read, and the
        # eligibility read below refuses a chat that is gone.
        project_id, listed = None, False
    except ValueError:  # two rows claim the name
        listed = False
    finally:
        db.close()
    if listed:
        require_startable_model(selector, project_id=project_id, started_by=(thread_id,), spawn=False)
    # Read on the account the target thread runs on, or the one it is moving to.
    return eligible_delegation_model(selector, thread_id=thread_id, account_id=account_id)
