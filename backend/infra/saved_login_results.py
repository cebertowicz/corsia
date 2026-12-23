"""Record the result of a saved-login fill without reading its password."""

from sqlite3 import Connection
from typing import Literal

from infra import saved_login_fills, saved_login_scope, saved_logins
from infra.database import get_db, write_transaction
from infra.key_store_values import KeyStoreError
from infra.time import utc_now_iso

FILLED = "Signed in to {site} as {username} with the saved login."
REJECTED = "The saved login for {site} ({username}) didn't work, so it's now marked out of date. The person has a step to sign in to {site} themselves."


def _record(thread_id: str, login_id: str, result: Literal["filled", "rejected", "unknown"]) -> saved_logins.SavedLogin:
    if not isinstance(thread_id, str) or not thread_id:
        raise KeyStoreError("A login's use needs the thread that used it.")
    clear = None
    try:
        with write_transaction(None, scope="saved_login_fill_result") as conn:
            login = saved_logins.get_login(login_id, db=conn)
            if result == "filled":
                saved_logins.record_use(login_id, thread_id, db=conn)
            elif result == "rejected":
                from infra import credential_generations
                saved_logins.mark_out_of_date(login_id, db=conn)
                credential_generations.advance(conn, 'login', login_id)
                clear = saved_login_scope.stage_credential_end(conn, saved_login_fills.LOGIN, login_id,
                                                               deleted=False, defer=True)
            audit(conn, login_id=login.id, site=login.site, thread_id=thread_id, result=result)
    finally:
        if clear is not None:
            clear()
    return login


def audit(conn: Connection, *, site: str, thread_id: str, result: str, login_id: str = "",
          item: str | None = None, script_id: str | None = None) -> None:
    """One fill's history row, naming exactly one login (its id, item NULL) or one saved item (its entry name,
    login_id empty). The table predates items and SQLite can't add that rule to it without a rebuild, so it's here.
    ``script_id`` is the script schedule that used it, when a script did rather than a fill."""
    if bool(login_id) == bool(item):
        raise KeyStoreError("A fill's history row names exactly one saved login or one saved item.")
    conn.execute(
        "INSERT INTO saved_login_fill_audit (created_at, login_id, item, site, thread_id, result, script_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (utc_now_iso(), login_id, item, site, thread_id, result, script_id),
    )


def fill_succeeded(thread_id: str, login_id: str) -> str:
    """Record a successful fill and return the agent-facing result."""
    login = _record(thread_id, login_id, "filled")
    return FILLED.format(site=login.site, username=login.username)


def fill_failed(thread_id: str, login_id: str) -> str:
    """Record a rejected fill and mark the login out of date, ending its grants so a re-save can't revive one."""
    login = _record(thread_id, login_id, "rejected")
    return REJECTED.format(site=login.site, username=login.username)


def fill_unknown(thread_id: str, login_id: str) -> None:
    """Record a fill whose outcome is unknown, leaving login state unchanged."""
    _record(thread_id, login_id, "unknown")


def fill_attempted(thread_id: str, login_id: str) -> bool:
    """Whether this thread ever left a fill-history row for this login, whatever its result. Answers only
    whether a row exists — no site, username or value — so a fill whose outcome went unconfirmed is never
    sent to the fill again."""
    row = get_db().execute(
        "SELECT 1 FROM saved_login_fill_audit WHERE login_id = ? AND thread_id = ? LIMIT 1",
        (login_id, thread_id)).fetchone()
    return row is not None


def item_fill_recorded(thread_id: str, item: str, site: str, result: Literal["filled", "unknown"]) -> None:
    """Record a saved item's fill in the same history: the item's entry name, never its value.

    ``filled`` once the page kept the value; ``unknown`` when it may be in the page but that wasn't confirmed.
    The row's ``login_id`` is empty: it names no login.
    """
    if not isinstance(thread_id, str) or not thread_id:
        raise KeyStoreError("A saved item's use needs the thread that used it.")
    with write_transaction(None, scope="saved_item_fill_result") as conn:
        audit(conn, item=item, site=site, thread_id=thread_id, result=result)
