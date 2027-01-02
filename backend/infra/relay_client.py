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
import socket
import sqlite3
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohappyeyeballs import start_connection
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from loguru import logger
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

import infra.relay_key as relay_key
from infra import otlp_batch, otlp_decode
from infra.database import get_db, is_lock_refusal, write_transaction
from infra.db_async import run_in_db, run_off_db, run_read
from infra.drain import is_draining
from infra.https_context import client_context
from infra.measure_admission import refuse_line
from infra.measure_registry import REGISTRY
from infra.product_events import emit_product_event
from infra.relay_settings import Connection, saved

CONTEXT = b"corsia-relay-v1\0"
# The protocol's largest batch frame: a 64 KB body, of which JSON writes any one byte as at most six (a control
# character as \u0000), and under 1 KB of frame around it.
FRAME_LIMIT = 6 * 64 * 1024 + 1024
# The relay leaves at most 20 batches unacknowledged. Room for more than that keeps the socket reading while a
# batch waits its turn, so pings are still answered.
QUEUE_FRAMES = 32
# The relay takes up to 5 seconds to find out whether an older connection with this key is still alive. Opening the
# connection, from finding an address to the relay's first answer, gets the same.
REPLY_SECONDS = 15
# How long one of the relay's addresses has to answer before the next is tried beside it: the delay RFC 8305
# (Happy Eyeballs, section 8) recommends. It gives up on no address; the first goes on being tried.
NEXT_ADDRESS_SECONDS = 0.25
# The relay pings at the same pace. It is how a socket that died while the computer slept is noticed.
PING_SECONDS = 30
# A connection this old has answered a ping, so it was a working one: the next wait starts short again. A try that
# never signed in ends sooner: it waits REPLY_SECONDS three times at most (to open, for hello, for ready), then closes.
WORKED_SECONDS = 2 * PING_SECONDS
# Nothing depends on the relay answering a goodbye, since what wasn't acknowledged comes again. CORSIA's shutdown
# waits for this, so it is what the measure receiver, the next to close, gets there.
CLOSE_SECONDS = 2
# Waits double up to this, so a relay that is down for days is still tried every few minutes.
LONGEST_WAIT = 300
# How long the connection may go without being healthy before someone is told, whatever the cause. An ordinary outage
# ends by itself sooner, and the relay keeps a batch for days longer. A restart starts the count again, so it is hours.
TELL_AFTER = 4 * 3600
# How far apart the looks are. One healthy look starts that count again, so a recovery as long as the longest wait
# between tries is always seen and a shorter one may not be. A report is at most this late.
LOOK_SECONDS = LONGEST_WAIT
# The same wait the measure receiver gives its senders while CORSIA is restarting.
RESTART_WAIT = 5.0
# How a database says "not now": busy, locked, out of memory, read-only, interrupted, I/O error, damaged,
# full, can't open, lock protocol. The batch is fine, and those behind it would meet the same, so it is held.
_NOT_NOW = {5, 6, 7, 8, 9, 10, 11, 13, 14, 15}
# What the relay's own close codes mean.
_CLOSED = {
    1009: "the relay sent a batch larger than the protocol allows",
    4401: "the relay doesn't know this key; enrol the public key there",
    4408: "another connection with this key took over",
    4409: "another connection is already using this key",
}


class Stopped(Exception):
    """The connection can't go on without someone changing something."""


class _BadFrame(Exception):
    """The relay sent something outside the protocol."""


class _connect_here(connect):
    """``connect`` to whichever address answers, never to a redirect: the signature goes to the configured relay only."""

    path = ""  # IPv4 or IPv6, once a socket is open

    def process_redirect(self, exc: Exception) -> Exception:
        return exc

    async def create_connection(self) -> ClientConnection:
        """Open the socket here, inside ``open_timeout``, so finding an address has no limit of its own.

        The event loop's own connect tries the addresses one after another with no limit on each, so one dead path
        (IPv6 can fail alone) used up the whole wait on every try, and the address that worked was never reached.
        """
        url = urlsplit(self.uri)
        port = url.port or (443 if url.scheme == "wss" else 80)
        found = await asyncio.get_running_loop().getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)
        sock = await start_connection(found, happy_eyeballs_delay=NEXT_ADDRESS_SECONDS)
        self.path = "IPv6" if sock.family == socket.AF_INET6 else "IPv4"
        self.connection_kwargs["sock"] = sock
        return await super().create_connection()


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
        code = getattr(error, "sqlite_errorcode", None)  # None when the app's own write queue refused, not SQLite
        return is_lock_refusal(error) or (code is not None and code & 0xFF in _NOT_NOW)
    return isinstance(error, (OSError, MemoryError))


@dataclass(frozen=True)
class _Unstorable:
    """A batch that can never be stored: why, and how many records it held (1 when it can't be read)."""

    reason: str
    records: int


async def _admit(agent: str, body: str) -> otlp_batch.Admitted | _Unstorable:
    try:
        return await otlp_batch.admit(agent, body.encode(), otlp_decode.JSON)
    except otlp_decode.MalformedRequest as error:
        return _Unstorable(str(error), 1)
    except otlp_batch.TooManyRecords as error:
        return _Unstorable(str(error), error.count)


def _give_up(agent: str, batch: _Unstorable) -> None:
    """Count every record of a batch that can never be stored, where its agent sees refusals."""
    text = f"a batch from the relay was dropped: {batch.reason}."
    with write_transaction(None, scope="relay_give_up") as db:
        refuse_line(db, agent, text, event_name="", count=batch.records)


def _where(error: Exception) -> str:
    """The error's type and the lines it came through. Never its message, which can carry what was sent."""
    steps = " > ".join(
        f"{Path(frame.f_code.co_filename).name}:{line}" for frame, line in traceback.walk_tb(error.__traceback__))
    return f"{type(error).__name__} at {steps}"


async def _reply(ws: ClientConnection, kind: str) -> dict[str, Any]:
    """The relay's next frame, which must be of this kind."""
    async with asyncio.timeout(REPLY_SECONDS):  # Not wait_for: on 3.11 it can swallow a stop that lands with it (#3364).
        return _frame(await ws.recv(), kind)


async def _hold(ws: ClientConnection, seconds: float) -> None:
    """Wait before trying a batch again, or raise ConnectionClosed as soon as the connection it came on is gone."""
    try:
        async with asyncio.timeout(seconds):  # Not wait_for, as in _reply.
            await ws.wait_closed()
    except TimeoutError:
        return
    raise ws.protocol.close_exc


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
            logger.error("the saved relay connection could not be read: {}", _where(error))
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

    def _report(self, connection: Connection, problem: str) -> None:
        """Tell the CORSIA agent, who can change the connection, and note it for the agent whose measurements it carries."""
        from automation.update_failure_notice import tell_relay_stuck_detached

        REGISTRY.note(connection.agent_thread_id, f"measurements over the relay are missing or late: the connection {problem}.")
        tell_relay_stuck_detached(
            connection.user_id,
            f"The measurement relay connection {problem}. Until that is fixed, measurements for agent "
            f"{connection.agent_thread_id} are missing or late, and any the relay holds past its own limit are lost. "
            "GET /api/relay/connection shows its state; PUT saves it again and restarts it, and DELETE removes it with its key.",
            delivery_id=f"relay-connection-stuck:{uuid.uuid4().hex}",
        )

    def _trouble(self) -> str | None:
        """What keeps measurements from arriving now, or None while all is well."""
        if self.state != "connected" or self.detail:
            return self.detail or self.state
        return f"batches that failed here and wait at the relay: {self.failed_batches}" if self.failed_batches else None

    async def _watch(self, connection: Connection) -> None:
        """Report trouble that lasts, once until all is well again. It asks how long, never why, so no cause is missed."""
        well_at, told = time.monotonic(), False
        while True:
            await asyncio.sleep(LOOK_SECONDS)
            if (trouble := self._trouble()) is None:
                well_at, told = time.monotonic(), False
            elif not told and time.monotonic() - well_at >= TELL_AFTER:
                self._report(connection, f"hasn't worked properly for {TELL_AFTER // 3600} hours: {trouble}")
                told = True

    async def _run(self, connection: Connection) -> None:
        watch = asyncio.create_task(self._watch(connection), name="relay-connection-watch")
        try:
            await self._stay_connected(connection)
        finally:
            watch.cancel()

    async def _stay_connected(self, connection: Connection) -> None:
        wait = 1.0
        while True:
            began = time.monotonic()
            try:
                await self._session(connection)
                detail = "the relay closed the connection"
            except (Stopped, relay_key.KeyUnusable) as error:
                self._now("stopped", str(error))
                logger.error("relay connection stopped: {}", error)
                self._report(connection, f"has stopped and won't start again by itself: {error}")
                return
            except ConnectionClosed as error:
                closed = error.rcvd or error.sent
                detail = _CLOSED.get(closed.code if closed else 0, "the connection was lost")
            except InvalidStatus as error:
                detail = f"the address answered {error.response.status_code} instead of connecting"
            except _BadFrame:
                detail = "the relay sent something this version doesn't understand"
            except (OSError, TimeoutError, WebSocketException) as error:
                detail = f"can't reach the relay ({type(error).__name__})"
            except Exception as error:  # noqa: BLE001 - a bug here must not end the connection for good
                detail = f"an unexpected error ({type(error).__name__})"
                logger.error("relay connection failed: {}", _where(error))
            if detail != self.detail:
                logger.warning("relay connection: {}; trying again", detail)
            self._now("waiting", detail)
            if time.monotonic() - began > WORKED_SECONDS:
                wait = 1.0
            await asyncio.sleep(wait * random.uniform(0.5, 1.0))
            wait = min(wait * 2, LONGEST_WAIT)

    async def _session(self, connection: Connection) -> None:
        key = await run_off_db(relay_key.load)
        quiet = logging.getLogger(f"{__name__}.websockets")
        quiet.setLevel(logging.CRITICAL)  # its own lines can carry frames
        address = urlsplit(connection.address)
        relay = _connect_here(
            connection.address, proxy=None, max_size=FRAME_LIMIT, max_queue=QUEUE_FRAMES, compression=None,
            open_timeout=REPLY_SECONDS, close_timeout=CLOSE_SECONDS, ping_interval=PING_SECONDS,
            ping_timeout=PING_SECONDS, logger=quiet, ssl=await run_off_db(client_context) if address.scheme == "wss" else None,
        )
        async with relay as ws:
            await self._sign_in(ws, key, address.hostname or "")
            self._now("connected")
            self.failed_batches = 0  # the relay sends every one of them again now
            logger.info("relay connected over {}", relay.path)
            async for raw in ws:
                event = _frame(raw, "ev")
                seq, body = event.get("seq"), event.get("body")
                if type(seq) is not int or not isinstance(body, str):
                    raise _BadFrame("incomplete batch")
                if (refused := await self._store(connection, ws, seq, body)) is not None:
                    await ws.send(json.dumps({"t": "ack", "seq": seq, "refused": refused}))

    async def _sign_in(self, ws: ClientConnection, key: Ed25519PrivateKey, host: str) -> None:
        hello = await _reply(ws, "hello")
        try:
            nonce = base64.b64decode(hello.get("nonce") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            nonce = b""
        if len(nonce) != 32:
            raise _BadFrame("bad nonce")
        signature = key.sign(CONTEXT + host.encode() + b"\0" + nonce)
        await ws.send(json.dumps({
            "t": "auth", "key": relay_key.public_half(key), "sig": base64.b64encode(signature).decode()}))
        ready = await _reply(ws, "ready")
        if ready.get("role") != "receive":
            raise Stopped("the relay enrolled this key to send, not to receive")

    async def _store(self, connection: Connection, ws: ClientConnection, seq: int, body: str) -> int | None:
        """Store one batch, holding it while nothing can be stored; returns how many records were refused.

        However often it is tried, it counts once against the agent's records a minute.

        None when it failed for a reason of its own: it stays with the relay, and the next one gets its turn.
        """
        agent, wait = connection.agent_thread_id, 1.0
        batch: otlp_batch.Admitted | _Unstorable | None = None
        while True:
            if not await run_read(_owner_present, connection):
                raise Stopped("the agent these measurements belong to is gone")
            try:
                if await run_read(is_draining):
                    pause = RESTART_WAIT
                else:
                    batch = batch or await _admit(agent, body)
                    return await self._take(agent, batch)
            except otlp_batch.OverCap as error:
                pause = error.wait
            except Exception as error:  # noqa: BLE001 - sorted here into "not now" and "not this one"
                kind = type(error).__name__
                if not _not_now(error):
                    self.failed_batches += 1
                    logger.error("relay batch {} failed and stays with the relay: {}", seq, _where(error))
                    REGISTRY.note(agent, f"batch {seq} from the relay failed ({kind}); it comes again on the next connection.")
                    return None
                logger.warning("relay batch {} could not be stored yet: {}", seq, _where(error))
                self._now("connected", f"a batch can't be stored yet ({kind}); trying again")
                pause, wait = wait, min(wait * 2, LONGEST_WAIT)
            await _hold(ws, pause)

    async def _take(self, agent: str, batch: otlp_batch.Admitted | _Unstorable) -> int:
        """Store one batch, or refuse all of it when it can never be stored; returns how many records were refused."""
        if isinstance(batch, _Unstorable):
            await run_in_db(_give_up, agent, batch)
            refused = batch.records
            self.dropped_batches += 1
            logger.error("a relay batch was dropped: {}", batch.reason)
        else:
            refused = len((await otlp_batch.take(agent, batch, measurement_only=True)).refused)
        self.batches += 1
        self.records += batch.records
        self.refused += refused
        self.last_batch_at = time.time()
        self._now("connected")
        emit_product_event(
            "otlp_intake", "relay_batch_taken", thread_id=agent, properties={"records": batch.records, "rejected": refused},
        )
        return refused


client = RelayClient()
