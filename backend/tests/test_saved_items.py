"""Saved items: which Settings › Credentials entries an agent may ask to have filled, and their approvals.

An item is approved through the saved-login approvals (infra.saved_login_fills): the same store, decisions,
durations and ends. These check what is the item's own: which entries are items, the site its request
carries, that clearing or removing its entry ends its grant, its audit row, and that its value joins the
blanking set and never appears in a view, an event or a log.
"""
from __future__ import annotations

import logging
import uuid

import pytest

import infra.saved_login_fills as fills
import infra.saved_login_scope as fill_scope
from auth_fixtures import OWNER_USER as PERSON
import infra.saved_items as saved_items  # mypy resolves a new submodule only this way
from infra import key_store, key_store_values, saved_item_fills, saved_login_results, saved_logins
from infra.database import get_db
from infra.saved_fill_identity import FillApprovalError, FillDurationError
from infra.settings import set_devices_outside_address

THREAD = "item-thread"
OTHER_THREAD = "other-item-thread"
SITE = "https://portal.example.org"


@pytest.fixture
def world(isolated_db, tmp_path, monkeypatch, caplog):
    """Two agent threads, an added entry with a value, and no approvals in memory."""
    root = tmp_path / "state"
    root.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", root)
    monkeypatch.setattr(fills, "_approvals", {})
    from infra import product_events
    from infra.state import ws

    seen: list[str] = []
    monkeypatch.setattr(ws, "broadcast_to_user", lambda *args, **kwargs: seen.append(repr(args)))
    monkeypatch.setattr(product_events, "emit_product_event", lambda *a, **k: seen.append(repr((a, k))))
    db = get_db()
    db.executemany(
        "INSERT INTO threads (id,user_id,title,spawned_by,created_at,updated_at) VALUES (?,?,?,?,?,?)",
        [(THREAD, PERSON, "Bookkeeper", None, "t", "t"), (OTHER_THREAD, PERSON, "Researcher", None, "t", "t")],
    )
    db.commit()
    db.close()
    caplog.set_level(logging.DEBUG)
    sentinel = f"Item-sentinel-{uuid.uuid4().hex}"
    key_store.add_entry("member-number", "Member number", "", added_by_thread_id=None, added_by_name=None)
    key_store.set_value("member-number", sentinel)
    return {"sentinel": sentinel, "seen": seen}


def _approve(row, seconds=600):
    return fills.approve_fill(row["id"], user_id=PERSON, revision=row["revision"],
                              application_hash=row["application_hash"], duration_seconds=seconds)


def _never_shown(world, caplog, *texts: object) -> None:
    held = [caplog.text, *world["seen"], *(repr(text) for text in texts), repr(fills._approvals)]
    assert not any(world["sentinel"] in text for text in held)


def test_items_are_the_entries_a_person_can_set_and_never_carry_a_value(world, caplog):
    key_store.ensure_managed_entry(f"{key_store.SERVER_PREFIX}box", "A server")
    key_store.set_managed_value(f"{key_store.SERVER_PREFIX}box", "server-value-0001")
    key_store.ensure_managed_entry(key_store.GOOGLE_CLIENT_ID, "Google")
    login = saved_logins.save_login(site="https://example.com", username="me", password="pw-0000001", saved_by=PERSON)
    items = {item.name: item for item in saved_items.list_items()}
    assert {"web-search", "github-webhook", "member-number"} <= set(items)
    assert items["member-number"].label == "Member number" and items["member-number"].is_set
    assert items["github-webhook"].label == "GitHub webhook secret" and not items["github-webhook"].is_set
    assert any(name.startswith(key_store.PROVIDER_PREFIX) for name in items)
    assert f"{key_store.PROVIDER_PREFIX}omlx" not in items
    refused = (f"{key_store.SERVER_PREFIX}box", key_store.GOOGLE_CLIENT_ID, saved_logins.entry_name(login), "nope", 3)
    for name in refused:
        assert name not in items
        with pytest.raises(key_store_values.KeyStoreError):
            saved_items.get_item(name)
        with pytest.raises(FillApprovalError):
            saved_item_fills.request_item_fill(THREAD, name, SITE)
    _never_shown(world, caplog, list(items.values()))


def test_never_set_item_keeps_generic_error(world):
    with pytest.raises(key_store_values.KeyStoreError) as error:
        saved_items.item_value_for_fill('github-webhook')
    assert type(error.value) is key_store_values.KeyStoreError


def test_login_entry_is_not_an_item_value(world):
    login = saved_logins.save_login(site=SITE, username='me', password=uuid.uuid4().hex, saved_by=PERSON)
    with pytest.raises(key_store_values.KeyStoreError) as error:
        saved_items.item_value_for_fill(saved_logins.entry_name(login))
    assert type(error.value) is key_store_values.KeyStoreError


def test_an_item_value_joins_the_blanking_set(world):
    assert world["sentinel"] in saved_logins.blanking_values()
    assert world["sentinel"] in saved_items.item_blanking_values()


def test_a_request_carries_the_field_site_and_the_item_label_never_a_value(world, caplog):
    row = saved_item_fills.request_item_fill(THREAD, "member-number", SITE + "/", requested_seconds=900)
    assert row["kind"] == "fill" and row["state"] == "awaiting_user"
    assert row["site"] == SITE and row["item_label"] == "Member number" and row["username"] == ""
    assert row["kind"] == "fill" and row["fill_kind"] == "item"
    assert row["requested_duration_seconds"] == 900 and row["agent"] == "Bookkeeper"
    again = saved_item_fills.request_item_fill(THREAD, "member-number", SITE + "/")
    elsewhere = saved_item_fills.request_item_fill(THREAD, "member-number", "https://elsewhere.example")
    assert again["id"] == row["id"] and again["site"] == SITE
    assert elsewhere["id"] != row["id"] and elsewhere["site"] == "https://elsewhere.example"
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) is None
    granted = _approve(row)
    assert granted["state"] == "active"
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) == SITE
    assert saved_item_fills.granted_site(THREAD, "member-number", site="https://elsewhere.example") is None
    assert saved_item_fills.granted_site(OTHER_THREAD, "member-number", site=SITE) is None
    assert saved_item_fills.granted_site(THREAD, "web-search", site=SITE) is None
    _never_shown(world, caplog, row, elsewhere, granted, fills.listed(PERSON))


def test_an_item_request_is_refused_off_https_unset_or_for_ever(world):
    with pytest.raises(FillApprovalError):
        saved_item_fills.request_item_fill(THREAD, "member-number", "http://portal.example.org")
    with pytest.raises(FillApprovalError) as unset:
        saved_item_fills.request_item_fill(THREAD, "github-webhook", SITE)
    assert "Settings › Credentials" in str(unset.value)
    for asked in ("until_revoked", 0, "600", 10**9, True):
        with pytest.raises(FillDurationError):
            saved_item_fills.request_item_fill(THREAD, "member-number", SITE, requested_seconds=asked)
    assert fills.listed(PERSON) == []


def test_an_item_for_corsia_itself_is_refused_before_the_person_is_asked(world):
    set_devices_outside_address("portal.example.org")
    with pytest.raises(FillApprovalError) as refused:
        saved_item_fills.request_item_fill(THREAD, "member-number", SITE)
    assert str(refused.value) == ("Member number wasn't filled: this page is CORSIA itself, where only the person enters "
                                  "saved items.")
    # An item with no value yet gets the same answer: setting one wouldn't help here.
    with pytest.raises(FillApprovalError, match="this page is CORSIA itself"):
        saved_item_fills.request_item_fill(THREAD, "github-webhook", SITE)
    assert fills.listed(PERSON) == []
    # Another site is asked for as before.
    elsewhere = saved_item_fills.request_item_fill(THREAD, "member-number", "https://elsewhere.example")
    assert elsewhere["state"] == "awaiting_user"


@pytest.mark.parametrize("standing", [False, True])
def test_an_approval_does_not_fill_an_item_into_corsia_itself(world, standing):
    elsewhere = "https://elsewhere.example"
    for site in (SITE, elsewhere):
        row = saved_item_fills.request_item_fill(THREAD, "member-number", site)
        length = {"until_revoked": True} if standing else {"duration_seconds": 600}
        fills.approve_fill(row["id"], user_id=PERSON, revision=row["revision"], application_hash=row["application_hash"],
                           **length)
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) == SITE
    set_devices_outside_address("portal.example.org")
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) is None
    assert saved_item_fills.granted_site(THREAD, "member-number", site=elsewhere) == elsewhere
    with pytest.raises(FillApprovalError):
        saved_item_fills.request_item_fill(THREAD, "member-number", SITE)
    # The approval stays as the person gave it, and counts again once the address is no longer CORSIA's.
    set_devices_outside_address(None)
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) == SITE


def test_an_outside_address_that_cannot_be_read_refuses_the_item(world):
    _approve(saved_item_fills.request_item_fill(THREAD, "member-number", SITE))
    set_devices_outside_address("not a site")
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) is None
    with pytest.raises(FillApprovalError):
        saved_item_fills.request_item_fill(THREAD, "member-number", SITE)


def test_only_the_person_makes_an_item_grant_standing(world):
    row = saved_item_fills.request_item_fill(THREAD, "member-number", SITE)
    standing = fills.approve_fill(row["id"], user_id=PERSON, revision=row["revision"],
                                  application_hash=row["application_hash"], until_revoked=True)
    assert standing["standing"] is True
    assert saved_item_fills.granted_site(THREAD, "member-number", site=SITE) == SITE
    assert saved_item_fills.granted_site(THREAD, "member-number", site="https://elsewhere.example") is None


def test_an_item_decision_logs_as_an_item(world):
    from loguru import logger

    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="INFO", format="{message}")
    try:
        row = _approve(saved_item_fills.request_item_fill(THREAD, "member-number", SITE))
        fills.revoke_fill(row["id"], user_id=PERSON, revision=row["revision"], application_hash=row["application_hash"])
    finally:
        logger.remove(sink)
    text = "".join(logged)
    assert "saved-item fill approved" in text and "saved-item fill revoked" in text
    assert "saved-login" not in text and world["sentinel"] not in text


@pytest.mark.parametrize("end", ["clear", "remove"])
def test_clearing_or_removing_the_entry_ends_its_grant(world, end):
    _approve(saved_item_fills.request_item_fill(THREAD, "member-number", SITE))
    _approve(saved_item_fills.request_item_fill(OTHER_THREAD, "member-number", SITE))
    if end == "clear":
        key_store.clear_value("member-number")
    else:
        key_store.remove_entry("member-number")
    assert fills._approvals == {}
    if end == "clear":
        key_store.set_value("member-number", world["sentinel"])  # setting it again revives nothing
    assert saved_item_fills.granted_site(THREAD, "member-number") is None


def test_a_grant_never_outlives_its_value_even_unannounced(world, monkeypatch):
    _approve(saved_item_fills.request_item_fill(THREAD, "member-number", SITE))
    monkeypatch.setattr(saved_item_fills, "stage_end_for_item", lambda _conn, _name: None)
    key_store.clear_value("member-number")
    assert saved_item_fills.granted_site(THREAD, "member-number") is None
    assert fills._approvals == {}


def test_ending_an_item_leaves_a_login_grant_alone(world):
    login = saved_logins.save_login(site="https://example.com", username="me", password="pw-0000001", saved_by=PERSON)
    _approve(fills.request_fill(THREAD, login))
    _approve(saved_item_fills.request_item_fill(THREAD, "member-number", SITE))
    key_store.clear_value("member-number")
    assert fill_scope.may_fill(THREAD, login) is True
    fills.end_for_login(login, deleted=True)
    assert fill_scope.may_fill(THREAD, login) is False


def test_an_item_fill_writes_one_audit_row_with_its_name_and_never_its_value(world):
    saved_login_results.item_fill_recorded(THREAD, "member-number", SITE, "filled")
    db = get_db()
    try:
        rows = [dict(row) for row in db.execute("SELECT * FROM saved_login_fill_audit").fetchall()]
    finally:
        db.close()
    assert len(rows) == 1
    assert rows[0]["item"] == "member-number" and rows[0]["login_id"] == "" and rows[0]["site"] == SITE
    assert rows[0]["thread_id"] == THREAD and rows[0]["result"] == "filled" and rows[0]["created_at"]
    assert world["sentinel"] not in repr(rows)


def test_a_value_in_an_error_never_reaches_the_log(world, caplog, monkeypatch):
    """A failure while reading for a fill carries a secret in its message; only its type is logged."""
    from host_access import browser_item_fill

    def boom(*_a, **_k):
        raise RuntimeError(world["sentinel"])

    monkeypatch.setattr(browser_item_fill.saved_login_results, "item_fill_recorded", boom)
    import asyncio

    asyncio.run(browser_item_fill._record(THREAD, "member-number", SITE, "filled"))
    assert "RuntimeError" in caplog.text
    _never_shown(world, caplog)


def test_a_legacy_provider_is_an_item_only_while_it_holds_a_key_as_settings_shows_it(world):
    from infra import key_store_providers

    names = {item.name for item in saved_items.list_items()}
    assert "provider-openai" in names and "provider-groq" not in names
    key_store_providers.set_provider_key("groq", "groq-key-000001")
    assert "provider-groq" in {item.name for item in saved_items.list_items() if item.is_set}


def test_blanking_reads_the_values_file_once_and_keeps_every_set_item(world, monkeypatch):
    """It runs on every agent browser command, so provider keys are read once, with the set entries' values."""
    from infra import key_store_providers

    key_store_providers.set_provider_key("openai", "openai-key-000001")
    expected = {world["sentinel"], "openai-key-000001"}
    assert expected <= saved_items.item_blanking_values()
    reads: list[list[str]] = []
    real = key_store_values.resolve
    monkeypatch.setattr(key_store_values, "resolve", lambda conn, names: reads.append(list(names)) or real(conn, names))
    values = saved_items.item_blanking_values()
    # Listing the entries reads which are set; the values, provider keys included, are then read once.
    assert len(reads) == 2 and sum("provider-anthropic" in names for names in reads) == 1
    monkeypatch.setattr(key_store_values, "resolve", real)
    db = get_db()
    try:
        shown = [item.name for item in saved_items.list_items(db=db) if item.is_set]
        assert values == set(key_store_values.resolve(db, shown).values())
    finally:
        db.close()


def _history() -> list[tuple]:
    db = get_db()
    try:
        return [tuple(row) for row in db.execute("SELECT login_id, item, result FROM saved_login_fill_audit ORDER BY id")]
    finally:
        db.close()


def test_a_fill_history_row_names_exactly_one_login_or_one_item(world):
    from infra.database import write_transaction

    with write_transaction(None, scope="test") as conn:
        saved_login_results.audit(conn, login_id="login-1", site=SITE, thread_id=THREAD, result="filled")
    saved_login_results.item_fill_recorded(THREAD, "member-number", SITE, "filled")
    assert _history() == [("login-1", None, "filled"), ("", "member-number", "filled")]
    for both_or_neither in ({"login_id": "login-1", "item": "member-number"}, {}):
        with pytest.raises(key_store_values.KeyStoreError):
            with write_transaction(None, scope="test") as conn:
                saved_login_results.audit(conn, site=SITE, thread_id=THREAD, result="filled", **both_or_neither)
    assert len(_history()) == 2


def test_a_read_by_a_login_id_never_meets_an_item_row(world):
    """A login's history is read by its id, which is never empty; an item row's is, so no login's read matches one."""
    saved_login_results.item_fill_recorded(THREAD, "member-number", SITE, "unknown")
    login_id = saved_logins.save_login(site=SITE, username="me", password=uuid.uuid4().hex, saved_by=PERSON)
    assert login_id
    db = get_db()
    try:
        assert db.execute("SELECT COUNT(*) FROM saved_login_fill_audit WHERE login_id = ?", (login_id,)).fetchone()[0] == 0
    finally:
        db.close()
