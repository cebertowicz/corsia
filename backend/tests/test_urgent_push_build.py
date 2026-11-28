"""Urgent push, round 7: the key store entry (R13) and the send log (R3, R16), built and tested."""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from auth_fixtures import OWNER_SESSION_TOKEN, OWNER_TOKEN
import infra.urgent_push_log as urgent_push_log
from infra import key_store, key_store_values, push_key
from infra.corsia_agent import set_corsia_agent
from infra.database import get_db
from infra.push_crypto import unb64u
from infra.push_guard import outcome_for_status
from tests.registry_helpers import make_session
from tools import push

GOOGLE = "https://fcm.googleapis.com/fcm/send/abc"
ARGS = {"item_id": "item-1", "title": "Something needs you", "line": "A decision can't wait.", "reason": "Deadline today."}
BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(isolated_db, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr("infra.config.STATE_ROOT", state)
    return state


@pytest.fixture
def corsia(store):
    db = get_db()
    thread = make_session(db, prefix="corsia")
    assert set_corsia_agent(thread, db=db)
    return thread


@pytest.fixture(autouse=True)
def restore_hooks():
    yield
    push.HOOKS = push.PushHooks()


def values_file() -> Path:
    return key_store_values.keys_dir() / key_store_values.VALUES_FILE


def rows():
    return [dict(row) for row in get_db().execute("SELECT * FROM urgent_push_log ORDER BY id").fetchall()]


def hooks(devices, off):
    async def deliver(device, title, line, path):
        raise AssertionError("nothing may be sent without the key")

    push.HOOKS = push.PushHooks(
        is_here=lambda: False, item_open=lambda thread, item: True, devices=lambda: devices, deliver=deliver,
        turn_off=lambda device: off.append(device["id"]),
    )


def send(thread, **extra):
    return asyncio.run(push.UrgentPushTool().execute(_thread_id=thread, **{**ARGS, **extra}))


# ---- R13: the key store entry --------------------------------------------------------------------------------------

def test_first_enable_creates_one_key_and_every_later_call_returns_the_same_public_half(store):
    assert push_key.resolve_vapid() is None
    first = push_key.ensure_key()
    assert push_key.ensure_key() == first
    assert len(unb64u(first)) == 65 and unb64u(first)[0] == 4, "an uncompressed P-256 point"
    assert push_key.resolve_vapid() is not None
    stored = key_store.resolve_names([key_store.PUSH_VAPID_KEY])[key_store.PUSH_VAPID_KEY]
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", stored), "the 32 private bytes in base64url, nothing else"
    assert first not in stored


def test_two_browsers_enabling_at_the_same_moment_get_one_key(store):
    barrier = threading.Barrier(2)
    answers: list[str] = []

    def enable():
        barrier.wait()
        answers.append(push_key.ensure_key())

    threads = [threading.Thread(target=enable) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(answers) == 2 and answers[0] == answers[1]
    count = get_db().execute("SELECT COUNT(*) FROM key_store_entries WHERE name = ?", (key_store.PUSH_VAPID_KEY,)).fetchone()[0]
    assert count == 1
    stored = json.loads(values_file().read_text(encoding="utf-8"))
    assert [ref for ref in stored if ref.startswith(key_store.PUSH_VAPID_KEY)] and len(stored) == 1, "one value in the file: the loser wrote none"


def test_the_key_is_never_listed_claimed_set_cleared_or_removed_by_a_route(store):
    push_key.ensure_key()
    assert key_store.PUSH_VAPID_KEY not in [entry["name"] for entry in key_store.list_entries()]
    assert key_store.is_managed_name(key_store.PUSH_VAPID_KEY)
    for name in (key_store.PUSH_VAPID_KEY, "push-anything"):
        with pytest.raises(key_store.KeyStoreError):
            key_store.validate_new_entry(name, "Label", "")
    for action in (
        lambda: key_store.set_value(key_store.PUSH_VAPID_KEY, "x" * 43),
        lambda: key_store.clear_value(key_store.PUSH_VAPID_KEY),
        lambda: key_store.entry_metadata(key_store.PUSH_VAPID_KEY),
    ):
        with pytest.raises(key_store.KeyStoreError):
            action()
    assert push_key.resolve_vapid() is not None, "a refused route left the key alone"


def test_resolve_vapid_is_the_only_reader_of_the_entry():
    users = []
    for path in BACKEND.rglob("*.py"):
        if "tests" in path.parts or ".venv" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "PUSH_VAPID_KEY" in text or "push-vapid-key" in text:
            users.append(path.relative_to(BACKEND).as_posix())
    assert sorted(users) == ["infra/key_store.py", "infra/push_key.py"]


def test_a_stored_value_that_is_not_a_key_counts_as_missing_and_is_replaced(store):
    key_store.set_managed_value(key_store.PUSH_VAPID_KEY, "not-a-key")
    assert push_key.resolve_vapid() is None
    public = push_key.ensure_key()
    assert push_key.resolve_vapid() is not None and len(unb64u(public)) == 65


# ---- a missing key, and a restore without the key file -------------------------------------------------------------

def test_a_missing_key_stops_every_device_and_the_send_logs_failed(corsia):
    off: list[str] = []
    hooks([{"id": "d1", "endpoint": GOOGLE}, {"id": "d2", "endpoint": GOOGLE}], off)
    assert send(corsia) == push.FAILED
    assert off == ["d1", "d2"], "every device stops through the R22 write"
    [row] = rows()
    assert (row["outcome"], row["reason"], row["caller_thread_id"], row["item_id"]) == ("failed", "push key missing", corsia, "item-1")
    assert GOOGLE not in str(row) and ARGS["line"] not in str(row)


def test_a_restore_without_the_key_file_takes_the_missing_key_path(corsia):
    push_key.ensure_key()
    off: list[str] = []
    hooks([{"id": "d1", "endpoint": GOOGLE}], off)
    values_file().unlink()  # the database came back, the values file did not
    assert push_key.resolve_vapid() is None
    assert send(corsia) == push.FAILED
    assert off == ["d1"]
    assert rows()[-1]["reason"] == "push key missing"
    assert push_key.ensure_key() and push_key.resolve_vapid() is not None, "Turn on from that device runs first generation again"


def test_a_key_file_that_cannot_be_read_counts_as_missing(corsia):
    push_key.ensure_key()
    values_file().write_text("not json", encoding="utf-8")
    off: list[str] = []
    hooks([{"id": "d1", "endpoint": GOOGLE}], off)
    assert send(corsia) == push.FAILED and off == ["d1"]


def test_with_no_device_the_result_is_no_device_even_without_a_key(corsia):
    hooks([], [])
    assert send(corsia) == push.NO_DEVICE
    assert [row["outcome"] for row in rows()] == ["no_device"]


def test_an_older_key_answering_403_turns_that_device_off(corsia):
    push_key.ensure_key()
    off: list[str] = []

    async def deliver(device, title, line, path):
        return outcome_for_status(403)

    push.HOOKS = push.PushHooks(
        is_here=lambda: False, item_open=lambda thread, item: True, devices=lambda: [{"id": "d1", "endpoint": GOOGLE}],
        deliver=deliver, turn_off=lambda device: off.append(device["id"]),
    )
    assert send(corsia) == push.FAILED and off == ["d1"]
    assert rows()[-1]["outcome"] == "failed" and rows()[-1]["reason"] == "Deadline today."


# ---- R3, R16: the send log -----------------------------------------------------------------------------------------

def test_each_call_leaves_one_row_with_the_cleaned_reason_and_no_line(corsia):
    push_key.ensure_key()

    async def deliver(device, title, line, path):
        return "sent"

    push.HOOKS = push.PushHooks(
        is_here=lambda: False, item_open=lambda thread, item: True, devices=lambda: [{"id": "d1", "endpoint": GOOGLE}], deliver=deliver,
    )
    assert send(corsia, reason="  Deadline\n is\ttonight.\x07 ").startswith("sent:")
    assert send(corsia, decline=True, reason="It can wait.").startswith("declined:")
    assert send(make_session(get_db(), prefix="other")) == push.REFUSED
    sent, declined, refused = rows()
    assert (sent["outcome"], sent["title"], sent["reason"]) == ("sent", "Something needs you", "Deadline is tonight.")
    assert (declined["outcome"], declined["title"], declined["reason"]) == ("declined", None, "It can wait.")
    assert (refused["outcome"], refused["title"], refused["reason"]) == ("refused", None, None)
    assert list(sent) == ["id", "created_at", "outcome", "caller_thread_id", "item_id", "title", "reason"]
    assert all(ARGS["line"] not in str(row) and GOOGLE not in str(row) for row in (sent, declined, refused))


def test_the_log_stores_only_what_a_row_may_hold(store):
    assert urgent_push_log.append({"caller": "t" * 101, "outcome": "refused", "item_id": "not an id; DROP", "title": "x", "reason": "x"})
    assert urgent_push_log.append({"caller": None, "outcome": "held", "item_id": "ok-1", "title": "T" * 50, "reason": "r" * 401})
    assert not urgent_push_log.append({"caller": "t", "outcome": "unknown", "item_id": "a", "title": None, "reason": None})
    first, second = rows()
    assert (first["caller_thread_id"], first["item_id"], first["title"], first["reason"]) == (None, None, None, None)
    assert (second["item_id"], second["title"], second["reason"]) == ("ok-1", None, None), "over the limits stores nothing, never a cut"
    with pytest.raises(sqlite3.IntegrityError):
        get_db().execute("INSERT INTO urgent_push_log (created_at, outcome) VALUES ('t', 'bogus')")


def test_a_failed_write_never_raises(store, monkeypatch):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(urgent_push_log, "write_transaction", broken)
    assert urgent_push_log.append({"caller": "t", "outcome": "sent", "item_id": "a", "title": "T", "reason": "r"}) is False


def test_the_tables_check_lists_exactly_the_six_results(store):
    db = get_db()
    try:
        ddl = db.execute("SELECT sql FROM sqlite_master WHERE name='urgent_push_log'").fetchone()[0]
    finally:
        db.close()
    assert tuple(re.findall(r"'(\w+)'", ddl)) == urgent_push_log.URGENT_PUSH_OUTCOMES


def test_nothing_updates_deletes_or_prunes_the_log():
    assert (BACKEND / "infra" / "urgent_push_log.py").exists()
    for path in BACKEND.rglob("*.py"):
        if "tests" in path.parts or ".venv" in path.parts or path.name.startswith("migration_"):
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(DELETE\s+FROM|UPDATE|DROP\s+TABLE)\s+urgent_push_log", text, re.I), path


def test_the_read_returns_the_last_days_rows_oldest_first(store):
    from datetime import datetime, timedelta, timezone

    db = get_db()
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    for index, age in enumerate((timedelta(days=3), timedelta(hours=23), timedelta(minutes=5))):
        db.execute(
            "INSERT INTO urgent_push_log (created_at, outcome, item_id, reason) VALUES (?, 'sent', ?, 'r')",
            ((now - age).replace(tzinfo=None).isoformat(), f"item-{index}"),
        )
    db.commit()
    recent = urgent_push_log.recent(now=now)
    assert [row["item_id"] for row in recent] == ["item-1", "item-2"]
    assert recent[0]["created_at"].endswith("Z")


# ---- the routes ----------------------------------------------------------------------------------------------------

@pytest.mark.usefixtures("signed_in_defaults")
def test_the_routes_answer_the_person_only_and_the_log_also_the_corsia_agent(store):
    from api.push import _person_or_corsia_agent, router

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        person = {"Authorization": f"Bearer {OWNER_SESSION_TOKEN}"}
        machine = {"Authorization": f"Bearer {OWNER_TOKEN}"}
        assert client.post("/api/push/key").status_code == 401
        assert client.post("/api/push/key", headers=machine).status_code == 403, "an agent or CLI token never makes the key"
        first = client.post("/api/push/key", headers=person)
        assert first.status_code == 200 and first.json() == {"public_key": push_key.ensure_key()}
        assert client.post("/api/push/key", headers=person).json() == first.json()
        assert "private" not in first.text
        assert client.get("/api/push/log", headers=machine).status_code == 403
        assert client.get("/api/push/log", headers=person).json() == {"rows": []}
    db = get_db()
    thread = make_session(db, prefix="corsia")
    set_corsia_agent(thread, db=db)
    other = make_session(db, prefix="other")
    assert _person_or_corsia_agent({"token_kind": "internal", "thread_id": thread})
    with pytest.raises(HTTPException) as refused:
        _person_or_corsia_agent({"token_kind": "internal", "thread_id": other})
    assert refused.value.status_code == 403
