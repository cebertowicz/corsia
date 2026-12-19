"""The spooler's file writes and the webhook secret lookup run off the event loop.

Stall dumps from the serving backend showed the event loop held for seconds by two
paths: the managed-process output spooler writing log files (and rewriting its tail)
on the loop thread, and the webhook receiver resolving its signing secret with a
synchronous SQLite read on the loop during a burst of deliveries. Each test here
drives one path in-process with a fixed-cost stub and measures loop lag with a
ticker task; run against the pre-change code the same tests report the high lag.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import threading
import time

import pytest

from host_access.managed_log import read_log_tail, tail_log_path
from host_access.processes import ProcessOwner, ProcessRecord, _RuntimeProcess
from host_access.redaction import REDACTED

CHUNK = 64 * 1024
TICK = 0.001
# One stubbed file write's fixed cost, and the low-lag bar: a run whose loop
# never waits on a write stays an order of magnitude below the stub itself.
WRITE_SECONDS = 0.02
LOW_LAG_SECONDS = 0.03


def _owner(tmp_path: Path, **overrides) -> ProcessOwner:
    options = {
        "runtime_dir": tmp_path,
        "term_grace_seconds": 0.1,
        "kill_grace_seconds": 1.0,
        "long_running_poll_seconds": 0.05,
        "long_running_tail_bytes": 8 * CHUNK,
    }
    options.update(overrides)
    return ProcessOwner(**options)


def _runtime(tmp_path: Path, name: str = "spool", *, owner_marker: str = "") -> _RuntimeProcess:
    record = ProcessRecord(
        handle=name,
        thread_id="thread-a",
        turn_id="turn-a",
        lease_id=None,
        lease_revision=None,
        permit_id=None,
        pid=os.getpid(),
        pgid=os.getpid(),
        creation_fingerprint="fingerprint",
        mode="background",
        log_path=tmp_path / f"{name}.log",
        terminal_state="running",
    )
    return _RuntimeProcess(record=record, process=None, owner_marker=owner_marker)


def _streaming_reader(chunks: list[bytes]) -> tuple[asyncio.StreamReader, asyncio.Task[None]]:
    """A reader the chunks arrive into over time, like a real process's stdout.

    Pre-fed data would give the spool no suspension point at all: the whole
    read/write loop would run in one synchronous burst and the ticker would
    never get a turn, which is exactly the stall this replaces.
    """
    reader = asyncio.StreamReader()

    async def _feed() -> None:
        for chunk in chunks:
            reader.feed_data(chunk)
            await asyncio.sleep(0.001)
        reader.feed_eof()

    return reader, asyncio.create_task(_feed())


async def _lag_ticker(samples: list[float]) -> None:
    loop = asyncio.get_running_loop()
    while True:
        scheduled = loop.time() + TICK
        await asyncio.sleep(TICK)
        samples.append(loop.time() - scheduled)


class _SlowFile:
    """A log file whose every write carries a fixed in-process cost."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def write(self, data):
        time.sleep(WRITE_SECONDS)
        return self._inner.write(data)

    def flush(self):
        self._inner.flush()

    def close(self):
        self._inner.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._inner.close()
        return False

    def __getattr__(self, name):
        return getattr(self._inner, name)


@pytest.mark.asyncio
async def test_spool_writes_do_not_hold_the_event_loop(tmp_path, monkeypatch):
    from host_access import managed_log, managed_runtime

    real_open_new_log = managed_log.open_new_log
    real_path_open = Path.open
    monkeypatch.setattr(
        managed_runtime, "open_new_log", lambda path: _SlowFile(real_open_new_log(path)),
    )
    monkeypatch.setattr(
        Path, "open", lambda path, mode="r", *a, **k: _SlowFile(real_path_open(path, mode, *a, **k)),
    )

    tail_cap = 8 * CHUNK
    owner = _owner(tmp_path, long_running_tail_bytes=tail_cap)
    runtime = _runtime(tmp_path)
    chunks = [bytes([index % 251]) * CHUNK for index in range(160)]  # 10 MiB
    reader, feeder = _streaming_reader(chunks)
    lag: list[float] = []
    ticker = asyncio.create_task(_lag_ticker(lag))
    try:
        await asyncio.gather(feeder, owner._spool_head_and_tail(runtime, reader))
    finally:
        ticker.cancel()
        feeder.cancel()
        await asyncio.gather(ticker, feeder, return_exceptions=True)

    # The pre-change shape (writes on the loop) held the loop for tens of
    # milliseconds per chunk on this input; off-loop writes stay far below
    # the 20 ms stub cost.
    print(f"spool max loop lag: {max(lag) * 1000:.1f} ms")
    assert max(lag) < LOW_LAG_SECONDS

    expected = b"".join(chunks)
    head = (tmp_path / "spool.log").read_bytes()
    tail_path = tail_log_path(tmp_path / "spool.log")
    tail = tail_path.read_bytes()
    # The head keeps its first bytes, the tail its final ones, and the tail's
    # on-disk size stays within twice the cap.
    assert head == expected[:256 * 1024]
    assert len(tail) <= 2 * tail_cap
    assert tail[-tail_cap:] == expected[-tail_cap:]
    # Every reader of the tail reads from the end: it still gets the last cap bytes.
    assert read_log_tail(
        tmp_path / "spool.log", long_running=True, limit_bytes=tail_cap,
    )[-tail_cap:] == expected[-tail_cap:]


@pytest.mark.asyncio
async def test_tail_trim_cost_per_output_falls_and_the_last_cap_bytes_hold(tmp_path, monkeypatch):
    from host_access import managed_runtime

    rewritten = 0
    real_retain = managed_runtime.retain_tail

    def counting_retain(path, keep_bytes):
        nonlocal rewritten
        result = real_retain(path, keep_bytes)
        rewritten += result
        return result

    monkeypatch.setattr(managed_runtime, "retain_tail", counting_retain)

    tail_cap = 1024 * 1024
    owner = _owner(tmp_path, long_running_tail_bytes=tail_cap)
    runtime = _runtime(tmp_path, owner_marker="OWNER-MARKER-XYZ")
    total_bytes = 8 * 1024 * 1024
    chunks = [bytes([index % 251]) * CHUNK for index in range(total_bytes // CHUNK)]
    # The owner marker is redacted before any byte reaches a file.
    chunks[3] = b"OWNER-MARKER-XYZ" + chunks[3][16:]
    reader, feeder = _streaming_reader(chunks)
    await asyncio.gather(feeder, owner._spool_head_and_tail(runtime, reader))

    per_mb = rewritten / tail_cap / (total_bytes / tail_cap)
    print(f"tail trim bytes rewritten per MiB of output: {per_mb * tail_cap:.0f} ({per_mb:.3f} MiB per MiB)")
    # One trim per cap of output, each rewriting the last cap bytes: 7 trims
    # over this 128-chunk, 8 MiB input, 7 MiB rewritten. The pre-change shape
    # measured ~105 MiB (13.1 MiB per MiB) on a comparable input.
    assert rewritten == 7 * tail_cap

    tail_path = tail_log_path(tmp_path / "spool.log")
    assert tail_path.stat().st_size <= 2 * tail_cap
    expected = b"".join(chunks)
    redacted = expected.replace(b"OWNER-MARKER-XYZ", REDACTED.encode())
    tail = tail_path.read_bytes()
    assert b"OWNER-MARKER-XYZ" not in tail
    assert tail[-tail_cap:] == redacted[-tail_cap:]
    assert read_log_tail(
        tmp_path / "spool.log", long_running=True, limit_bytes=tail_cap,
    )[-tail_cap:] == redacted[-tail_cap:]
    # Bytes were dropped from the tail, so the record says so.
    assert runtime.record.log_truncated


@pytest.mark.asyncio
async def test_webhook_burst_does_not_hold_the_event_loop(monkeypatch):
    from unittest.mock import patch

    from api import webhook_receivers
    from events.connectors import (
        _REGISTRY,
        ConnectorManifest,
        EventTypeDecl,
        ReceiverDecl,
        register,
    )
    from starlette.requests import Request

    async def translate(delivery):
        raise AssertionError("the translator must not run in this test")

    register(ConnectorManifest(
        connector="burst",
        namespace="burst",
        version="1",
        event_types={"ping.seen": EventTypeDecl("ping.seen", ("id",), ("id",))},
        classify=lambda raw: "ping.seen",
        extract_facts=lambda raw, routed: {},
        build_artifact_ref=lambda event_type, facts, raw: None,
        receiver=ReceiverDecl(
            translator=translate,
            secret=[REDACTED],
            signature_header="x-test-signature",
            signature_prefix="sha256=",
            delivery_id_header="x-test-delivery",
            max_body_bytes=1024 * 1024,
        ),
    ))
    try:
        def slow_lookup(decl):
            # A slow key-store read, the cost the stall dumps showed on the loop.
            time.sleep(0.05)
            return None

        monkeypatch.setattr(webhook_receivers, "receiver_secret", slow_lookup)
        deliveries = 24
        bodies = [b'{"id": 1}' for _ in range(deliveries)]

        def _request(body: bytes) -> Request:
            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            scope = {
                "type": "http", "method": "POST", "path": "/webhooks/burst",
                "headers": [
                    (b"x-test-signature", b"sha256=deadbeef"),
                    (b"x-test-delivery", b"delivery-1"),
                    (b"content-type", b"application/json"),
                ],
            }
            return Request(scope, receive)

        answers = []

        async def _deliver_burst() -> None:
            # Deliveries arrive over a couple of seconds, like a real burst.
            for body in bodies:
                answers.append(await webhook_receivers.handle_receiver("burst", _request(body)))
                await asyncio.sleep(0.005)

        lag: list[float] = []
        ticker = asyncio.create_task(_lag_ticker(lag))
        try:
            with patch("api.webhook_receivers.emit_product_event") as event:
                await _deliver_burst()
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
        assert event.call_count == deliveries

        # The pre-change shape (the lookup on the loop) measured a max lag at
        # or above the 50 ms stub cost per delivery; on the read lane the loop
        # never waits for the lookup.
        print(f"webhook burst max loop lag: {max(lag) * 1000:.1f} ms")
        assert max(lag) < LOW_LAG_SECONDS
        assert [answer.status_code for answer in answers] == [401] * deliveries
    finally:
        _REGISTRY.pop("burst", None)


@pytest.mark.asyncio
async def test_cancelled_spool_joins_its_in_flight_write(tmp_path, monkeypatch):
    """A cancel while a chunk's write is in flight must not abandon the writer.

    ``asyncio.to_thread`` only cancels the awaiting wrapper; the worker thread
    keeps running, so a cancelled spool could close the log handles under a
    still-writing emit. ``infra.db_async.run_off_db`` shields the worker, joins
    it on cancellation and then re-raises: the in-flight write finishes before
    any file closes, and no second emit can race the first.
    """
    from host_access import managed_log, managed_runtime

    events: list[tuple] = []
    write_started = threading.Event()
    release_write = threading.Event()
    real_open_new_log = managed_log.open_new_log
    real_path_open = Path.open

    class GatedFile:
        """A log file whose first write blocks until the test releases it."""

        def __init__(self, inner, kind):
            self._inner = inner
            self._kind = kind

        def write(self, data):
            if not write_started.is_set():
                events.append(("write-start", self._kind))
                write_started.set()
                release_write.wait(5.0)
            try:
                self._inner.write(data)
            except BaseException as exc:
                events.append(("write-error", self._kind, type(exc).__name__))
                raise
            events.append(("write", self._kind))
            return len(data)

        def flush(self):
            self._inner.flush()

        def close(self):
            events.append(("close", self._kind))
            self._inner.close()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
            return False

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def _kind(path) -> str:
        return "tail" if path.name.endswith(".tail.log") else "head"

    monkeypatch.setattr(
        managed_runtime, "open_new_log",
        lambda path: GatedFile(real_open_new_log(path), _kind(path)),
    )
    monkeypatch.setattr(
        Path, "open",
        lambda path, mode="r", *a, **k: GatedFile(real_path_open(path, mode, *a, **k), _kind(path)),
    )

    owner = _owner(tmp_path, long_running_tail_bytes=8 * CHUNK)
    runtime = _runtime(tmp_path)
    chunks = [bytes([index % 251]) * CHUNK for index in range(8)]
    reader, feeder = _streaming_reader(chunks)
    spool = asyncio.create_task(owner._spool_head_and_tail(runtime, reader))
    try:
        for _ in range(500):
            if write_started.is_set():
                break
            await asyncio.sleep(0.01)
        assert write_started.is_set(), "the spool never reached a file write"

        spool.cancel()
        # The task must not finish while its writer is still in flight:
        # cancellation joins the writer instead of abandoning it.
        done, _pending = await asyncio.wait({spool}, timeout=0.3)
        release_write.set()
        with pytest.raises(asyncio.CancelledError):
            await spool
    finally:
        release_write.set()
        feeder.cancel()
        await asyncio.gather(feeder, return_exceptions=True)

    assert not done, "the spool task finished while its write was still in flight"
    assert not any(event[0] == "write-error" for event in events)
    last_write = max(index for index, event in enumerate(events) if event[0] == "write")
    first_close = next(index for index, event in enumerate(events) if event[0] == "close")
    # The in-flight write finishes before any file closes, and both handles
    # close exactly once, after that write.
    assert first_close > last_write
    assert [event[1] for event in events if event[0] == "close"] == ["head", "tail"]
    # The chunk whose write was joined is fully in both files, in order.
    assert (tmp_path / "spool.log").read_bytes() == chunks[0]
    assert tail_log_path(tmp_path / "spool.log").read_bytes() == chunks[0]