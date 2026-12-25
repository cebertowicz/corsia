"""Real Chrome: a site clear deletes the file of pages' performance reports, and the first delete after a start no longer
has that store to wait for.

Chrome is started with the arguments CORSIA starts it with on a Mac. The native browser job runs that on Linux, which
shows what Chrome does with them, not how CORSIA's browser starts there; the integration job runs the first test on a
Mac's installed Chrome.

A page needs no trial token for the store where Chrome is started with the feature named in --enable-features, so the
tests fill it that way. Pages come from a loopback server; no outside site is contacted.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import sqlite3
import sys
from threading import Thread
import time
import traceback
import warnings

import pytest

from host_access import browser_cdp, browser_chrome, browser_executables, browser_launch
from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records
from tests.test_browser_grant_cleanup import outcomes, owner, reset_records, runtime  # noqa: F401 - fixture
from tests.test_browser_site_clear_frames_e2e import evaluate, open_alone

NATIVE_JOB = os.environ.get("CORSIA_NATIVE_BROWSER_TEST") == "1"
MAC_JOB = (sys.platform == "darwin" and os.environ.get("CORSIA_CONTRACT_SUITE") == "1"
           and browser_executables.SYSTEM_CHROME.exists())
pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not (NATIVE_JOB or MAC_JOB), reason="native browser job, or the macOS integration job with Chrome installed",
)]

FEATURE = "DeclarativePerformanceObserver"
STORE = 16  # Chrome's number for this store in the trace of a delete (StoragePartitionImpl's TracingDataType)


@contextmanager
def _site():
    """The port of a server whose pages ask Chrome to keep their performance reports."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Performance-Observer", 'report-to="main", entry-types=(navigation), capture-early-failures=?1')
            self.end_headers()
            self.wfile.write(b"<!doctype html><title>open</title>")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def store_on(monkeypatch):
    """Start Chrome with the product's flags, except that the store is on."""
    @contextmanager
    def switched():
        flags = [flag.replace(f",{FEATURE}", "") if flag.startswith("--disable-features=") else
                 f"{flag},{FEATURE}" if flag.startswith("--enable-features=") else flag
                 for flag in browser_chrome.CHROME_FLAGS]
        assert sum(FEATURE in flag for flag in flags) == 1
        with monkeypatch.context() as patch:
            patch.setattr(browser_chrome, "CHROME_FLAGS", tuple(flags))
            yield
    return switched


@asynccontextmanager
async def _chrome(tmp_path: Path, profile: Path, start: int):
    installed = os.environ["CORSIA_NATIVE_CHROME_BINARY"] if NATIVE_JOB else browser_executables.SYSTEM_CHROME
    executable = str(Path(installed).resolve(strict=True))
    # As every start on a saved profile does (browser_session_launch.start_chrome). A tab Chrome reopens gives a clear no
    # answer until Chrome loads it, which on a busy machine takes longer than the clear waits.
    browser_launch.forget_open_pages(str(profile))
    chrome = await browser_chrome.ChromeProcess.launch(
        executable, profile=str(profile), headless=True, ua=None, record=(tmp_path, f"session{start:06d}"))
    try:
        async with browser_cdp.CdpClient(chrome.endpoint, max_size=64 * 2**20) as browser:
            yield chrome, browser
    finally:
        await chrome.close()  # Chrome finishes what it still had to write to the store before it exits.


def _files(profile: Path) -> list[str]:
    return sorted(path.name for path in profile.rglob("declarative_performance_observer.db*"))


def _sites(profile: Path) -> set[str]:
    with sqlite3.connect(profile / "Default" / "declarative_performance_observer.db") as store:
        rows = store.execute("SELECT origin FROM declarative_performance_observer_policies").fetchall()
    store.close()
    return {row[0] for row in rows}


@pytest.fixture
def calls(monkeypatch):
    """Every browser call as it ends: when it began, how long it took, and whether Chrome answered."""
    made: list[str] = []
    began, call_in = time.monotonic(), browser_cdp.CdpClient.call_in

    async def timed(self, session_id, method, **params):
        start, end = time.monotonic(), "no answer"
        try:
            result = await call_in(self, session_id, method, **params)
            end = "answered"
            return result
        finally:
            made.append(f"at {start - began:.2f} s, {time.monotonic() - start:.2f} s, {end}: {method}")

    monkeypatch.setattr(browser_cdp.CdpClient, "call_in", timed)
    return made


async def _trace_events(browser: browser_cdp.CdpClient) -> list[dict]:
    await browser.send("Tracing.end")
    events: list[dict] = []
    while (message := json.loads(await asyncio.wait_for(browser.socket.recv(), 30))).get("method") != "Tracing.tracingComplete":
        if message.get("method") == "Tracing.dataCollected":
            events += message["params"]["value"]
    return events


def _slow_work(events: list[dict]) -> list[str]:
    """Each kind of saved data a delete waited for, and each task that held one of Chrome's threads for 0.3 s or more."""
    threads = {(e["pid"], e["tid"]): e["args"]["name"] for e in events if e["name"] == "thread_name"}
    timed = [e for e in events if "ts" in e and e["ph"] != "M"]
    first = min((e["ts"] for e in timed), default=0)
    lines, open_parts = [], {}
    for event in sorted(timed, key=lambda e: e["ts"]):
        at = (event["ts"] - first) / 1e6
        key = (event["name"], event.get("id") or json.dumps(event.get("id2", {})))
        if "browsing_data" in event.get("cat", "") and event["ph"] in "bS":
            open_parts[key] = (at, event.get("args", {}).get("data_type"))
        elif event["ph"] in "eF" and key in open_parts:
            start, kind = open_parts.pop(key)
            lines.append(f"trace {start:.2f} s, {at - start:.2f} s: {event['name']} {kind}")
        elif event["ph"] == "X" and event.get("dur", 0) >= 300_000:
            lines.append(f"trace {at:.2f} s, {event['dur'] / 1e6:.2f} s: task on {threads.get((event['pid'], event['tid']))} "
                         f"{json.dumps(event.get('args', {}))[:200]}")
    return lines + [f"trace {start:.2f} s, never finished: {name[0]} {kind}" for name, (start, kind) in open_parts.items()]


@asynccontextmanager
async def _explained(browser: browser_cdp.CdpClient, calls: list[str], outcome):
    """Say where the time of a clear went: the line that failed, every browser call, and Chrome's own trace."""
    calls.append("the clear begins")
    errors: list[str] = []
    handler = logging.Handler(logging.WARNING)
    setattr(handler, "emit", lambda _record: errors.extend([traceback.format_exc()] if sys.exc_info()[0] else []))
    cleanup.log.addHandler(handler)
    await browser.call("Tracing.start", transferMode="ReportEvents",
                       traceConfig={"includedCategories": ["browsing_data", "toplevel"]})
    try:
        yield
    finally:
        cleanup.log.removeHandler(handler)
        if errors:
            await asyncio.sleep(20)  # Chrome goes on with a delete nobody waits for any more; the trace then has its end
        work = _slow_work(await _trace_events(browser))
        warnings.warn("\n".join([f"{outcome()} load {os.getloadavg()} cpus {os.cpu_count()}", *calls, *work, *errors]), stacklevel=1)


@pytest.mark.parametrize("how", ["running", "at launch"])
async def test_a_site_clear_deletes_the_file_and_it_stays_gone(tmp_path, store_on, reset_records, calls, how):  # noqa: F811
    profile = tmp_path / "chrome-profile"
    with _site() as port:
        site, other = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
        with store_on():
            async with _chrome(tmp_path, profile, 1) as (_, browser):
                await open_alone(browser, f"{site}/")
                await open_alone(browser, f"{other}/")
                for _ in range(300):  # Chrome opens the store at its lowest priority
                    if _files(profile):
                        break
                    await asyncio.sleep(0.1)
        assert _sites(profile) == {site, other}

        records.end(str(profile), site)
        async with _chrome(tmp_path, profile, 2) as (chrome, browser):
            item = runtime(str(profile))
            item.chrome = chrome
            async with _explained(browser, calls, lambda: outcomes(reset_records)):
                if how == "running":
                    await cleanup.clear_running(owner(item), str(profile), "127.0.0.1", "revoked")
                else:
                    await cleanup.recover_launch(item)
            assert outcomes(reset_records) == ["cleared"]
            assert _files(profile) == []
            page = await open_alone(browser, f"{other}/")
            assert await evaluate(browser, page, "document.title") == "open"
        assert _files(profile) == []

        async with _chrome(tmp_path, profile, 3) as (_, browser):
            await open_alone(browser, f"{site}/")
            await open_alone(browser, f"{other}/")
        assert _files(profile) == []


async def _parts_of_the_first_delete(browser: browser_cdp.CdpClient) -> set[int]:
    """Chrome's number for each kind of saved data it waited for, from its own trace of the delete."""
    [page, *_] = [row for row in (await browser.call("Target.getTargets"))["targetInfos"] if row["type"] == "page"]
    session = (await browser.call("Target.attachToTarget", targetId=page["targetId"], flatten=True))["sessionId"]
    await browser.call("Tracing.start", transferMode="ReportEvents", traceConfig={"includedCategories": ["browsing_data"]})
    await asyncio.wait_for(browser.call_in(
        session, "Storage.clearDataForOrigin", origin="http://unused.localhost", storageTypes="all"), 60)
    return {event["args"]["data_type"] for event in await _trace_events(browser) if "data_type" in event.get("args", {})}


@pytest.mark.skipif(not NATIVE_JOB, reason="native browser job only")
async def test_the_first_delete_after_a_start_does_not_wait_for_the_store(tmp_path, store_on, monkeypatch):
    """That store was the part that made it slow. Which parts there are is the same on a fast and on a busy machine."""
    async with _chrome(tmp_path, tmp_path / "off", 1) as (_, browser):
        parts = await _parts_of_the_first_delete(browser)
    assert parts and STORE not in parts
    with store_on():
        async with _chrome(tmp_path, tmp_path / "on", 2) as (_, browser):
            assert await _parts_of_the_first_delete(browser) == parts | {STORE}
    # Chrome was told to turn the same feature on as well: off still wins.
    inherited = os.environ.get("AGENT_BROWSER_ARGS")
    monkeypatch.setenv("AGENT_BROWSER_ARGS", ",".join(filter(None, [inherited, f"--enable-features={FEATURE}"])))
    async with _chrome(tmp_path, tmp_path / "both", 3) as (_, browser):
        assert await _parts_of_the_first_delete(browser) == parts
