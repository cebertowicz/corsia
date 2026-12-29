"""Who asks for a saved fill, how long a grant may last, and the refusals a fill request or decision raises.

Shared by saved-login and saved-item fill approvals and scripts that use saved items:
:func:`usable_login` is the one check both run on a saved login.

Thread identity (C3): the thread id comes from the call's server-side context,
never a tool argument; inside an agent's turn any other thread is refused.
"""

from __future__ import annotations

from infra.host_access_leases import MAX_LEASE_DURATION_SECONDS

#: The longest grant: the host-access lease cap, the existing limit on any
#: single approval the person gives an agent.
MAX_GRANT_SECONDS = MAX_LEASE_DURATION_SECONDS
#: The shortest grant, the same floor the host-access lease takes.
MIN_GRANT_SECONDS = 1

DURATION_REFUSAL = f"Pick a duration from {MIN_GRANT_SECONDS} to {MAX_GRANT_SECONDS} seconds."
_NO_THREAD = "A fill request needs the agent's own thread."
_OTHER_THREAD = "A fill request can only be made for the agent's own thread."
_AGENT_FALLBACK = "An agent"
_OUT_OF_DATE = "The saved login for {site} ({username}) is out of date. The person has a step to sign in to {site} themselves."
_NOT_THEIRS = "No saved login you may use has that id."
_OWN_SITE = "The saved login for {site} wasn't used: that's CORSIA itself, and the person signs in to CORSIA themselves."


class FillApprovalError(ValueError):
    """A fill request or decision was refused. The text is safe to show: at most a site, a username or an item's
    label, never a password or a value."""


class FillApprovalNotFound(FillApprovalError):
    """No such request or grant for this person."""


class FillApprovalNotTheirs(FillApprovalError):
    """The login isn't the caller's person's: answered as no such login, with nothing about the login itself."""


class FillLoginOwnSite(FillApprovalError):
    """The login is for CORSIA's own address (C8). The person signs in to CORSIA, so no sign-in step is given for it."""


class FillLoginOutOfDate(FillApprovalError):
    """The saved login is out of date. Of the refusals a fill request raises, only this one's text names the username.

    That text says the person has the sign-in step, so a caller that gives them none words its own from ``site`` and
    ``username``."""

    def __init__(self, site: str, username: str) -> None:
        super().__init__(_OUT_OF_DATE.format(site=site, username=username))
        self.site, self.username = site, username


class FillDurationError(FillApprovalError):
    """The duration is not a whole number of seconds within the cap; nothing was granted."""


def duration(seconds: object) -> int:
    """A grant's duration: a whole number of seconds within the cap, refused (never clamped) otherwise."""
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not MIN_GRANT_SECONDS <= seconds <= MAX_GRANT_SECONDS:
        raise FillDurationError(DURATION_REFUSAL)
    return seconds


def context_thread() -> str | None:
    from infra import state

    return state._current_thread_id.get(None)


def own_thread(thread_id: object) -> str:
    """The thread id, refused when it is empty or names a thread other than the running turn's own."""
    if not isinstance(thread_id, str) or not thread_id:
        raise FillApprovalError(_NO_THREAD)
    running = context_thread()
    if running is not None and running != thread_id:
        raise FillApprovalError(_OTHER_THREAD)
    return thread_id


def thread_record(thread_id: str) -> tuple[str, str, str]:
    """The thread's owner, its visible root and the agent's name, from the server's own records."""
    from core.thread_identity import root_visible_thread_id
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT user_id, title FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if row is None:
            raise FillApprovalError(_NO_THREAD)
        root = root_visible_thread_id(thread_id, db=db) or thread_id
    finally:
        db.close()
    title = row["title"].strip() if isinstance(row["title"], str) else ""
    return row["user_id"], root, title or _AGENT_FALLBACK


def for_corsia_itself(site: str) -> bool:
    """Whether a fill on ``site`` would be into CORSIA's own address (C8); refused when that can't be told."""
    from infra import own_sites
    from infra.key_store_values import KeyStoreError

    try:
        return own_sites.is_own_site(site)
    except KeyStoreError as exc:
        raise FillApprovalError(str(exc)) from None


def usable_login(thread_id: str, login_id: str):
    """The saved login the thread may use, and the thread's record; refused when it is missing, saved by
    another person, for CORSIA's own address, or out of date; and when ``thread_id`` isn't the caller's own
    (:func:`own_thread`)."""
    from infra import saved_logins
    from infra.key_store_values import KeyStoreError

    clean_thread = own_thread(thread_id)
    try:
        login = saved_logins.get_login(login_id)
    except KeyStoreError as exc:
        raise FillApprovalError(str(exc)) from None
    record = thread_record(clean_thread)
    if login.saved_by != record[0]:
        raise FillApprovalNotTheirs(_NOT_THEIRS)
    if for_corsia_itself(login.site):
        raise FillLoginOwnSite(_OWN_SITE.format(site=login.site))
    if login.status != saved_logins.STATUS_OK:
        raise FillLoginOutOfDate(login.site, login.username)
    return login, record
