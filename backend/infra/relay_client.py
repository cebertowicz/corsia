"""The install's one outbound connection to a relay, which streams measurements down to it.

Off unless a connection was configured: without one, startup reads one setting and nothing else runs. The
relay holds each batch until this side acknowledges it, so nothing here may acknowledge a batch
before its records are stored or refused for good. One left unacknowledged comes again on the next
connection, and the relay sends the ones behind it meanwhile.

Protocol (JSON text frames): ``hello {nonce}`` in, ``auth {key, sig}`` out, ``ready {role}`` in, then
``ev {seq, id, body}`` in and ``ack {seq, refused}`` out. Frames and errors are never logged: they
can carry what was sent.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import random
import sqlite3
import time
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

import infra.relay_key as relay_key
from infra import otlp_batch, otlp_decode
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_off_db, run_read
from infra.drain import is_draining
from infra.measure_admission import refuse_line
from infra.measure_registry import REGISTRY
from infra.product_events import emit_product_event
from infra.settings import get_setting, set_setting

SETTING = "relay_connection"
CONTEXT = b"corsia-relay-v1\0"
# The relay's own limit: a 64 KB batch, at worst about doubled by JSON escaping, and the frame around it.
FRAME_LIMIT = 160 * 1024
# The relay leaves at most 20 batches unacknowledged. Room for more than that keeps the socket reading while a
# batch waits its turn, so pings are still answered.
QUEUE_FRAMES = 32
# The relay takes up to 5 seconds to find out whether an older connection with this key is still alive.
REPLY_SECONDS = 15
# The relay pings at the same pace. It is how a socket that died while the computer slept is noticed.
PING_SECONDS = 30
# Waits double up to this, so a relay that is down for days is still tried every few minutes.
LONGEST_WAIT = 300
# The same wait the measure receiver gives its senders while CORSIA is restarting.
RESTART_WAIT = 5.0
# How a database says "not now": busy, locked, out of memory, read-only, interrupted, I/O error, damaged,
# full, can't open, lock protocol. The batch is fine, and those behind it would meet the same, so it is held.
_NOT_NOW = {5, 6, 7, 8, 9, 10, 11, 13, 14, 15}
_CLOSED = {
    4401: "the relay doesn't know this key; enrol the public key there",
    4408: "another connection with this key took over",
    4409: "another connection is already using this key",
}
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Connection:
    """One configured relay: where it is, and the agent and person its measurements belong to."""

    address: str
    agent_thread_id: str
    user_id: str


class Stopped(Exception):
    """The connection can't go on without someone changing something."""


class _BadFrame(Exception):
    """The relay sent something outside the protocol."""


class _connect_here(connect):
    """``connect`` that never follows a redirect: the signature goes to the configured relay only."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def address_problem(address: object) -> str | None:
    """Why ``address`` can't be a relay's, or None. Plain ``ws`` is for this machine only."""
    try:
        # urlsplit quietly drops line breaks and tabs, so what it approves could differ from what is saved.
        parts = urlsplit(address) if (
            isinstance(address, str) and address.isascii() and address.isprintable() and " " not in address
        ) else None
        port_ok = parts is not None and (parts.port is None or parts.port > 0)
    except ValueError:
        port_ok = False
        parts = None
    if (parts is None or not port_ok or not parts.hostname
            or parts.username is not None or parts.query or parts.fragment):
        return "address must look like wss://relay.example.com/v1/connect"
    if parts.scheme == "wss" or (parts.scheme == "ws" and parts.hostname == "127.0.0.1"):
        return None
    return "address must start with wss://"


def saved() -> Connection | None:
    """The configured connection. One this version can't read counts as none, so it can be set up or removed."""
    value = get_setting(SETTING, db=get_db())
    try:
        return Connection(**value) if value else None
    except TypeError:
        log.error("the saved relay connection isn't in a form this version knows")
        return None


def save(connection: Connection) -> None:
    set_setting(SETTING, asdict(connection))


def forget() -> None:
    with write_transaction(None, scope="forget_relay_connection") as db:
        db.execute("DELETE FROM settings WHERE key=?", (SETTING,))


def _owner_present(connection: Connection) -> bool:
    from infra.auth import owns_thread

    return owns_thread(connection.agent_thread_id, connection.user_id, db=get_db())


def _frame(raw: str | bytes, kind: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict) or value.get("t") != kind:
        raise _BadFrame(f"expected {kind}")
    return value


def _not_now(error: Exception) -> bool:
    """Whether trying again later can help, whatever the batch holds."""
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", None)
        return code is not None and code & 0xFF in _NOT_NOW
    return isinstance(error, (OSError, MemoryError))


def _give_up(agent: str, body: str, reason: str) -> int:
    """Count every record of a batch that can never be stored, where its agent sees refusals; returns how many."""
    try:
        count = max(1, otlp_decode.count_records(otlp_decode.parse(body.encode(), otlp_decode.JSON)))
    except otlp_decode.MalformedRequest:
        count = 1
    text = f"a batch from the relay was dropped: {reason}."
    with write_transaction(None, scope="relay_give_up") as db:
        refuse_line(db, agent, text, event_name="", count=count)
    return count


class RelayClient:
    """Own the connection's task and what is known about it."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._reset("off")

    def _reset(self, state: str) -> None:
        self.detail: str | None = None
        self.state, self.since = state, time.time()
        self.batches = self.records = self.refused = self.dropped_batches = self.failed_batches = 0
        self.last_batch_at: float | None = None

    def _now(self, state: str, detail: str | None = None) -> None:
        if (state, detail) != (self.state, self.detail):
            self.state, self.detail, self.since = state, detail, time.time()

    def status(self) -> dict[str, Any]:
        """What the connection is doing and has done since it was started.

        failed_batches is only this sign-in's: how many batches are stuck with the relay now.
        """
        return {name: getattr(self, name) for name in (
            "state", "detail", "since", "batches", "records", "refused", "dropped_batches", "failed_batches",
            "last_batch_at")}

    async def restore(self) -> None:
        """Start the saved connection, if there is one. A failure here never holds up CORSIA's own start."""
        try:
            connection = await run_read(saved)
        except Exception as error:  # noqa: BLE001 - an optional connection must not stop the app starting
            log.error("the saved relay connection could not be read: %s", type(error).__name__)
            self._now("stopped", "the saved connection could not be read")
            return
        if connection is not None:
            await self.start(connection)

    async def start(self, connection: Connection) -> None:
        await self.stop()
        self._reset("connecting")
        self._task = asyncio.create_task(self._run(connection), name="relay-connection")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._reset("off")

    async def _run(self, connection: Connection) -> None:
        wait = 1.0
        while True:
            began = time.monotonic()
            try:
                await self._session(connection)
                detail = "the relay closed the connection"
            except (Stopped, relay_key.KeyUnusable) as error:
                self._now("stopped", str(error))
                log.error("relay connection stopped: %s", error)
                return
            except ConnectionClosed as error:
                detail = _CLOSED.get(error.rcvd.code if error.rcvd else 0, "the connection was lost")
            except InvalidStatus as error:
                detail = f"the address answered {error.response.status_code} instead of connecting"
            except _BadFrame:
                detail = "the relay sent something this version doesn't understand"
            except (OSError, TimeoutError, WebSocketException) as error:
                detail = f"can't reach the relay ({type(error).__name__})"
            except Exception as error:  # noqa: BLE001 - a bug here must not end the connection for good
                detail = f"an unexpected error ({type(error).__name__})"
                log.error("relay connection failed: %s", type(error).__name__)
            if detail != self.detail:
                log.warning("relay connection: %s; trying again", detail)
            self._now("waiting", detail)
            wait = 1.0 if time.monotonic() - began > 60 else wait
            await asyncio.sleep(wait * random.uniform(0.5, 1.0))
            wait = min(wait * 2, LONGEST_WAIT)

    async def _session(self, connection: Connection) -> None:
        key = await run_off_db(relay_key.load)
        quiet = logging.getLogger(f"{__name__}.websockets")
        quiet.setLevel(logging.CRITICAL)  # its own lines can carry frames
        async with _connect_here(
            connection.address, proxy=None, max_size=FRAME_LIMIT, max_queue=QUEUE_FRAMES, compression=None,
            open_timeout=REPLY_SECONDS, close_timeout=2, ping_interval=PING_SECONDS, ping_timeout=PING_SECONDS,
            logger=quiet,
        ) as ws:
            await self._sign_in(ws, key, urlsplit(connection.address).hostname or "")
            self._now("connected")
            self.failed_batches = 0  # the relay sends every one of them again now
            log.info("relay connected")
            async for raw in ws:
                event = _frame(raw, "ev")
                seq, body = event.get("seq"), event.get("body")
                if type(seq) is not int or not isinstance(body, str):
                    raise _BadFrame("incomplete batch")
                if (refused := await self._store(connection, body)) is not None:
                    await ws.send(json.dumps({"t": "ack", "seq": seq, "refused": refused}))

    async def _sign_in(self, ws: ClientConnection, key: Ed25519PrivateKey, host: str) -> None:
        hello = _frame(await asyncio.wait_for(ws.recv(), REPLY_SECONDS), "hello")
        try:
            nonce = base64.b64decode(hello.get("nonce") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            nonce = b""
        if len(nonce) != 32:
            raise _BadFrame("bad nonce")
        signature = key.sign(CONTEXT + host.encode() + b"\0" + nonce)
        await ws.send(json.dumps({
            "t": "auth", "key": relay_key.public_half(key), "sig": base64.b64encode(signature).decode()}))
        ready = _frame(await asyncio.wait_for(ws.recv(), REPLY_SECONDS), "ready")
        if ready.get("role") != "receive":
            raise Stopped("the relay enrolled this key to send, not to receive")

    async def _store(self, connection: Connection, body: str) -> int | None:
        """Store one batch, holding it while nothing can be stored; returns how many records were refused.

        None when it failed for a reason of its own: it stays with the relay, and the next one gets its turn.
        """
        agent, wait = connection.agent_thread_id, 1.0
        while True:
            if not await run_read(_owner_present, connection):
                raise Stopped("the agent these measurements belong to is gone")
            try:
                if await run_read(is_draining):
                    pause = RESTART_WAIT
                else:
                    return await self._take(agent, body)
            except otlp_batch.OverCap as error:
                pause = error.wait
            except Exception as error:  # noqa: BLE001 - sorted here into "not now" and "not this one"
                kind = type(error).__name__
                if not _not_now(error):
                    self.failed_batches += 1
                    log.error("a relay batch failed and stays with the relay: %s", kind)
                    REGISTRY.note(agent, f"a batch from the relay failed ({kind}); it comes again on the next connection.")
                    return None
                log.warning("a relay batch could not be stored yet: %s", kind)
                self._now("connected", f"a batch can't be stored yet ({kind}); trying again")
                pause, wait = wait, min(wait * 2, LONGEST_WAIT)
            await asyncio.sleep(pause)

    async def _take(self, agent: str, body: str) -> int:
        """Store one batch, or refuse all of it when it can never be stored; returns how many records were refused."""
        try:
            taken = await otlp_batch.take(agent, body.encode(), otlp_decode.JSON, measurement_only=True)
            records, refused = taken.records, len(taken.refused)
        except (otlp_decode.MalformedRequest, otlp_batch.TooManyRecords) as error:
            records = refused = await run_in_db(_give_up, agent, body, str(error))
            self.dropped_batches += 1
            log.error("a relay batch was dropped: %s", error)
        self.batches += 1
        self.records += records
        self.refused += refused
        self.last_batch_at = time.time()
        self._now("connected")
        emit_product_event(
            "otlp_intake", "relay_batch_taken", thread_id=agent, properties={"records": records, "rejected": refused},
        )
        return refused


client = RelayClient()
