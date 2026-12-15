"""The save offer: held in memory for one browser session, shown and answered only by the person.

An offer is made unconfirmed at the person's submit, confirmed once the sign-in
settles, and only then shown or saved. A new offer replaces the old; Not now,
leaving the site, closing the browser and a restart drop it. CORSIA's own
address is refused. Every route refuses an agent's token, and an import
allowlist pins which modules may make or confirm an offer.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest
from auth_fixtures import OTHER_USER, OWNER_SESSION_TOKEN, OWNER_TOKEN, OWNER_USER, TEST_PASSWORD
from fastapi import FastAPI

import infra.saved_login_offers as offers
import infra.saved_logins as saved_logins
from api import key_write_guard
from api import saved_logins as saved_logins_api
from host_access import browser_control, browser_pane
from infra.database import get_db
from infra.default_port import DEFAULT_BACKEND_PORT
from infra.devices_names import local_hostname
from infra.key_store_values import KeyStoreError
from infra.settings import set_devices_outside_address

BACKEND = Path(__file__).resolve().parents[1]
SITE = "https://example.com"
SELECTION = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}
#: The only modules that may make, confirm or check an offer.
SEAM_ALLOWLIST = frozenset({
    "infra/saved_login_offers.py",
    "infra/saved_logins.py",
    "api/saved_logins.py",
    "host_access/browser_login_capture.py",
    # The capture's own tests stub the seam to record what capture hands it.
    "tests/test_browser_login_capture.py",
    "tests/test_browser_login_capture_e2e.py",
    "tests/test_browser_login_capture_shown.py",
    "tests/test_browser_login_clipped_real.py",
    "tests/test_browser_login_frames_real.py",
    "tests/test_saved_login_offers.py",
    "tests/test_saved_logins_leaks.py",
})
SEAM = ("offer_login", "confirm_offer", "note_username", "password_matches")


@pytest.fixture
def sessions(isolated_db, tmp_path, monkeypatch) -> dict[str, str]:
    """Browser session identities by thread; a thread with none has no open browser."""
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    monkeypatch.setattr(offers, "_offers", {})
    monkeypatch.setattr(offers, "_usernames", {})
    monkeypatch.setattr(offers, "_claims", {})
    identities = {"t-mine": "s1"}
    monkeypatch.setattr(browser_pane, "session_identity", identities.get)
    db = get_db()
    for thread_id, user in (("t-mine", OWNER_USER), ("t-other", OTHER_USER)):
        db.execute(
            "INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
            (thread_id, user),
        )
    db.commit()
    return identities


@pytest.fixture
def client(sessions, monkeypatch):
    # A lock binds to the first loop that waits on it; each test has its own loop.
    monkeypatch.setattr(key_write_guard, "_key_write_lock", asyncio.Lock())
    monkeypatch.setattr(key_write_guard, "_pending", {})
    app = FastAPI()
    app.include_router(saved_logins_api.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _key(sessions: dict[str, str], thread_id: str = "t-mine") -> str:
    return f"{thread_id}:{sessions[thread_id]}"


def _person(token: str = OWNER_SESSION_TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _confirmed(key: str, site: str = SITE, username: str = "me@example.com", password: str = "pw one 1") -> None:
    assert offers.offer_login(key, site, username, password) is True
    assert offers.confirm_offer(key) is True


def _shown_id(key: str) -> str:
    """The held offer's id, read the way the pane reads it from GET /offer."""
    view = offers.pending_offer(key)
    assert view is not None
    return view.offer_id


def _assert_view_fields(offer: dict, site: str, domain: str, username: str, update: bool) -> None:
    """The fields GET /offer shows. The id is fresh at every sign-in, so only its presence is checked."""
    assert {field: offer[field] for field in ("site", "domain", "username", "update")} == {
        "site": site, "domain": domain, "username": username, "update": update,
    }
    assert isinstance(offer["offer_id"], str) and offer["offer_id"]


def test_an_unconfirmed_offer_is_not_shown_or_saved(sessions):
    key = _key(sessions)
    assert offers.offer_login(key, SITE, "me", "pw one 1") is True
    assert offers.pending_offer(key) is None
    held_id = offers._offers[key].offer_id
    with pytest.raises(KeyStoreError, match="Saving isn’t available for this sign-in"):
        offers.save_offer(key, held_id, saved_by=OWNER_USER, selection=SELECTION)
    assert saved_logins.list_logins() == []
    offers.confirm_offer(key)
    assert offers.pending_offer(key) == offers.OfferView(SITE, "example.com", "me", False)


def test_offer_cannot_be_saved_after_thread_owner_changes(sessions):
    key = _key(sessions)
    _confirmed(key)
    db = get_db()
    db.execute("UPDATE threads SET user_id=? WHERE id=?", (OTHER_USER, "t-mine"))
    db.commit()
    assert offers.pending_offer(key, person_id=OTHER_USER) is None
    with pytest.raises(KeyStoreError, match="Saving isn’t available for this sign-in"):
        offers.save_offer(key, _shown_id(key), saved_by=OTHER_USER, selection=SELECTION)
    assert saved_logins.list_logins() == []


def test_a_new_offer_replaces_the_old_one(sessions):
    key = _key(sessions)
    _confirmed(key, username="first")
    assert offers.offer_login(key, "https://other.example:8443", "second", "pw two 2") is True
    assert offers.pending_offer(key) is None  # the replacement is not confirmed yet
    offers.confirm_offer(key)
    assert offers.pending_offer(key) == offers.OfferView(
        "https://other.example:8443", "other.example:8443", "second", False,
    )


def test_every_offer_gets_its_own_id_and_confirming_keeps_it(sessions):
    key = _key(sessions)
    assert offers.offer_login(key, SITE, "me@example.com", "pw one 1") is True
    made = offers._offers[key].offer_id
    assert offers.confirm_offer(key) is True
    assert _shown_id(key) == made  # confirming keeps the id the pane will be shown
    assert offers.offer_login(key, SITE, "second@example.com", "pw two 2") is True
    offers.confirm_offer(key)
    again = _shown_id(key)
    assert again != made
    # A fresh random id per sign-in, and no part of the site, username or password in it.
    for offer_id in (made, again):
        assert re.fullmatch(r"[0-9a-f]{32}", offer_id)


def test_a_call_that_makes_no_offer_still_replaces_the_old_one(sessions):
    key = _key(sessions)
    _confirmed(key)
    assert offers.offer_login(key, SITE, None, "pw two 2") is False
    assert offers.pending_offer(key) is None


def test_a_two_page_sign_in_uses_the_noted_username_once(sessions):
    key = _key(sessions)
    offers.note_username(key, SITE, "me@example.com")
    assert offers.offer_login(key, "https://elsewhere.example", "", "pw one 1") is False
    assert offers.offer_login(key, SITE, None, "pw one 1") is True  # still noted for this site
    offers.confirm_offer(key)
    assert offers.pending_offer(key).username == "me@example.com"
    assert offers.offer_login(key, SITE, None, "pw one 1") is False  # used up


def test_a_click_or_failed_attempt_before_the_real_submit_keeps_the_noted_username(sessions):
    key = _key(sessions)
    saved_logins.save_login(site=SITE, username="me@example.com", password="pw old 0", saved_by=OWNER_USER)
    offers.note_username(key, SITE, "me@example.com")
    with pytest.raises(KeyStoreError):
        offers.offer_login(key, SITE, None, "")  # a show-password click with the field still empty
    assert offers.offer_login(key, SITE, None, "pw old 0") is False  # the saved password: no offer
    assert offers.offer_login(key, SITE, None, "pw wrong 9") is True  # a failed attempt, never confirmed
    assert offers.offer_login(key, SITE, None, "pw one 1") is True  # the real submit
    assert offers.confirm_offer(key) is True
    assert offers.pending_offer(key) == offers.OfferView(SITE, "example.com", "me@example.com", True)


def test_confirming_or_saving_uses_up_the_noted_username(sessions):
    key = _key(sessions)
    offers.note_username(key, SITE, "me@example.com")
    assert offers.offer_login(key, SITE, None, "pw one 1") is True
    assert offers._usernames  # kept until the sign-in is confirmed
    offers.confirm_offer(key)
    assert offers._usernames == {}
    offers.note_username(key, SITE, "me@example.com")  # noted again after the confirm
    offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=SELECTION)
    assert offers._usernames == {}
    assert offers.offer_login(key, SITE, None, "pw two 2") is False


def test_a_username_noted_for_one_site_is_never_used_on_another(sessions):
    key = _key(sessions)
    offers.note_username(key, SITE, "me@example.com")
    assert offers.offer_login(key, "https://other.example", None, "pw one 1") is False
    assert offers.offer_login(key, "https://other.example", "someone", "pw one 1") is True
    offers.confirm_offer(key)
    assert offers.pending_offer(key) == offers.OfferView("https://other.example", "other.example", "someone", False)


def test_a_login_already_saved_with_this_password_gets_no_offer(sessions):
    key = _key(sessions)
    saved_logins.save_login(site=SITE, username="me", password="pw one 1", saved_by=OWNER_USER)
    assert offers.offer_login(key, SITE, "me", "pw one 1") is False
    assert offers.confirm_offer(key) is False
    assert offers.offer_login(key, SITE, "me", "pw new 2") is True
    offers.confirm_offer(key)
    assert offers.pending_offer(key).update is True


def test_drop_offer_drops_either_state(sessions):
    key = _key(sessions)
    offers.offer_login(key, SITE, "me", "pw one 1")
    offers.drop_offer(key)
    assert offers.confirm_offer(key) is False
    _confirmed(key)
    offers.drop_offer(key)
    assert offers.pending_offer(key) is None
    offers.drop_offer(key)  # nothing left: still fine


def test_a_drop_while_an_offer_is_being_checked_wins(sessions, monkeypatch):
    key = _key(sessions)
    checking = offers.logins_for_site

    def dropped_meanwhile(site, *, db=None):
        offers.drop_offer(key)  # the tab left the site while the database was read
        return checking(site, db=db)

    monkeypatch.setattr(offers, "logins_for_site", dropped_meanwhile)
    assert offers.offer_login(key, SITE, "me", "pw one 1") is False
    assert offers.confirm_offer(key) is False
    assert offers._claims == {}


def test_closing_the_browser_drops_its_offers_and_only_its_own(sessions):
    sessions["t-other"] = "s9"
    mine, other = _key(sessions), _key(sessions, "t-other")
    _confirmed(mine)
    offers.note_username(mine, SITE, "me")
    _confirmed(other)
    browser_control.browser_closed("t-mine")
    assert offers._offers.keys() == {other}
    assert offers._usernames == {}


def test_an_offer_from_an_earlier_browser_session_is_not_shown(sessions):
    _confirmed(_key(sessions))
    assert offers.pending_offer(offers.session_key_for("t-mine")) is not None
    sessions["t-mine"] = "s2"
    assert offers.pending_offer(offers.session_key_for("t-mine")) is None
    del sessions["t-mine"]
    assert offers.session_key_for("t-mine") is None


def test_a_restart_keeps_no_offer(sessions):
    _confirmed(_key(sessions))
    reloaded = importlib.reload(offers)
    try:
        assert reloaded._offers == {} and reloaded._usernames == {}
    finally:
        importlib.reload(offers)


@pytest.mark.parametrize("site", [
    f"https://localhost:{DEFAULT_BACKEND_PORT}",
    f"https://127.0.0.1:{DEFAULT_BACKEND_PORT}",
    f"https://127.8.9.1:{DEFAULT_BACKEND_PORT}",
    f"https://[::1]:{DEFAULT_BACKEND_PORT}",
    f"https://[::ffff:127.0.0.1]:{DEFAULT_BACKEND_PORT}",
    f"https://0.0.0.0:{DEFAULT_BACKEND_PORT}",
    f"https://app.localhost:{DEFAULT_BACKEND_PORT}",
    "https://localhost:47901",
    "https://localhost:3005",
])
def test_corsias_own_address_is_refused(sessions, monkeypatch, site):
    monkeypatch.setenv("BACKEND_PORT", "3005")
    key = _key(sessions)
    _confirmed(key)
    with pytest.raises(KeyStoreError, match="CORSIA itself"):
        offers.offer_login(key, site, "me", "pw one 1")
    assert offers.pending_offer(key) is None


def test_this_computers_name_and_the_outside_address_are_refused(sessions):
    key = _key(sessions)
    with pytest.raises(KeyStoreError, match="CORSIA itself"):
        offers.offer_login(key, f"https://{local_hostname()}:{DEFAULT_BACKEND_PORT}", "me", "pw one 1")
    set_devices_outside_address("home.example.net:8443")
    with pytest.raises(KeyStoreError, match="CORSIA itself"):
        offers.offer_login(key, "https://HOME.example.net:8443/", "me", "pw one 1")
    assert offers.offer_login(key, "https://home.example.net", "me", "pw one 1") is True
    assert offers.offer_login(key, "https://localhost:8443", "me", "pw one 1") is True


@pytest.mark.parametrize(
    "stored,site", [("home.example.net.", "https://home.example.net"), ("home.example.net.:8443", "https://home.example.net:8443")],
)
def test_an_outside_address_saved_with_a_trailing_dot_is_refused(sessions, stored, site):
    set_devices_outside_address(stored)
    with pytest.raises(KeyStoreError, match="CORSIA itself"):
        offers.offer_login(_key(sessions), site, "me", "pw one 1")
    assert offers.pending_offer(_key(sessions)) is None


def test_an_outside_address_that_is_not_a_site_refuses_the_offer(sessions):
    set_devices_outside_address("not a host!")
    with pytest.raises(KeyStoreError):
        offers.offer_login(_key(sessions), SITE, "me", "pw one 1")
    offers.confirm_offer(_key(sessions))
    assert offers.pending_offer(_key(sessions)) is None


def test_a_malformed_session_key_is_refused(sessions):
    for key in ("", "t-mine", ":s1", None):
        with pytest.raises(KeyStoreError):
            offers.offer_login(key, SITE, "me", "pw one 1")


def _seam_modules() -> set[str]:
    pattern = re.compile(r"\b(" + "|".join(SEAM) + r")\b")
    return {
        path.relative_to(BACKEND).as_posix()
        for path in BACKEND.rglob("*.py")
        if ".venv" not in path.parts and pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    }


def test_only_the_allowlisted_modules_can_make_or_confirm_an_offer():
    assert _seam_modules() <= SEAM_ALLOWLIST, (
        "A module outside the allowlist names the save-offer seam. The browser's capture of the person's "
        "own submit joins SEAM_ALLOWLIST on purpose, in its own reviewed change."
    )
    assert "infra/saved_login_offers.py" in _seam_modules()


# Routes


@pytest.mark.asyncio
async def test_get_answers_null_until_an_offer_is_confirmed_and_has_no_side_effects(client, sessions):
    empty = await client.get("/api/saved-logins/offer", params={"thread_id": "t-mine"}, headers=_person())
    assert empty.status_code == 200 and empty.json() == {"offer": None}
    offers.offer_login(_key(sessions), SITE, "me", "pw one 1")
    unconfirmed = await client.get("/api/saved-logins/offer", params={"thread_id": "t-mine"}, headers=_person())
    assert unconfirmed.json() == {"offer": None}
    offers.confirm_offer(_key(sessions))
    for _ in range(2):
        shown = await client.get("/api/saved-logins/offer", params={"thread_id": "t-mine"}, headers=_person())
        assert shown.status_code == 200
        offer = shown.json()["offer"]
        assert offer is not None
        _assert_view_fields(offer, SITE, "example.com", "me", False)


@pytest.mark.asyncio
async def test_get_answers_null_with_no_browser_open(client, sessions):
    del sessions["t-mine"]
    shown = await client.get("/api/saved-logins/offer", params={"thread_id": "t-mine"}, headers=_person())
    assert shown.status_code == 200 and shown.json() == {"offer": None}


@pytest.mark.asyncio
async def test_save_writes_the_login_as_the_person_and_drops_the_offer(client, sessions):
    _confirmed(_key(sessions), password="pw one 1")
    body = {'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': SELECTION}
    saved = await client.post("/api/saved-logins/offer/save", json=body, headers=_person())
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': SELECTION}
    [login] = saved_logins.list_logins()
    from infra import credential_scope
    assert credential_scope.get(get_db(), 'login', login.id)['selection'] == SELECTION
    assert (login.site, login.username, login.saved_by) == (SITE, "me@example.com", OWNER_USER)
    assert saved_logins.password_matches(login.id, "pw one 1")
    assert offers.pending_offer(_key(sessions)) is None
    again = await client.post("/api/saved-logins/offer/save", json=body, headers=_person())
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_save_with_an_id_a_newer_sign_in_replaced_is_refused_and_stores_nothing(client, sessions):
    key = _key(sessions)
    _confirmed(key, username="shown@example.com", password="pw shown 1")
    shown_id = _shown_id(key)
    _confirmed(key, username="newer@example.com", password="pw newer 2")
    refused = await client.post(
        "/api/saved-logins/offer/save", json={"thread_id": "t-mine", "offer_id": shown_id, 'selection': SELECTION}, headers=_person(),
    )
    assert refused.status_code == 409 and refused.json() == {"detail": offers.NO_OFFER}
    assert saved_logins.list_logins() == []
    still = offers.pending_offer(key)
    assert still is not None and still.username == "newer@example.com"
    saved = await client.post(
        "/api/saved-logins/offer/save", json={"thread_id": "t-mine", "offer_id": _shown_id(key), 'selection': SELECTION}, headers=_person(),
    )
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': SELECTION}
    [login] = saved_logins.list_logins()
    assert login.username == "newer@example.com"


@pytest.mark.asyncio
async def test_save_refuses_an_unconfirmed_offer_and_keeps_it(client, sessions):
    offers.offer_login(_key(sessions), SITE, "me", "pw one 1")
    held_id = offers._offers[_key(sessions)].offer_id
    refused = await client.post("/api/saved-logins/offer/save", json={'thread_id': 't-mine', 'offer_id': held_id, 'selection': SELECTION}, headers=_person())
    assert refused.status_code == 409
    assert saved_logins.list_logins() == []
    assert offers.confirm_offer(_key(sessions)) is True


@pytest.mark.asyncio
async def test_not_now_drops_the_offer_and_is_safe_to_repeat(client, sessions):
    _confirmed(_key(sessions))
    for _ in range(2):
        dropped = await client.post("/api/saved-logins/offer/not-now", json={"thread_id": "t-mine"}, headers=_person())
        assert dropped.status_code == 200
    assert offers.pending_offer(_key(sessions)) is None
    assert saved_logins.list_logins() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b'{"thread_id": 3}', b"not json", b"\xff", b"{" * 2000])
async def test_a_malformed_body_is_a_fixed_refusal(client, sessions, body):
    refused = await client.post("/api/saved-logins/offer/save", content=body, headers=_person())
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Couldn’t do that: the request didn’t name a valid chat. Send it again with the chat’s id."}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"thread_id": "t-mine"},
    {"thread_id": "t-mine", "offer_id": None},
    {"thread_id": "t-mine", "offer_id": 3},
    {"thread_id": "t-mine", "offer_id": ""},
    {"thread_id": "t-mine", "offer_id": []},
])
async def test_save_without_a_string_offer_id_is_a_fixed_refusal(client, sessions, body):
    _confirmed(_key(sessions))
    refused = await client.post("/api/saved-logins/offer/save", json=body, headers=_person())
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Couldn’t save the login: the request didn’t name the offer. Read the chat’s offer again, then send its offer_id."}
    assert offers.pending_offer(_key(sessions)) is not None  # the shown offer is untouched
    assert saved_logins.list_logins() == []


_UNREADABLE = "The key store file could not be read."


def _unreadable_store(*_args, **_kwargs):
    raise KeyStoreError(_UNREADABLE)


@pytest.mark.asyncio
async def test_save_with_no_offer_answers_409_with_its_text(client, sessions):
    refused = await client.post("/api/saved-logins/offer/save", json={"thread_id": "t-mine", "offer_id": "0" * 32}, headers=_person())
    assert refused.status_code == 409
    assert refused.json() == {"detail": offers.NO_OFFER}


@pytest.mark.asyncio
async def test_a_failed_save_answers_500_keeps_the_offer_and_can_be_pressed_again(client, sessions, monkeypatch, caplog):
    _confirmed(_key(sessions))
    body = {'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': SELECTION}
    with monkeypatch.context() as failing, caplog.at_level(logging.ERROR, logger=saved_logins_api.__name__):
        failing.setattr(saved_logins.key_store_values, "put", _unreadable_store)
        failed = await client.post("/api/saved-logins/offer/save", json=body, headers=_person())
    assert failed.status_code == 500
    assert failed.json() == {"detail": "Couldn’t save the login. Try again."}
    [record] = [record for record in caplog.records if record.name == saved_logins_api.__name__]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == f"Saving a login for thread t-mine failed: {_UNREADABLE}"
    assert saved_logins.list_logins() == []
    assert get_db().execute("SELECT count(*) FROM credential_scopes WHERE kind='login'").fetchone()[0] == 0
    shown = await client.get("/api/saved-logins/offer", params={'thread_id': 't-mine'}, headers=_person())
    offer = shown.json()["offer"]
    assert offer is not None
    _assert_view_fields(offer, SITE, "example.com", "me@example.com", False)
    saved = await client.post("/api/saved-logins/offer/save", json=body, headers=_person())
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': SELECTION}
    [login] = saved_logins.list_logins()
    from infra import credential_scope
    assert credential_scope.get(get_db(), 'login', login.id)['selection'] == SELECTION
    assert login.username == "me@example.com" and saved_logins.password_matches(login.id, "pw one 1")
    assert offers.pending_offer(_key(sessions)) is None and offers._claims == {}


def test_a_save_that_raises_anything_else_keeps_the_offer_and_raises_it(sessions, monkeypatch):
    key = _key(sessions)
    _confirmed(key)
    shown_id = _shown_id(key)

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(saved_logins.key_store_values, "put", locked)
    with pytest.raises(sqlite3.OperationalError):
        offers.save_offer(key, shown_id, saved_by=OWNER_USER, selection=SELECTION)
    assert offers.pending_offer(key) == offers.OfferView(SITE, "example.com", "me@example.com", False)
    assert _shown_id(key) == shown_id  # the put-back keeps the id, so Save can be pressed again
    assert offers._claims == {}


def test_a_newer_offer_during_a_failing_save_is_not_overwritten(sessions, monkeypatch):
    key = _key(sessions)
    _confirmed(key)
    shown_id = _shown_id(key)

    def newer_then_fail(*_args, **_kwargs):
        _confirmed(key, username="newer@example.com", password="pw two 2")
        _unreadable_store()

    monkeypatch.setattr(saved_logins.key_store_values, "put", newer_then_fail)
    with pytest.raises(KeyStoreError):
        offers.save_offer(key, shown_id, saved_by=OWNER_USER, selection=SELECTION)
    assert offers.pending_offer(key) == offers.OfferView(SITE, "example.com", "newer@example.com", False)
    assert offers._claims == {}


def test_a_newer_sign_in_cant_replace_the_offered_one(sessions):
    key = _key(sessions)
    _confirmed(key, username="shown@example.com", password="pw shown 1")
    shown_id = _shown_id(key)
    assert offers.offer_login(key, SITE, "newer@example.com", "pw newer 2") is True
    offers.confirm_offer(key)
    newer_id = _shown_id(key)
    assert shown_id != newer_id
    with pytest.raises(KeyStoreError, match="Saving isn’t available for this sign-in"):
        offers.save_offer(key, shown_id, saved_by=OWNER_USER, selection=SELECTION)
    assert saved_logins.logins_for_site(SITE) == []
    assert _shown_id(key) == newer_id  # the stale refusal leaves the newer offer untouched
    login_id = offers.save_offer(key, newer_id, saved_by=OWNER_USER, selection=SELECTION)
    [login] = saved_logins.list_logins()
    assert (login.id, login.username) == (login_id, "newer@example.com")


@pytest.mark.parametrize("drop", ["not now", "browser closed"])
def test_a_drop_during_a_failing_save_is_not_undone(sessions, monkeypatch, drop):
    key = _key(sessions)
    _confirmed(key)
    shown_id = _shown_id(key)

    def dropped_then_fail(*_args, **_kwargs):
        if drop == "not now":
            offers.drop_offer(key)
        else:
            offers.drop_thread("t-mine")
        _unreadable_store()

    monkeypatch.setattr(saved_logins.key_store_values, "put", dropped_then_fail)
    with pytest.raises(KeyStoreError):
        offers.save_offer(key, shown_id, saved_by=OWNER_USER, selection=SELECTION)
    assert offers._offers == {} and offers._claims == {}


@pytest.mark.asyncio
async def test_another_persons_thread_with_their_agent_selected_is_not_found(client, sessions):
    sessions['t-other'] = 's9'
    key = _key(sessions, 't-other')
    _confirmed(key)
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': ['t-other']}
    shown = await client.get('/api/saved-logins/offer', params={'thread_id': 't-other'}, headers=_person())
    saved = await client.post('/api/saved-logins/offer/save', json={'thread_id': 't-other', 'offer_id': _shown_id(key), 'selection': selection}, headers=_person())
    dropped = await client.post('/api/saved-logins/offer/not-now', json={'thread_id': 't-other'}, headers=_person())
    assert [shown.status_code, saved.status_code, dropped.status_code] == [404, 404, 404]
    assert offers.pending_offer(key) is not None


@pytest.mark.asyncio
async def test_another_persons_thread_is_not_found(client, sessions):
    sessions["t-other"] = "s9"
    _confirmed(_key(sessions, "t-other"))
    shown = await client.get("/api/saved-logins/offer", params={"thread_id": "t-other"}, headers=_person())
    saved = await client.post("/api/saved-logins/offer/save", json={'thread_id': 't-other', 'offer_id': '0' * 32, 'selection': SELECTION}, headers=_person())
    dropped = await client.post("/api/saved-logins/offer/not-now", json={"thread_id": "t-other"}, headers=_person())
    assert [shown.status_code, saved.status_code, dropped.status_code] == [404, 404, 404]
    assert offers.pending_offer(_key(sessions, "t-other")) is not None


@pytest.mark.asyncio
async def test_list_and_delete(client, sessions):
    login_id = saved_logins.save_login(site=SITE, username="me", password="pw one 1", saved_by=OWNER_USER)
    listed = await client.get("/api/saved-logins", headers=_person())
    assert listed.status_code == 200
    assert [(row["id"], row["site"], row["username"]) for row in listed.json()["logins"]] == [(login_id, SITE, "me")]
    assert "pw one 1" not in listed.text
    deleted = await _delete(client, login_id)
    assert deleted.status_code == 200 and deleted.json() == {"deleted": login_id}
    assert saved_logins.list_logins() == []
    missing = await _delete(client, login_id)
    assert missing.status_code == 404


async def _delete(client, login_id: str, password: str | None = TEST_PASSWORD, token: str = OWNER_SESSION_TOKEN):
    """Delete as the person does in Settings: the session in the header, the account password in the body."""
    return await client.request(
        "DELETE", f"/api/saved-logins/{login_id}", headers=_person(token),
        json={} if password is None else {"password": password},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("password,status,code", [(None, 400, "password_required"), ("not-the-password-0123", 403, "password_mismatch")])
async def test_delete_without_the_right_password_keeps_the_login(client, sessions, password, status, code):
    login_id = saved_logins.save_login(site=SITE, username="me", password="pw one 1", saved_by=OWNER_USER)
    refused = await _delete(client, login_id, password)
    assert refused.status_code == status
    assert refused.json()["detail"]["code"] == code
    assert "not-the-password-0123" not in refused.text and TEST_PASSWORD not in refused.text
    assert [row.id for row in saved_logins.list_logins()] == [login_id]


@pytest.mark.asyncio
async def test_delete_with_no_body_keeps_the_login(client, sessions):
    login_id = saved_logins.save_login(site=SITE, username="me", password="pw one 1", saved_by=OWNER_USER)
    refused = await client.delete(f"/api/saved-logins/{login_id}", headers=_person())
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "password_required"
    assert [row.id for row in saved_logins.list_logins()] == [login_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [b"[]", b'"text"', b"{not json", b'{"password": "' + b"a" * 9000 + b'"}'])
async def test_delete_with_an_oversize_or_non_object_body_is_refused_and_keeps_the_login(client, sessions, raw):
    login_id = saved_logins.save_login(site=SITE, username="me", password="a-saved-password-0123", saved_by=OWNER_USER)
    refused = await client.request(
        "DELETE", f"/api/saved-logins/{login_id}", headers={**_person(), "Content-Type": "application/json"}, content=raw,
    )
    assert refused.status_code == 400 and refused.json()["detail"]["code"] == "invalid_request"
    assert TEST_PASSWORD not in refused.text
    assert [row.id for row in saved_logins.list_logins()] == [login_id]


@pytest.mark.asyncio
async def test_three_wrong_passwords_on_delete_end_that_session_only(client, sessions):
    login_id = saved_logins.save_login(site=SITE, username="me", password="pw one 1", saved_by=OWNER_USER)
    wrong = [await _delete(client, login_id, "not-the-password-0123") for _ in range(3)]
    assert [r.status_code for r in wrong] == [403, 403, 401]
    assert wrong[2].json()["detail"]["code"] == "signed_out"
    after = await _delete(client, login_id)
    assert after.status_code == 401
    assert [row.id for row in saved_logins.list_logins()] == [login_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("login_id", ["0" * 32, "not-an-id"])
async def test_deleting_a_login_that_is_not_there_says_so(client, sessions, login_id):
    missing = await _delete(client, login_id)
    assert missing.status_code == 404
    assert missing.json() == {"detail": "There’s no saved login to delete."}


_ROUTES = [
    ("GET", "/api/saved-logins/offer?thread_id=t-mine", None),
    ('GET', '/api/saved-logins/offer/options?thread_id=t-mine', None),
    ("POST", "/api/saved-logins/offer/save", {'thread_id': 't-mine', 'offer_id': '0' * 32, 'selection': SELECTION}),
    ("POST", "/api/saved-logins/offer/not-now", {"thread_id": "t-mine"}),
    ('POST', '/api/saved-logins/offer/never', {'thread_id': 't-mine', 'site': SITE}),
    ('GET', '/api/saved-logins/never-sites', None),
    ('DELETE', '/api/saved-logins/never-sites', {'site': SITE}),
    ("GET", "/api/saved-logins", None),
    ("DELETE", "/api/saved-logins/" + "0" * 32, None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", _ROUTES)
async def test_an_agent_token_is_refused_on_every_route(client, sessions, method, path, body):
    _confirmed(_key(sessions))
    login_id = saved_logins.save_login(site=SITE, username="kept", password="pw two 2", saved_by=OWNER_USER)
    for headers in (_person(OWNER_TOKEN), {}):
        refused = await client.request(method, path.replace("0" * 32, login_id), json=body, headers=headers)
        assert refused.status_code in {401, 403}, (method, path, refused.status_code)
        assert "pw one 1" not in refused.text and "me@example.com" not in refused.text
    assert offers.pending_offer(_key(sessions)) is not None
    assert [login.id for login in saved_logins.list_logins()] == [login_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", _ROUTES)
async def test_a_session_in_the_url_reads_but_changes_nothing(client, sessions, method, path, body):
    _confirmed(_key(sessions))
    login_id = saved_logins.save_login(site=SITE, username="kept", password="pw two 2", saved_by=OWNER_USER)
    route, _, query = path.replace("0" * 32, login_id).partition("?")
    url_session = dict(parse_qsl(query)) | {"token": OWNER_SESSION_TOKEN}
    answered = await client.request(method, route, json=body, params=url_session)
    assert answered.status_code == (200 if method == "GET" else 401), (method, path, answered.status_code)
    assert offers.pending_offer(_key(sessions)) is not None
    assert [login.id for login in saved_logins.list_logins()] == [login_id]


def test_every_route_is_the_persons_alone():
    from infra.auth import require_human_user

    routes = [route for route in saved_logins_api.router.routes if route.path.startswith("/api/saved-logins")]
    assert len(routes) == len(_ROUTES)
    for route in routes:
        if route.methods == {"GET"}:
            expected = require_human_user
        elif route.methods == {"DELETE"} and route.path == '/api/saved-logins/{login_id}':
            expected = saved_logins_api._human_session  # the session and the account password, as Keys' writes
        else:
            expected = saved_logins_api.require_person_write
        assert any(dep.call is expected for dep in route.dependant.dependencies), route.path


def test_new_offer_saves_its_scope_in_the_same_transaction(sessions, monkeypatch):
    from infra import credential_scope

    key = _key(sessions)
    selection = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}
    _confirmed(key)
    original = credential_scope.set_selection

    def fail_scope(*args, **kwargs):
        original(*args, **kwargs)
        raise sqlite3.OperationalError('scope write failed')

    with monkeypatch.context() as failing:
        failing.setattr(credential_scope, 'set_selection', fail_scope)
        with pytest.raises(sqlite3.OperationalError, match='scope write failed'):
            offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=selection)
    assert saved_logins.list_logins() == []
    assert get_db().execute("SELECT count(*) FROM credential_scopes WHERE kind='login'").fetchone()[0] == 0
    assert offers.pending_offer(key) is not None

    login_id = offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=selection)
    assert credential_scope.get(get_db(), 'login', login_id)['selection'] == selection
    assert offers.pending_offer(key) is None


@pytest.mark.parametrize('update', [False, True])
def test_failed_offer_commit_rolls_back_login_and_scope(sessions, update):
    from infra import credential_scope, database
    from infra.database import write_transaction

    db = get_db()
    key = _key(sessions)
    login_id = None
    old_scope = None
    if update:
        login_id = saved_logins.save_login(site=SITE, username='me@example.com', password=TEST_PASSWORD, saved_by=OWNER_USER)
        with write_transaction(None, scope='test_initial_scope') as conn:
            credential_scope.set_selection(conn, 'login', login_id, SELECTION, expected_revision=0)
        old_scope = credential_scope.get(db, 'login', login_id)
    _confirmed(key)

    class FailCommit(database._NoOpClose):
        def commit(self):
            raise sqlite3.OperationalError('offer commit failed')

    args = {} if update else {'selection': SELECTION}
    with pytest.raises(sqlite3.OperationalError, match='offer commit failed'):
        offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, db=FailCommit(db), **args)
    assert offers.pending_offer(key) is not None
    if update:
        assert saved_logins.password_matches(login_id, TEST_PASSWORD)
        assert credential_scope.get(db, 'login', login_id) == old_scope
    else:
        assert saved_logins.list_logins() == []
        assert db.execute("SELECT count(*) FROM credential_scopes WHERE kind='login'").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM key_store_entries WHERE name LIKE ?", (saved_logins.LOGIN_PREFIX + '%',)).fetchone()[0] == 0


def test_offer_updates_preserve_scope_and_deleted_update_defaults_to_empty(sessions):
    from infra import credential_scope

    key = _key(sessions)
    selection = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}
    _confirmed(key)
    login_id = offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=selection)
    original = credential_scope.get(get_db(), 'login', login_id)
    _confirmed(key, password='another password')  # gitleaks:allow - a fake fixture value
    assert offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER) == login_id
    assert credential_scope.get(get_db(), 'login', login_id) == original

    _confirmed(key, password='yet another password')  # gitleaks:allow - a fake fixture value
    saved_logins.delete_login(login_id)
    replacement = offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER)
    assert credential_scope.get(get_db(), 'login', replacement)['selection'] == {
        'everyone': False, 'projects': [], 'outside': False, 'agents': [],
    }


def test_new_offer_that_becomes_an_update_preserves_existing_scope(sessions):
    from infra import credential_scope
    from infra.database import write_transaction

    key = _key(sessions)
    _confirmed(key)
    login_id = saved_logins.save_login(site=SITE, username='me@example.com',
                                       password='first password', saved_by=OWNER_USER)  # gitleaks:allow - a fake fixture value
    original_selection = {'everyone': True, 'projects': [], 'outside': False, 'agents': []}
    with write_transaction(None, scope='test_initial_scope') as conn:
        credential_scope.set_selection(conn, 'login', login_id, original_selection, expected_revision=0)
    original = credential_scope.get(get_db(), 'login', login_id)
    offered_selection = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}
    assert offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=offered_selection) == login_id
    assert credential_scope.get(get_db(), 'login', login_id) == original


def test_new_offer_that_becomes_an_update_ignores_a_newly_inactive_selection(sessions):
    from infra import credential_scope
    from infra.database import write_transaction

    db = get_db()
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES ('project','Project','active','t','t')")
    db.commit()
    key = _key(sessions)
    _confirmed(key)
    login_id = saved_logins.save_login(site=SITE, username='me@example.com', password='old-value', saved_by=OWNER_USER)  # gitleaks:allow
    original = {'everyone': True, 'projects': [], 'outside': False, 'agents': []}
    with write_transaction(None, scope='test_initial_scope') as conn:
        credential_scope.set_selection(conn, 'login', login_id, original, expected_revision=0)
    before = credential_scope.get(db, 'login', login_id)
    db.execute("UPDATE projects SET status='archived' WHERE id='project'")
    db.commit()
    selection = {'everyone': False, 'projects': ['project'], 'outside': False, 'agents': []}
    assert offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=selection) == login_id
    assert credential_scope.get(db, 'login', login_id) == before


@pytest.mark.asyncio
async def test_inactive_project_defaults_to_empty_and_rejects_its_agent(client, sessions):
    from infra import credential_scope

    db = get_db()
    db.execute("INSERT INTO projects (id,name,status,created_at,updated_at) VALUES ('old','Old','archived','t','t')")
    db.execute("UPDATE threads SET project_id='old' WHERE id='t-mine'")
    db.commit()
    _confirmed(_key(sessions))
    options = await client.get('/api/saved-logins/offer/options', params={'thread_id': 't-mine'}, headers=_person())
    empty = {'everyone': False, 'projects': [], 'outside': False, 'agents': []}
    assert options.status_code == 200 and options.json()['selection'] == empty
    bad = {**empty, 'agents': ['t-mine']}
    refused = await client.post('/api/saved-logins/offer/save',
                                json={'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': bad}, headers=_person())
    assert refused.status_code == 400 and refused.json() == {'detail': 'Couldn’t use that choice. Choose who can use it and try again.'}
    assert offers.pending_offer(_key(sessions)) is not None
    saved = await client.post('/api/saved-logins/offer/save',
                              json={'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': empty}, headers=_person())
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': empty}
    [login] = saved_logins.list_logins()
    assert credential_scope.get(db, 'login', login.id)['selection'] == empty


@pytest.mark.asyncio
async def test_a_selection_of_1500_of_the_persons_own_chats_saves(client, sessions):
    """A selection as large as a person with very many chats can send is answered, not refused for its size.

    The save reads its body the way the Settings scope route reads one, which sets no ceiling either; the ids are
    what get checked, one by one, and every one of these belongs to the person sending it.
    """
    from infra import credential_scope

    db = get_db()
    chats = [f'00000000-0000-4000-8000-{n:012d}' for n in range(1500)]
    db.executemany("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                   [(chat, OWNER_USER, f'Chat {chat}', 't', 't') for chat in chats])
    db.commit()
    _confirmed(_key(sessions))
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': chats}
    body = {'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': selection}
    assert len(json.dumps(body).encode()) > 60_000

    saved = await client.post('/api/saved-logins/offer/save', json=body, headers=_person())
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': selection}
    [login] = saved_logins.list_logins()
    assert credential_scope.get(db, 'login', login.id)['selection'] == selection


@pytest.mark.asyncio
async def test_a_large_body_naming_another_persons_chats_is_refused_by_the_selection_check(client, sessions):
    """The same size and shape is refused when none of those ids is the person's: the check is ownership, not room."""
    db = get_db()
    foreign = [f'00000001-0000-4000-8000-{n:012d}' for n in range(1500)]
    db.executemany("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                   [(chat, OTHER_USER, f'Chat {chat}', 't', 't') for chat in foreign])
    db.commit()
    _confirmed(_key(sessions))
    selection = {'everyone': False, 'projects': [], 'outside': False, 'agents': foreign}
    body = {'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': selection}
    assert len(json.dumps(body).encode()) > 60_000

    refused = await client.post('/api/saved-logins/offer/save', json=body, headers=_person())
    assert refused.status_code == 400 and refused.json() == {'detail': 'Couldn’t use that choice. Choose who can use it and try again.'}
    assert offers.pending_offer(_key(sessions)) is not None
    assert saved_logins.list_logins() == []


@pytest.mark.asyncio
async def test_empty_selection_requires_a_fill_approval(client, sessions, monkeypatch):
    from infra import credential_scope, saved_login_fills, saved_login_scope

    monkeypatch.setattr(saved_login_fills, '_approvals', {})
    _confirmed(_key(sessions))
    empty = {'everyone': False, 'projects': [], 'outside': False, 'agents': []}
    saved = await client.post('/api/saved-logins/offer/save',
                              json={'thread_id': 't-mine', 'offer_id': _shown_id(_key(sessions)), 'selection': empty}, headers=_person())
    assert saved.status_code == 200
    [login] = saved_logins.list_logins()
    assert credential_scope.get(get_db(), 'login', login.id)['selection'] == empty
    assert not saved_login_scope.may_fill('t-mine', login.id)
    assert saved_login_fills.request_fill('t-mine', login.id)['state'] == 'awaiting_user'


@pytest.mark.asyncio
async def test_never_can_be_undone_only_for_the_person(client, sessions):
    from infra import saved_login_never_sites

    _confirmed(_key(sessions))
    suppressed = await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())
    assert suppressed.status_code == 200 and suppressed.json() == {'offer': None}
    assert (await client.get('/api/saved-logins/never-sites', headers=_person())).json() == {'sites': [SITE]}
    saved_login_never_sites.add(get_db(), OTHER_USER, SITE)
    get_db().commit()
    removed = await client.request('DELETE', '/api/saved-logins/never-sites', json={'site': SITE}, headers=_person())
    assert removed.status_code == 200
    assert not saved_login_never_sites.contains(get_db(), OWNER_USER, SITE)
    assert saved_login_never_sites.contains(get_db(), OTHER_USER, SITE)
    assert offers.offer_login(_key(sessions), SITE, 'me', 'password') is True  # gitleaks:allow - a fake fixture value


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [{'thread_id': 't-mine'}, {'thread_id': 't-mine', 'selection': {}}])
async def test_new_offer_refuses_missing_or_invalid_selection(client, sessions, body):
    key = _key(sessions)
    _confirmed(key)
    body = {**body, 'offer_id': _shown_id(key)}
    refused = await client.post('/api/saved-logins/offer/save', json=body, headers=_person())
    assert refused.status_code == 400 and refused.json() == {'detail': 'Couldn’t use that choice. Choose who can use it and try again.'}
    assert offers.pending_offer(key) is not None
    assert saved_logins.list_logins() == []


@pytest.mark.asyncio
async def test_update_offer_refuses_selection_then_returns_existing_place(client, sessions):
    from infra import credential_scope
    from infra.database import write_transaction

    login_id = saved_logins.save_login(site=SITE, username='me@example.com', password=TEST_PASSWORD, saved_by=OWNER_USER)
    with write_transaction(None, scope='test_initial_scope') as conn:
        credential_scope.set_selection(conn, 'login', login_id, SELECTION, expected_revision=0)
    before = credential_scope.get(get_db(), 'login', login_id)
    key = _key(sessions)
    _confirmed(key)
    refused = await client.post('/api/saved-logins/offer/save', json={'thread_id': 't-mine', 'offer_id': _shown_id(key), 'selection': SELECTION}, headers=_person())
    assert refused.status_code == 400 and refused.json() == {'detail': 'Couldn’t use that choice. Choose who can use it and try again.'}
    assert offers.pending_offer(key) is not None
    assert credential_scope.get(get_db(), 'login', login_id) == before
    saved = await client.post('/api/saved-logins/offer/save', json={'thread_id': 't-mine', 'offer_id': _shown_id(key)}, headers=_person())
    assert saved.status_code == 200 and saved.json() == {'saved': True, 'place': SELECTION}
    assert credential_scope.get(get_db(), 'login', login_id) == before


@pytest.mark.asyncio
async def test_failed_never_keeps_the_offer_for_retry(client, sessions, monkeypatch):
    from infra import saved_login_never_sites

    key = _key(sessions)
    _confirmed(key)
    with monkeypatch.context() as failing:
        failing.setattr(saved_login_never_sites, 'add', lambda *_args: (_ for _ in ()).throw(sqlite3.OperationalError()))
        result = await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())
    assert result.status_code == 500 and result.json() == {'detail': 'Couldn’t save that choice. Try again.'}
    assert offers.pending_offer(key) is not None
    assert (await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())).status_code == 200


@pytest.mark.asyncio
async def test_never_after_offer_closes_records_site_idempotently_and_refuses_bad_site(client, sessions):
    body = {'thread_id': 't-mine', 'site': SITE}
    for _ in range(2):
        result = await client.post('/api/saved-logins/offer/never', json=body, headers=_person())
        assert result.status_code == 200 and result.json() == {'offer': None}
    assert (await client.get('/api/saved-logins/never-sites', headers=_person())).json() == {'sites': [SITE]}
    result = await client.post('/api/saved-logins/offer/never', json={**body, 'site': 'not a site'}, headers=_person())
    assert result.status_code == 400
    assert (await client.get('/api/saved-logins/never-sites', headers=_person())).json() == {'sites': [SITE]}


@pytest.mark.asyncio
async def test_never_names_shown_site_and_keeps_newer_offer_for_another_site(client, sessions):
    newer = 'https://other.example.org'
    key = _key(sessions)
    _confirmed(key, newer)
    result = await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())
    assert result.status_code == 200
    assert (await client.get('/api/saved-logins/never-sites', headers=_person())).json() == {'sites': [SITE]}
    assert offers.pending_offer(key).site == newer


@pytest.mark.asyncio
async def test_never_from_closed_offer_drops_matching_offer_in_another_session(client, sessions):
    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')", ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    second = _key(sessions, 't-second')
    _confirmed(second)
    result = await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())
    assert result.status_code == 200
    assert offers.pending_offer(second) is None
    assert (await client.get('/api/saved-logins/never-sites', headers=_person())).json() == {'sites': [SITE]}


def test_never_for_other_site_does_not_cancel_same_session_claimed_save(sessions, monkeypatch):
    from infra import credential_scope, saved_login_never_sites

    key = _key(sessions)
    newer = 'https://other.example.org'
    _confirmed(key, newer)
    original = credential_scope.selection_value
    called = False

    def never_during_save(selection):
        nonlocal called
        if not called:
            called = True
            offers.never_offer(key, SITE, person_id=OWNER_USER)
        return original(selection)

    monkeypatch.setattr(credential_scope, 'selection_value', never_during_save)
    login_id = offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=SELECTION)
    assert saved_logins.get_login(login_id).site == newer
    assert saved_login_never_sites.contains(get_db(), OWNER_USER, SITE)
    assert not saved_login_never_sites.contains(get_db(), OWNER_USER, newer)


@pytest.mark.asyncio
async def test_a_failed_never_logs_the_type_only_and_never_the_secret(client, sessions, monkeypatch, caplog):
    """The offer in scope carries the password, so a Never failure logs neither its text nor a traceback."""
    from infra import saved_login_never_sites

    secret = "hunter2-not-a-real-password"  # gitleaks:allow - a fake fixture value
    key = _key(sessions)
    _confirmed(key)
    with monkeypatch.context() as failing, caplog.at_level(logging.ERROR, logger=saved_logins_api.__name__):
        failing.setattr(saved_login_never_sites, 'add',
                        lambda *_args: (_ for _ in ()).throw(sqlite3.OperationalError(secret)))
        result = await client.post('/api/saved-logins/offer/never', json={'thread_id': 't-mine', 'site': SITE}, headers=_person())
    assert result.status_code == 500 and result.json() == {'detail': 'Couldn’t save that choice. Try again.'}
    [record] = [record for record in caplog.records if record.name == saved_logins_api.__name__]
    assert record.levelno == logging.ERROR
    assert record.getMessage() == 'Saving a Never choice for thread t-mine failed: OperationalError'
    assert record.exc_info is None, 'a formatted traceback would carry the exception text'
    leaked = caplog.text + "".join(repr(record.msg) + repr(record.args) for record in caplog.records)
    assert secret not in leaked
    assert offers.pending_offer(key) is not None


def test_a_capture_without_a_thread_owner_cannot_offer_or_write_never(sessions):
    assert offers.offer_login('missing-thread:session', SITE, 'me', 'password') is False  # gitleaks:allow - a fake fixture value
    assert offers.pending_offer('missing-thread:session') is None
    with pytest.raises(KeyStoreError, match='Saving isn’t available'):
        offers.never_offer('missing-thread:session', SITE, person_id=OWNER_USER)
    assert get_db().execute('SELECT count(*) FROM saved_login_never_sites').fetchone()[0] == 0


def test_never_suppresses_same_person_and_site_across_sessions(sessions):
    from infra import saved_login_never_sites

    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
               ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    sessions['t-other'] = 's9'
    first, second, other = (_key(sessions, thread) for thread in ('t-mine', 't-second', 't-other'))
    _confirmed(first)
    _confirmed(second)
    _confirmed(other)
    offers.never_offer(first, SITE, person_id=OWNER_USER)
    assert saved_login_never_sites.contains(db, OWNER_USER, SITE)
    assert offers.pending_offer(first) is None and offers.pending_offer(second) is None
    assert offers.pending_offer(other) is not None
    assert offers.offer_login(first, SITE, 'me', 'password') is False  # gitleaks:allow - a fake fixture value
    assert offers.offer_login(first, 'https://sub.example.com', 'me', 'password') is True  # gitleaks:allow - a fake fixture value


SECRET = 'secret-offer-password-value'  # gitleaks:allow - a fake fixture value


def _unreadable_never(*_args):
    """A Never-list read that fails, carrying the offer's own password in the exception text."""
    raise sqlite3.OperationalError(SECRET)


def _warnings(caplog) -> list:
    return [record for record in caplog.records if record.name == offers.__name__ and record.levelno == logging.WARNING]


def test_a_failed_never_read_still_offers_and_warns_once(sessions, monkeypatch, caplog):
    """A Never list that cannot be read must not hide the offer: a tap is cheaper than a missing offer."""
    from infra import saved_login_never_sites

    key = _key(sessions)
    with monkeypatch.context() as failing, caplog.at_level(logging.WARNING, logger=offers.__name__):
        failing.setattr(saved_login_never_sites, 'contains', _unreadable_never)
        assert offers.offer_login(key, SITE, 'me', SECRET) is True
        assert offers.confirm_offer(key) is True
    assert offers.pending_offer(key) is not None
    [record] = _warnings(caplog)
    assert SITE in record.getMessage() and 'OperationalError' in record.getMessage()
    assert SECRET not in caplog.text


def test_a_failed_never_read_on_read_back_still_shows_the_offer_and_warns_once(sessions, monkeypatch, caplog):
    """The read-back guard falls open too, so a person mid-offer is not silently left without one."""
    from infra import saved_login_never_sites

    key = _key(sessions)
    assert offers.offer_login(key, SITE, 'me', SECRET) is True
    assert offers.confirm_offer(key) is True
    with monkeypatch.context() as failing, caplog.at_level(logging.WARNING, logger=offers.__name__):
        failing.setattr(saved_login_never_sites, 'contains', _unreadable_never)
        view = offers.pending_offer(key)
    assert view is not None and view.site == SITE
    [record] = _warnings(caplog)
    assert SITE in record.getMessage() and 'OperationalError' in record.getMessage()
    assert SECRET not in caplog.text


def test_a_failed_owner_lookup_still_offers_nothing(sessions, monkeypatch, caplog):
    """The read that binds an offer to a person still fails closed: an unbound offer cannot be filtered."""
    key = _key(sessions)

    def no_database():
        raise sqlite3.OperationalError(SECRET)

    with monkeypatch.context() as failing, caplog.at_level(logging.WARNING, logger=offers.__name__):
        failing.setattr(offers, 'get_db', no_database)
        assert offers.offer_login(key, SITE, 'me', SECRET) is False
    assert offers.pending_offer(key) is None
    # Closed, and now said out loud, but only as the site and the exception's type name: the offer this call
    # would have made holds the password, so the exception's own message may never reach the log.
    [record] = _warnings(caplog)
    assert SITE in record.getMessage() and 'OperationalError' in record.getMessage()
    leaked = caplog.text + ''.join(repr(record.msg) + repr(record.args) for record in caplog.records)
    assert SECRET not in leaked


def test_never_invalidates_an_inflight_offer_for_the_same_site(sessions, monkeypatch):
    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
               ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    first, second = _key(sessions), _key(sessions, 't-second')
    _confirmed(first)
    original = offers._checked_offer

    def never_during_check(*args):
        offers.never_offer(first, SITE, person_id=OWNER_USER)
        return original(*args)

    monkeypatch.setattr(offers, '_checked_offer', never_during_check)
    assert offers.offer_login(second, SITE, 'me', 'password') is False  # gitleaks:allow - a fake fixture value
    assert offers.pending_offer(second) is None


def test_never_prevents_a_failed_save_restoring_another_sessions_offer(sessions, monkeypatch):
    from infra import credential_scope, saved_login_never_sites

    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
               ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    first, second = _key(sessions), _key(sessions, 't-second')
    _confirmed(first)
    _confirmed(second)

    def fail_after_never(selection_value):
        offers.never_offer(first, SITE, person_id=OWNER_USER)
        raise ValueError('Invalid credential scope')

    monkeypatch.setattr(credential_scope, 'selection_value', fail_after_never)
    with pytest.raises(ValueError):
        offers.save_offer(second, _shown_id(second), saved_by=OWNER_USER, selection=SELECTION)
    saved_login_never_sites.remove(db, OWNER_USER, SITE)
    db.commit()
    assert offers.pending_offer(second) is None


def test_never_prevents_a_failed_never_restoring_another_sessions_offer(sessions, monkeypatch):
    from contextlib import contextmanager
    from infra import saved_login_never_sites

    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
               ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    first, second = _key(sessions), _key(sessions, 't-second')
    _confirmed(first)
    _confirmed(second)
    original = offers.write_transaction
    called = False

    @contextmanager
    def fail_after_other_never(*args, **kwargs):
        nonlocal called
        if not called:
            called = True
            offers.never_offer(first, SITE, person_id=OWNER_USER)
            raise RuntimeError('write failed')
        with original(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(offers, 'write_transaction', fail_after_other_never)
    with pytest.raises(RuntimeError, match='write failed'):
        offers.never_offer(second, SITE, person_id=OWNER_USER)
    saved_login_never_sites.remove(db, OWNER_USER, SITE)
    db.commit()
    assert offers.pending_offer(second) is None


def test_never_does_not_cancel_another_sessions_claimed_save(sessions, monkeypatch):
    from infra import credential_scope, saved_login_never_sites

    db = get_db()
    db.execute("INSERT INTO threads (id, user_id, model, created_at, updated_at) VALUES (?, ?, 'm', 't', 't')",
               ('t-second', OWNER_USER))
    db.commit()
    sessions['t-second'] = 's2'
    first, second = _key(sessions), _key(sessions, 't-second')
    _confirmed(first)
    _confirmed(second)
    original = credential_scope.selection_value
    called = False

    def never_during_save(selection):
        nonlocal called
        if not called:
            called = True
            offers.never_offer(first, SITE, person_id=OWNER_USER)
        return original(selection)

    monkeypatch.setattr(credential_scope, 'selection_value', never_during_save)
    login_id = offers.save_offer(second, _shown_id(second), saved_by=OWNER_USER, selection=SELECTION)
    assert saved_logins.get_login(login_id).site == SITE
    assert saved_login_never_sites.contains(db, OWNER_USER, SITE)


def test_save_and_never_cannot_claim_the_same_offer(sessions, monkeypatch):
    from infra import saved_login_never_sites

    key = _key(sessions)
    selection = {'everyone': False, 'projects': [], 'outside': True, 'agents': []}
    _confirmed(key)
    original_put = saved_logins.key_store_values.put

    def never_during_save(*args, **kwargs):
        with pytest.raises(KeyStoreError, match='Saving isn’t available'):
            offers.never_offer(key, SITE, person_id=OWNER_USER)
        return original_put(*args, **kwargs)

    with monkeypatch.context() as changing:
        changing.setattr(saved_logins.key_store_values, 'put', never_during_save)
        offers.save_offer(key, _shown_id(key), saved_by=OWNER_USER, selection=selection)
    assert not saved_login_never_sites.contains(get_db(), OWNER_USER, SITE)

    _confirmed(key, username='another')
    shown_id = _shown_id(key)
    original_add = saved_login_never_sites.add

    def save_during_never(*args, **kwargs):
        with pytest.raises(KeyStoreError, match='Saving isn’t available'):
            offers.save_offer(key, shown_id, saved_by=OWNER_USER, selection=selection)
        return original_add(*args, **kwargs)

    with monkeypatch.context() as changing:
        changing.setattr(saved_login_never_sites, 'add', save_during_never)
        offers.never_offer(key, SITE, person_id=OWNER_USER)
    assert saved_login_never_sites.contains(get_db(), OWNER_USER, SITE)
