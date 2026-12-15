"""The offer to save a login the person just signed in with, held in server memory only.

When the person signs in to a site themselves in the agents' browser, the
browser's capture of their own submit hands the site, username and password to
:func:`offer_login`, and calls :func:`confirm_offer` once that sign-in settles
cleanly. Only a confirmed offer is shown to the person or can be saved. Every
offer carries a fresh random id; the pane's Save posts the id of the offer it
shows, so a sign-in that lands while a save is in flight can never replace the
login being saved. The values stay in this process's memory, in one offer per browser session, until
the person chooses Save (written through ``infra.saved_logins.save_login``) or
Not now. The offer is also dropped when
the tab leaves the offer's site (:func:`drop_offer`), when the browser session
closes (``host_access.browser_control.browser_closed``), and when the server
restarts, since nothing here is ever written down.

A browser session's key is ``"<thread id>:<session identity>"``: a relaunched
browser has a new identity, so an offer from an earlier session is never shown.
The person's routes (``api.saved_logins``) resolve the current key with
:func:`session_key_for`; the capture passes the same string.

No agent tool, event, websocket message or plan step names an offer. The only line this module logs is a failed
read of a person's Never list, which carries the site and the exception's type name and never a value, an
identity or the offer itself. A test pins which modules may name
:func:`offer_login`, :func:`confirm_offer`, :func:`note_username` and
``password_matches``.
Errors raised here carry fixed text and never a value.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
from dataclasses import dataclass, field, replace

import infra.saved_login_never_sites as saved_login_never_sites  # mypy resolves a new submodule only this way
from infra.database import get_db, write_transaction
from infra.key_store_values import KeyStoreError
from infra.own_sites import is_own_site
from infra.saved_logins import (
    logins_for_site, normalized_site, password_matches, save_login, validated_password, validated_username,
)

log = logging.getLogger(__name__)

_SESSION_REFUSAL = (
    "The shared browser this sign-in came from has closed, so it can’t be saved. "
    "It’s offered again the next time you sign in."
)
_OWN_SITE_REFUSAL = "CORSIA doesn’t save a login for CORSIA itself."
NO_OFFER = "Saving isn’t available for this sign-in. Unless the login is already saved, it’s offered again the next time you sign in."
_MISSING = object()


@dataclass(frozen=True)
class OfferView:
    """What the person is shown about a pending offer. It has no password field, by design."""

    site: str
    #: The site's host for display: no scheme, and a port only when it isn't 443.
    domain: str
    username: str
    #: Whether a login for this site and username is already saved, so Save replaces its password.
    update: bool
    #: The offer's opaque id: the pane posts it back with Save, so the server stores exactly this
    #: offer and refuses a save for one a newer sign-in replaced. Fresh and random, never built from
    #: the site, username or password. Not compared: it is new at every sign-in.
    offer_id: str = field(default="", compare=False)


@dataclass(frozen=True)
class _Offer:
    site: str
    username: str
    password: str = field(repr=False)
    update: bool
    confirmed: bool = False
    person_id: str = ''
    #: Fresh at every offer_login; confirm_offer and a failed save's put-back keep it. Not compared.
    offer_id: str = field(default="", compare=False)

    def view(self) -> OfferView:
        """What the person may see of this offer."""
        return OfferView(self.site, self.site.removeprefix("https://"), self.username, self.update, self.offer_id)


@dataclass
class _Claim:
    person_id: str | None = None
    site: str | None = None


_lock = threading.Lock()
_offers: dict[str, _Offer] = {}
#: The username from the first page of a two-page sign-in: session key to (site, username).
_usernames: dict[str, tuple[str, str]] = {}
#: The offer_login or save_offer call still working for each session. A drop or a newer offer_login
#: removes or replaces its claim, so an offer checked or put back after a drop is never stored.
_claims: dict[str, object] = {}


def session_key_for(thread_id: str) -> str | None:
    """The key of the thread's current browser session, or None when it has no running browser."""
    from host_access import browser_pane

    session = browser_pane.session_identity(thread_id)
    return session_key(thread_id, session) if session else None


def session_key(thread_id: str, session: str) -> str:
    """The one format of an offer's session key; capture, session end and the routes all build it here."""
    return f"{thread_id}:{session}"


def _key(session_key: object) -> str:
    if not isinstance(session_key, str) or ":" not in session_key or session_key.startswith(":"):
        raise KeyStoreError(_SESSION_REFUSAL)
    return session_key


def note_username(session_key: str, site: str, username: str) -> None:
    """Keep the username from a sign-in's first page, for the next offer on this session and site."""
    key, clean_site, clean_username = _key(session_key), normalized_site(site), validated_username(username)
    with _lock:
        _usernames[key] = (clean_site, clean_username)


def offer_login(
    session_key: str, site: str, username: str | None, password: str, *, db: sqlite3.Connection | None = None,
) -> bool:
    """Hold an unconfirmed offer to save this sign-in; return whether one is now held.

    Call at the person's own submit, before it is known to have worked, and
    :func:`confirm_offer` once it has. Every call replaces the session's earlier
    offer, even when it makes none. With no username, the one noted for this
    session and site is used; with none noted, no offer is made. A confirmed
    sign-in uses up the noted username, so a click before the real submit or a
    failed attempt leaves it for the next submit. No offer is made when this login is already saved
    with this password; a different saved password makes an update offer.
    CORSIA's own address is refused. Reads the database, so call it off the event loop.
    """
    key, claim = _key(session_key), _Claim()
    with _lock:
        _offers.pop(key, None)
        noted = _usernames.get(key)
        _claims[key] = claim
    try:
        clean_site = normalized_site(site)
        try:
            conn = db if db is not None else get_db()
            owner = conn.execute('SELECT user_id FROM threads WHERE id=?', (key.rsplit(':', 1)[0],)).fetchone()
            if owner is None:
                return False
            person_id = owner['user_id']
        except sqlite3.Error as exc:
            # An offer that cannot be bound to a person cannot be filtered to them, so this stays closed.
            # Only the database's own failures are covered, so a programming error still surfaces.
            # Never str(exc) or a traceback, as on the Never-list line below: the offer being made here holds
            # the password, so the exception's own message could carry it into the log.
            log.warning('Login owner lookup failed when offering %s: %s', clean_site, type(exc).__name__)
            return False
        with _lock:
            claim.person_id, claim.site = person_id, clean_site
        try:
            if saved_login_never_sites.contains(conn, person_id, clean_site):
                return False
        except sqlite3.Error as exc:
            # A failed read of the Never list falls open: asking someone who said Never again costs a tap,
            # while a missing offer is a failure the person has to find. Never str(exc) or a traceback -
            # the offer being made here holds the password.
            log.warning('Never-list read failed when offering %s: %s', clean_site, type(exc).__name__)
        offer = _checked_offer(site, username, password, noted, db)
        if offer is not None:
            offer = replace(offer, person_id=person_id)
        with _lock:
            if offer is not None and _claims.get(key) is claim:
                _offers[key] = offer
                return True
        return False
    finally:
        with _lock:
            if _claims.get(key) is claim:
                del _claims[key]


def _checked_offer(
    site: str, username: str | None, password: str, noted: tuple[str, str] | None, db: sqlite3.Connection | None,
) -> _Offer | None:
    """The offer this sign-in makes, or None when it makes none. Raises on CORSIA's own address."""
    clean_site, clean_password = normalized_site(site), validated_password(password)
    if is_own_site(clean_site, db=db):
        raise KeyStoreError(_OWN_SITE_REFUSAL)
    if not username:
        if noted is None or noted[0] != clean_site:
            return None
        username = noted[1]
    clean_username = validated_username(username)
    saved = next((login for login in logins_for_site(clean_site, db=db) if login.username == clean_username), None)
    if saved is not None and password_matches(saved.id, clean_password, db=db):
        return None
    return _Offer(clean_site, clean_username, clean_password, update=saved is not None, offer_id=secrets.token_hex(16))


def confirm_offer(session_key: str) -> bool:
    """Mark the session's offer confirmed once the person's sign-in settled cleanly; return whether one was held.

    Confirming uses up the session's noted username.
    """
    key = _key(session_key)
    with _lock:
        offer = _offers.get(key)
        if offer is not None:
            _offers[key] = replace(offer, confirmed=True)
            _usernames.pop(key, None)
    return offer is not None


def pending_offer(session_key: str | None, *, person_id: str | None = None) -> OfferView | None:
    """The session's confirmed offer as the person may see it, or None. Never the password."""
    if session_key is None:
        return None
    with _lock:
        offer = _offers.get(session_key)
    if offer is None or not offer.confirmed or (person_id is not None and offer.person_id != person_id):
        return None
    try:
        if saved_login_never_sites.contains(get_db(), offer.person_id, offer.site):
            return None
    except sqlite3.Error as exc:
        # A failed read of the Never list falls open here too, so the person still sees the offer they
        # were shown before; only the site and the exception's type name are logged, never a value.
        log.warning('Never-list read failed on read-back for %s: %s', offer.site, type(exc).__name__)
    return offer.view()


def save_offer(session_key: str | None, offer_id: str, *, saved_by: str, selection: object = _MISSING,
               db: sqlite3.Connection | None = None) -> str:
    """Save the offer ``offer_id`` names, as the person ``saved_by``; return the login id.

    ``offer_id`` is the id of the offer the person was shown. The save is refused with NO_OFFER
    when no confirmed offer is held or the held one is not this offer: a newer sign-in that landed
    while the save was in flight keeps its own offer, untouched, to be shown and saved as itself.
    A confirmed offer and the noted username leave memory first, so a second Save can't save it
    twice. A failed save keeps the offer, id and all, so Save can be pressed again: it is put back
    unless Not now, the browser closing or a newer sign-in came meanwhile. The noted username is
    not put back; confirming already used it.
    """
    with _lock:
        offer = _offers.get(session_key) if session_key is not None else None
        if (
            session_key is None or offer is None or not offer.confirmed
            or offer.offer_id != offer_id
        ):
            raise KeyStoreError(NO_OFFER)
        claim = _Claim(offer.person_id, offer.site)
        del _offers[session_key]
        _usernames.pop(session_key, None)
        _claims[session_key] = claim
    try:
        from infra import credential_scope

        if offer.update:
            if selection is not _MISSING:
                raise ValueError('Invalid credential scope')
        else:
            credential_scope.selection_value(selection)
        with write_transaction(db, scope='saved_login_offer_save') as conn:
            thread_id = session_key.rsplit(':', 1)[0]
            owner = conn.execute('SELECT user_id FROM threads WHERE id=?', (thread_id,)).fetchone()
            if owner is None or owner['user_id'] != saved_by or offer.person_id != saved_by:
                raise KeyStoreError(NO_OFFER)
            existing = conn.execute('SELECT id FROM saved_logins WHERE site=? AND username=?',
                                    (offer.site, offer.username)).fetchone()
            if existing is None:
                if not offer.update:
                    credential_scope.validate_selection(conn, selection, saved_by, 'login', '')
                chosen = ({'everyone': False, 'projects': [], 'outside': False, 'agents': []}
                          if offer.update else selection)
            login_id = save_login(
                site=offer.site, username=offer.username, password=offer.password, saved_by=saved_by, db=conn,
            )
            if existing is None:
                credential_scope.set_selection(conn, 'login', login_id, chosen, expected_revision=0)
            return login_id
    except BaseException:
        with _lock:
            if _claims.get(session_key) is claim and session_key not in _offers:
                _offers[session_key] = offer
        raise
    finally:
        with _lock:
            if _claims.get(session_key) is claim:
                del _claims[session_key]


def never_offer(session_key: str | None, site: str, *, person_id: str, db: sqlite3.Connection | None = None) -> None:
    """Suppress the named site for its owner and drop matching pending offers."""
    clean_site = normalized_site(site)
    claim = _Claim(person_id, clean_site)
    taken = None
    with _lock:
        prior_claim = _claims.get(session_key) if session_key is not None else None
        if isinstance(prior_claim, _Claim) and prior_claim.person_id == person_id and prior_claim.site == clean_site:
            raise KeyStoreError(NO_OFFER)
        offer = _offers.get(session_key) if session_key is not None else None
        if session_key is not None and offer is not None and offer.person_id == person_id and offer.site == clean_site:
            taken = _offers.pop(session_key)
        if session_key is not None and prior_claim is None:
            _claims[session_key] = claim
    try:
        with write_transaction(db, scope='saved_login_never') as conn:
            if session_key is not None:
                row = conn.execute('SELECT user_id FROM threads WHERE id=?',
                                   (session_key.rsplit(':', 1)[0],)).fetchone()
                if row is None or row['user_id'] != person_id:
                    raise KeyStoreError(NO_OFFER)
            saved_login_never_sites.add(conn, person_id, clean_site)
        with _lock:
            for key, pending in list(_offers.items()):
                if pending.person_id == person_id and pending.site == clean_site:
                    _offers.pop(key, None)
            for key, current in list(_claims.items()):
                if isinstance(current, _Claim) and current.person_id == person_id and current.site == clean_site:
                    _claims.pop(key, None)
    except BaseException:
        with _lock:
            if session_key is not None:
                current_claim = _claims.get(session_key)
                if (taken is not None and session_key not in _offers and
                        (current_claim is claim or (prior_claim is not None and current_claim is prior_claim))):
                    _offers[session_key] = taken
        raise
    finally:
        with _lock:
            if session_key is not None and _claims.get(session_key) is claim:
                del _claims[session_key]


def drop_offer(session_key: str | None) -> None:
    """Drop the session's offer, confirmed or not, and its noted username: Not now, or the tab left the site."""
    if session_key is None:
        return
    with _lock:
        _offers.pop(session_key, None)
        _usernames.pop(session_key, None)
        _claims.pop(session_key, None)


def drop_thread(thread_id: str) -> None:
    """Drop every offer and noted username of the thread's browser sessions, when its browser closes."""
    prefix = f"{thread_id}:"
    with _lock:
        for held in (_offers, _usernames, _claims):
            for key in [key for key in held if key.startswith(prefix)]:
                held.pop(key, None)
