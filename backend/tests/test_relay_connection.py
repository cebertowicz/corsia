"""The install's relay connection against a small relay that speaks the real protocol and checks signatures."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import socket
import sqlite3
import ssl
import time
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from loguru import logger
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import serve

import infra.relay_key as relay_key
from automation import update_failure_notice
from infra import config, otlp_batch, otlp_state, relay_client, relay_settings, write_admission
from infra.corsia_agent import set_corsia_agent
from infra.database import get_db
from infra.devices_identity import ensure_host_key
from infra.measure_registry import REGISTRY, sync
from infra.measure_status import status
from tests.event_routing_helpers import mk_thread

OWNER, PERSON = "relay-owner", "user-1"
DECLARATION = """schema: corsia.measures/1
namespace: qa
events:
  qa.rec:
    attributes: {code: id, n: count}
    dedupe: [code]
  qa.route:
    attributes: {code: id}
    dedupe: [code]
    use: route
  qa.both:
    attributes: {code: id}
    dedupe: [code]
    use: both
"""


def declare(text: str) -> None:
    path = Path(config.DB_PATH).parent / ".threads" / OWNER / "measures.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    db = get_db()
    sync(db, owner_thread_id=OWNER, path=str(path), text=text)
    db.commit()
    db.close()


def batch(*records: dict) -> str:
    def value(v):
        return {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}
    wire = [{"attributes": [{"key": k, "value": value(v)} for k, v in r.items()]} for r in records]
    return json.dumps({"resourceLogs": [{"scopeLogs": [{"logRecords": wire}]}]})


def rec(code: str, name: str = "qa.rec", **extra) -> dict:
    return {"event.name": name, "code": code, **({"n": 1} if name == "qa.rec" else {}), **extra}


def rows(name: str = "qa.rec") -> int:
    db = get_db()
    try:
        return db.execute("SELECT COUNT(*) FROM outcome_events WHERE event_name=?", (name,)).fetchone()[0]
    finally:
        db.close()


def notes() -> str:
    db = get_db()
    try:
        return json.dumps(status(db, OWNER))
    finally:
        db.close()


async def until(check, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "it never happened"
        await asyncio.sleep(0.01)


class StandInRelay:
    """Holds batches until they are acknowledged, as the real relay does."""

    def __init__(self) -> None:
        self.waiting: dict[int, tuple[str, str]] = {}
        self.acks: list[tuple[int, int]] = []
        self.signed_in = self.reached = 0
        self.lose_acks = 0  # drop the socket instead of taking this many acknowledgements
        self.first_frame: str | None = None
        self.sockets: list = []
        self.role = "receive"
        self.refuse = False  # answer every key as unknown
        self.host, self.port = "127.0.0.1", 0

    def put(self, body: str) -> int:
        seq = len(self.waiting) + len(self.acks) + 1
        self.waiting[seq] = (secrets.token_hex(8), body)
        return seq

    @property
    def address(self) -> str:
        return f"ws://{self.host}:{self.port}/v1/connect"

    async def handle(self, ws) -> None:
        self.reached += 1
        nonce = secrets.token_bytes(32)
        await ws.send(self.first_frame or json.dumps({"t": "hello", "v": 1, "nonce": base64.b64encode(nonce).decode()}))
        auth = json.loads(await ws.recv())
        signed = b"corsia-relay-v1\0" + self.host.encode() + b"\0" + nonce
        known = not self.refuse
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(auth["key"])).verify(base64.b64decode(auth["sig"]), signed)
        except InvalidSignature:
            known = False
        if not known:
            await ws.close(4401, "refused")
            return
        self.signed_in += 1
        self.sockets.append(ws)
        await ws.send(json.dumps({"t": "ready", "role": self.role}))
        for seq, (ident, body) in sorted(self.waiting.items()):
            await ws.send(json.dumps({"t": "ev", "seq": seq, "id": ident, "body": body}))
        async for raw in ws:
            ack = json.loads(raw)
            if self.lose_acks:
                self.lose_acks -= 1
                await ws.close(1011, "lost")
                return
            del self.waiting[ack["seq"]]
            self.acks.append((ack["seq"], ack["refused"]))


@pytest.fixture
def install(isolated_db, tmp_path, monkeypatch):
    REGISTRY.reset()
    otlp_state.CAPS.__init__()
    monkeypatch.setattr(config, "STATE_ROOT", tmp_path / "state")
    monkeypatch.setattr(relay_client, "random", SimpleNamespace(uniform=lambda *_: 0.02))
    mk_thread(OWNER)
    declare(DECLARATION)


@pytest.fixture
def told(monkeypatch) -> list[tuple[str, str]]:
    """What the CORSIA agent is told: whose connection, and the text."""
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(update_failure_notice, "tell_relay_stuck_detached",
                        lambda user, text, *, delivery_id: seen.append((user, text)))
    return seen


@pytest.fixture
def logged():
    """Every line the server would print: its own logger, at the level it prints from."""
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{level} {message}")
    yield lines
    logger.remove(sink)


@pytest_asyncio.fixture
async def world(install):
    """A relay, and an install set up to use it but not yet connected."""
    relay_key.create()
    relay, client = StandInRelay(), relay_client.RelayClient()
    async with serve(relay.handle, "127.0.0.1", 0) as server:
        relay.port = server.sockets[0].getsockname()[1]
        yield relay, client, relay_settings.Connection(relay.address, OWNER, PERSON)
        await client.stop()


async def test_a_default_install_opens_nothing_and_makes_no_key(install, monkeypatch) -> None:
    monkeypatch.setattr(relay_client, "_connect_here", lambda *_a, **_k: pytest.fail("it dialled out"))
    client = relay_client.RelayClient()
    await client.restore()
    assert client.state == "off" and client._task is None
    assert not relay_key._path().exists()


async def test_what_waited_while_the_install_was_off_arrives_once_each(world) -> None:
    relay, client, connection = world
    for n in range(3):
        relay.put(batch(rec(f"a{n}"), rec(f"b{n}")))
    await client.start(connection)
    await until(lambda: len(relay.acks) == 3)
    assert relay.acks == [(1, 0), (2, 0), (3, 0)] and rows() == 6
    assert client.status()["records"] == 6 and client.state == "connected"


async def test_a_batch_sent_again_after_a_lost_ack_is_stored_once(world) -> None:
    relay, client, connection = world
    relay.put(batch(rec("a")))
    relay.lose_acks = 1
    await client.start(connection)
    await until(lambda: relay.acks)
    assert relay.signed_in == 2 and rows() == 1


async def test_a_refused_batch_does_not_block_the_next(world) -> None:
    relay, client, connection = world
    relay.put("not telemetry")
    relay.put(batch(*[rec(str(n)) for n in range(501)]))
    relay.put(batch(rec("x", "qa.nope"), rec("good")))
    await client.start(connection)
    await until(lambda: len(relay.acks) == 3)
    assert relay.acks == [(1, 1), (2, 501), (3, 1)] and rows() == 1
    assert client.status()["dropped_batches"] == 2 and "a batch from the relay was dropped" in notes()


@pytest.mark.parametrize("name", ["qa.route", "qa.both"])
async def test_an_event_that_could_start_work_is_refused(world, monkeypatch, name) -> None:
    relay, client, connection = world
    monkeypatch.setattr(otlp_batch, "admit_event", lambda **_: pytest.fail("it reached event intake"))
    relay.put(batch(rec("a", name), rec("b")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert relay.acks == [(1, 1)] and rows(name) == 0 and rows() == 1 and "only takes measurements" in notes()


async def test_the_declaration_at_the_moment_of_writing_decides(world, monkeypatch) -> None:
    relay, client, connection = world
    real = otlp_batch.run_in_db
    routed = DECLARATION.replace("n: count}\n    dedupe: [code]", "n: count}\n    dedupe: [code]\n    use: route")

    async def changed_just_before_the_write(fn, *args, **kwargs):
        await real(declare, routed)
        return await real(fn, *args, **kwargs)

    monkeypatch.setattr(otlp_batch, "run_in_db", changed_just_before_the_write)
    relay.put(batch(rec("a")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert relay.acks == [(1, 1)] and rows() == 0


def _failing(monkeypatch, *errors) -> list:
    real, left = otlp_batch.take, list(errors)

    async def take(*args, **kwargs):
        if left:
            raise left.pop(0)
        return await real(*args, **kwargs)

    monkeypatch.setattr(otlp_batch, "take", take)
    return left


def _busy() -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = 5
    return error


async def test_a_batch_is_held_while_it_cannot_be_stored_yet(world, monkeypatch) -> None:
    relay, client, connection = world
    monkeypatch.setattr(relay_client, "LONGEST_WAIT", 0.02)
    monkeypatch.setattr(relay_client, "RESTART_WAIT", 0.02)
    restarting = [True, True]
    monkeypatch.setattr(relay_client, "is_draining", lambda: bool(restarting and restarting.pop()))
    left = _failing(monkeypatch, otlp_batch.OverCap(0), *[_busy() for _ in range(8)])
    relay.put(batch(rec("a")))
    await client.start(connection)
    await until(lambda: "can't be stored yet (OperationalError)" in (client.detail or ""))
    await until(lambda: relay.acks)
    assert not restarting and not left and relay.acks == [(1, 0)] and rows() == 1 and relay.signed_in == 1
    assert client.state == "connected" and client.detail is None


async def test_a_batch_waits_out_another_writer_on_the_same_connection(world, monkeypatch) -> None:
    """The write queue's own refusal, not a copy of it: it carries no SQLite code."""
    relay, client, connection = world
    monkeypatch.setattr(relay_client, "LONGEST_WAIT", 0.02)
    monkeypatch.setattr(write_admission, "_wait_bound", lambda: 0.05)
    ticket = write_admission.ticket_for(str(config.DB_PATH))
    other_writer = ticket.acquire("another writer")
    try:
        relay.put(batch(rec("a")))
        await client.start(connection)
        await until(lambda: "can't be stored yet (OperationalError)" in (client.detail or "") or client.failed_batches)
    finally:
        ticket.release(other_writer)
    assert client.failed_batches == 0
    await until(lambda: relay.acks)
    assert relay.acks == [(1, 0)] and rows() == 1 and relay.signed_in == 1


async def test_a_batch_tried_many_times_counts_once_against_the_minute(world, monkeypatch) -> None:
    relay, client, connection = world
    monkeypatch.setattr(relay_client, "LONGEST_WAIT", 0.02)
    monkeypatch.setattr(otlp_state, "RECORDS_PER_MINUTE", 3)
    real, busy = otlp_batch.run_in_db, [_busy() for _ in range(5)]

    async def write(fn, *args, **kwargs):
        if busy:
            raise busy.pop()
        return await real(fn, *args, **kwargs)

    monkeypatch.setattr(otlp_batch, "run_in_db", write)
    relay.put(batch(rec("a"), rec("b")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert not busy and relay.acks == [(1, 0)] and rows() == 2
    assert otlp_state.CAPS.charge_records(OWNER, 1) is None  # 2 of the 3 were used, not 12


async def test_a_connection_lost_while_a_batch_is_held_is_seen_at_once(world, monkeypatch) -> None:
    relay, client, connection = world
    left = _failing(monkeypatch, _busy())
    monkeypatch.setattr(relay_client, "random", SimpleNamespace(uniform=lambda *_: 30))
    real = relay_client._hold
    monkeypatch.setattr(relay_client, "_hold", lambda ws, _seconds: real(ws, 60))
    relay.put(batch(rec("a")))
    await client.start(connection)
    await until(lambda: "can't be stored yet" in (client.detail or ""))
    await relay.sockets[0].close(1011, "gone")
    await until(lambda: client.state == "waiting")
    assert client.detail == "the connection was lost" and not left and list(relay.waiting) == [1]


@pytest.mark.parametrize(("wait", "nth"), [("recv", 1), ("recv", 2), ("wait_closed", 1)], ids=["hello", "ready", "held"])
async def test_a_stop_that_lands_with_the_awaited_answer_still_stops(world, monkeypatch, wait, nth) -> None:
    relay, client, connection = world
    real, answers, stops = getattr(ClientConnection, wait), [], []

    async def answer(ws, *args, **kwargs):
        value = await real(ws, *args, **kwargs)
        answers.append(wait)
        if len(answers) == nth:
            stops.append(asyncio.create_task(client.stop()))
        return value

    monkeypatch.setattr(ClientConnection, wait, answer)
    if wait == "wait_closed":
        _failing(monkeypatch, _busy())
        hold = relay_client._hold
        monkeypatch.setattr(relay_client, "_hold", lambda ws, _seconds: hold(ws, 60))
        relay.put(batch(rec("a")))
    await client.start(connection)
    if wait == "wait_closed":
        await until(lambda: "can't be stored yet" in (client.detail or ""))
        await relay.sockets[0].close(1011, "gone")
    await until(lambda: stops)
    await until(stops[0].done)
    assert client.state == "off"


async def test_the_largest_batch_the_protocol_allows_is_taken(world) -> None:
    relay, client, connection = world
    relay.put("\x00" * 64 * 1024)  # JSON's worst case: every byte is written as six
    relay.put(batch(rec("good")))
    await client.start(connection)
    await until(lambda: len(relay.acks) == 2)
    assert relay.acks == [(1, 1), (2, 0)] and relay.signed_in == 1


async def test_a_batch_that_fails_stays_with_the_relay_and_the_next_arrives(world, monkeypatch, logged) -> None:
    relay, client, connection = world
    _failing(monkeypatch, KeyError("secret-value"))
    relay.put(batch(rec("a"), rec("b")))
    relay.put(batch(rec("good")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert relay.acks == [(2, 0)] and list(relay.waiting) == [1] and rows() == 1
    assert client.status()["failed_batches"] == 1 and client.state == "connected"
    assert "batch 1 from the relay failed (KeyError)" in notes() and "secret-value" not in notes()
    line = next(line for line in logged if "relay batch 1 failed" in line)
    assert "KeyError at relay_client.py:" in line and "test_relay_connection.py:" in line and "secret-value" not in line
    await client.start(connection)
    await until(lambda: not relay.waiting)
    assert relay.acks == [(2, 0), (1, 0)] and rows() == 3


async def test_failed_batches_counts_the_ones_stuck_on_this_connection(world, monkeypatch) -> None:
    relay, client, connection = world
    real = otlp_batch.take

    async def take(agent, admitted, **kwargs):
        if "stuck" in str(admitted.request):
            raise KeyError("a bug")
        return await real(agent, admitted, **kwargs)

    monkeypatch.setattr(otlp_batch, "take", take)
    relay.lose_acks = 1
    relay.put(batch(rec("stuck")))
    relay.put(batch(rec("good")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert relay.signed_in == 2 and list(relay.waiting) == [1]
    assert client.status()["failed_batches"] == 1


async def test_each_batch_taken_is_one_product_event(world, monkeypatch) -> None:
    relay, client, connection = world
    seen: list[tuple] = []
    monkeypatch.setattr(relay_client, "emit_product_event", lambda *what, **how: seen.append((*what, how["properties"])))
    relay.put(batch(rec("a"), rec("x", "qa.nope")))
    await client.start(connection)
    await until(lambda: relay.acks)
    assert seen == [("otlp_intake", "relay_batch_taken", {"records": 2, "rejected": 1})]


async def test_one_dead_address_does_not_keep_the_install_from_the_relay(world, monkeypatch) -> None:
    """The first address never answers, as when only the IPv6 way to the relay is down."""
    relay, client, _ = world
    relay.host = "relay.example.com"
    loop, dead, tried = asyncio.get_running_loop(), "192.0.2.1", []
    real_connect, real_lookup = loop.sock_connect, loop.getaddrinfo

    async def connect_or_silence(sock, address):
        tried.append(address[0])
        await (asyncio.Event().wait() if address[0] == dead else real_connect(sock, address))

    async def both(host, *args, **kwargs):
        if host != relay.host:  # uvloop looks a plain address up again
            return await real_lookup(host, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (one, relay.port))
                for one in (dead, "127.0.0.1")]

    monkeypatch.setattr(loop, "getaddrinfo", both)
    monkeypatch.setattr(loop, "sock_connect", connect_or_silence)
    monkeypatch.setattr(relay_client, "REPLY_SECONDS", 1)
    relay.put(batch(rec("a")))
    await client.start(relay_settings.Connection(relay.address, OWNER, PERSON))
    await until(lambda: relay.acks, seconds=5)
    assert tried == [dead, "127.0.0.1"] and client.state == "connected" and relay.reached == 1


async def test_finding_an_address_and_opening_the_connection_share_one_limit(world, monkeypatch) -> None:
    """A limit each would let a try that never signed in last long enough to pass for a connection that worked."""
    _, client, _ = world
    loop, looked = asyncio.get_running_loop(), []
    real_lookup = loop.getaddrinfo

    async def slow_lookup(*args, **kwargs):
        looked.append(time.time())
        await asyncio.sleep(1.8)
        return await real_lookup(*args, **kwargs)

    monkeypatch.setattr(loop, "getaddrinfo", slow_lookup)
    monkeypatch.setattr(relay_client, "REPLY_SECONDS", 2)
    with socket.create_server(("127.0.0.1", 0)) as silent:  # takes the connection and never says a word
        port = silent.getsockname()[1]
        await client.start(relay_settings.Connection(f"ws://127.0.0.1:{port}/v1/connect", OWNER, PERSON))
        await until(lambda: client.state == "waiting")
        assert client.detail == "can't reach the relay (TimeoutError)"
        assert client.since - looked[0] < 3.5  # 2 when shared, 3.8 with a limit each
        await client.stop()


async def test_a_redirect_is_refused_with_nothing_signed(world, monkeypatch) -> None:
    relay, client, _ = world

    def redirect(ws, _request):
        answer = ws.respond(HTTPStatus.FOUND, "")
        answer.headers["Location"] = relay.address
        return answer

    async with serve(relay.handle, "127.0.0.1", 0, process_request=redirect) as other:
        port = other.sockets[0].getsockname()[1]
        await client.start(relay_settings.Connection(f"ws://127.0.0.1:{port}/v1/connect", OWNER, PERSON))
        await until(lambda: client.state == "waiting")
        await client.stop()
    assert relay.reached == 0


async def test_proxy_settings_on_the_machine_are_not_used(world, monkeypatch) -> None:
    relay, client, connection = world
    seen: list[bytes] = []

    async def proxy(reader, writer):
        seen.append(await reader.read(64))
        writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(name, raising=False)
        for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
        await client.start(connection)
        await until(lambda: client.state in ("connected", "waiting"))
        await client.stop()
    assert seen == [] and relay.signed_in == 1


async def test_a_signature_names_the_configured_host(world) -> None:
    relay, client, _ = world
    await client.start(relay_settings.Connection(relay.address.replace("127.0.0.1", "localhost"), OWNER, PERSON))
    await until(lambda: client.state == "waiting")
    assert relay.signed_in == 0 and "doesn't know this key" in client.detail


async def test_a_missing_key_stops_the_connection_and_makes_no_new_one(world, told) -> None:
    relay, client, connection = world
    relay_key.remove()
    await client.start(connection)
    await until(lambda: client.state == "stopped")
    assert "missing" in client.detail and not relay_key._path().exists() and relay.reached == 0
    [(user, text)] = told
    assert user == PERSON and OWNER in text and client.detail in text and str(relay_key._path()) not in text
    assert "measurements over the relay are missing or late" in notes()


@pytest.mark.parametrize("cause, said", [
    ("unknown key", "doesn't know this key"),
    ("certificate", "SSLCertVerificationError"),
    ("host name", "gaierror"),
    ("relay is down", "can't reach the relay"),
    ("answers 403", "answered 403"),
    ("answers 503", "answered 503"),
    ("unreadable frame", "doesn't understand"),
    ("closes cleanly", "the relay closed the connection"),
    ("held batch", "can't be stored yet"),
    ("failing batch", "wait at the relay: 1"),
])
async def test_whatever_the_cause_trouble_that_lasts_is_reported_once(world, told, monkeypatch, tmp_path, cause, said) -> None:
    relay, client, connection = world
    monkeypatch.setattr(relay_client, "LOOK_SECONDS", 0.05)
    monkeypatch.setattr(relay_client, "TELL_AFTER", 0.3)
    where = relay.address
    options: dict[str, Any] = {}
    if cause == "unknown key":
        relay.refuse = True
    elif cause == "certificate":  # the same relay, behind a certificate nobody vouches for
        key, cert = ensure_host_key(tmp_path)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        options = {"ssl": tls}
    elif cause == "host name":
        def unknown_name(*_args, **_kwargs):
            raise socket.gaierror(socket.EAI_NONAME, "no such host")
        monkeypatch.setattr(socket, "getaddrinfo", unknown_name)  # no real lookup, whatever network this runs on
        where = "wss://relay.invalid/v1/connect"
    elif cause == "relay is down":
        where = "ws://127.0.0.1:9/v1/connect"
    elif cause.startswith("answers"):
        code = HTTPStatus(int(cause.split()[1]))
        options = {"process_request": lambda ws, _request: ws.respond(code, "")}
    elif cause == "unreadable frame":
        relay.first_frame = "not a frame"
    elif cause == "closes cleanly":
        monkeypatch.setattr(client, "_session", lambda _connection: asyncio.sleep(0))
    else:
        _failing(monkeypatch, *[_busy() if cause == "held batch" else KeyError("a bug") for _ in range(50)])
        relay.put(batch(rec("a")))
    async with serve(relay.handle, "127.0.0.1", 0, **options) as other:
        if options:
            where = where.replace(str(relay.port), str(other.sockets[0].getsockname()[1]))
            where = where.replace("ws:", "wss:") if "ssl" in options else where
        await client.start(relay_settings.Connection(where, OWNER, PERSON))
        await until(lambda: told)
        await asyncio.sleep(0.5)  # longer than the first report took: a second one would be here by now
        await client.stop()
    [(user, text)] = told
    assert user == PERSON and OWNER in text and said in text and "missing or late" in notes()


async def test_a_working_connection_is_never_reported(world, told, monkeypatch) -> None:
    relay, client, connection = world
    monkeypatch.setattr(relay_client, "LOOK_SECONDS", 0.02)
    relay.put(batch(rec("a")))
    await client.start(connection)
    await until(lambda: relay.acks)
    monkeypatch.setattr(relay_client, "TELL_AFTER", 0)  # from here, any look that finds trouble would tell
    await asyncio.sleep(0.5)
    assert client.state == "connected" and not told


async def test_trouble_is_told_after_four_hours_and_again_only_after_it_was_well(told, monkeypatch) -> None:
    client, clock = relay_client.RelayClient(), [0.0]
    told_at: list[float] = []
    down, well = ("waiting", "can't reach the relay"), ("connected", None)
    spells = [(3.5, down), (0.5, well), (3.5, down), (0.5, well), (30, down), (1, well), (5, down)]  # hours of each
    looks = [now for hours, now in spells for _ in range(int(hours * 3600 / relay_client.LOOK_SECONDS))]

    async def sleep(seconds: float) -> None:
        told_at.extend(clock[0] / 3600 for _ in told[len(told_at):])
        if not looks:
            raise asyncio.CancelledError
        clock[0] += seconds
        client.state, client.detail = looks.pop(0)

    monkeypatch.setattr(relay_client, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(relay_client, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    with pytest.raises(asyncio.CancelledError):
        await client._watch(relay_settings.Connection("wss://relay.example.com/", OWNER, PERSON))
    assert told_at == [8 + 4, 39 + 4]
    assert "hasn't worked properly for 4 hours: can't reach the relay" in told[0][1]


async def test_the_report_reaches_the_corsia_agent(world, monkeypatch) -> None:
    _, client, connection = world
    mk_thread("corsia-1")
    set_corsia_agent("corsia-1")
    sent: list[tuple[str, str]] = []

    async def send(thread_id, _row, content, **_kwargs):
        sent.append((thread_id, content))

    monkeypatch.setattr("events.delivery.send_thread_input", send)
    relay_key.remove()
    for _ in range(2):  # each start that finds it broken says so: no later one is taken for a repeat
        await client.start(connection)
        await until(lambda: client.state == "stopped")
    await until(lambda: len(sent) == 2)
    assert {thread for thread, _ in sent} == {"corsia-1"}
    assert "[EVENT: system.relay_connection_stuck]" in sent[0][1] and "key file is missing" in sent[0][1]


def test_the_key_sits_where_every_sandbox_profile_is_closed(install) -> None:
    from tools.host_sandbox_floor import stored_credential_roots

    relay_key.create()
    path = relay_key._path()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert path.parent in stored_credential_roots(Path(config.STATE_ROOT), Path.home())


async def test_a_key_others_can_read_is_not_used(world) -> None:
    relay, client, connection = world
    os.chmod(relay_key._path(), 0o644)
    await client.start(connection)
    await until(lambda: client.state == "stopped")
    assert relay.reached == 0


async def test_the_connection_stops_when_its_agent_is_gone(world) -> None:
    relay, client, connection = world
    await client.start(connection)
    await until(lambda: client.state == "connected")
    db = get_db()
    db.execute("DELETE FROM threads WHERE id=?", (OWNER,))
    db.commit()
    db.close()
    await client.stop()
    relay.put(batch(rec("a")))
    await client.start(connection)
    await until(lambda: client.state == "stopped")
    assert relay.waiting and not relay.acks and rows() == 0


async def test_a_key_enrolled_to_send_stops_and_a_strange_frame_is_never_logged(world, logged) -> None:
    relay, client, connection = world
    relay.role = "send"
    await client.start(connection)
    await until(lambda: client.state == "stopped")
    relay.first_frame = json.dumps({"t": "hello", "nonce": "leak-me"})
    await client.start(connection)
    await until(lambda: client.state == "waiting")
    assert logged and "leak-me" not in "".join(logged) and "leak-me" not in client.detail


@pytest.mark.parametrize("address", [
    None, 5, "", "https://relay.example.com", "ws://relay.example.com/v1/connect", "ws://127.0.0.1.example.com/",
    "wss://", "wss://user:pw@relay.example.com/", "wss://relay.example.com/?token=x", "wss://relay.example.com/#x",
    "wss://relay.example.com:99999/", "wss://relay.exa\nmple.com/", "wss://relay.example.com/ x", "wss://rel\u0430y.example.com/",
])
def test_addresses_that_are_refused(address) -> None:
    assert relay_settings.address_problem(address)


def test_addresses_that_are_taken() -> None:
    assert relay_settings.address_problem("wss://relay.example.com/v1/connect") is None
    assert relay_settings.address_problem("ws://127.0.0.1:8080/v1/connect") is None
