"""Cross-site saved-login journey on the isolated native-browser runner."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import ssl
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from host_access import browser_cdp

USERNAME = "person@example.test"
SENTINEL = "éééééééé"


def record_step(message: str) -> None:
    log_dir = os.environ.get("CORSIA_JOURNEY_LOG_DIR")
    if log_dir:
        with (Path(log_dir) / "steps.log").open("a", encoding="utf-8") as log:
            log.write(message + "\n")


# Not measured in job log; bound = job ceiling share: 20s = 900s / 45.
async def bounded(step: str, operation, seconds: float = 20):
    started = time.monotonic()
    record_step(f"started: {step}")
    try:
        result = await asyncio.wait_for(operation, timeout=seconds)
    except TimeoutError:
        # Temporary submit-hang diagnostics; remove before merge.
        record_step(f"timed out: {step} ({time.monotonic() - started:.2f}s)")
        pytest.fail(f"Journey timed out: {step}", pytrace=False)
    except AssertionError as exc:
        record_step(f"failed: {step}")
        raise AssertionError(f"Journey step failed: {step}") from exc
    finally:
        # Temporary submit-hang diagnostics; remove before merge.
        record_step(f"duration: {step} ({time.monotonic() - started:.2f}s)")
    record_step(f"completed: {step} ({time.monotonic() - started:.2f}s)")
    return result


# Temporary submit-hang diagnostics; remove before merge.
async def timed_probe(step, operation, seconds=5):
    started = time.monotonic()
    try:
        return await asyncio.wait_for(operation, seconds)
    finally:
        record_step(f"duration: {step} ({time.monotonic() - started:.2f}s)")


# Temporary submit-hang diagnostics; remove before merge.
def timed_process(step, *args, **kwargs):
    started = time.monotonic()
    try:
        return subprocess.run(*args, **kwargs)
    finally:
        record_step(f"duration: {step} ({time.monotonic() - started:.2f}s)")


@contextmanager
def https_site(tmp_path: Path, password: str):
    """An HTTPS page at 127.0.0.1 with its form on the distinct localhost site."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    # Not measured in job log; bound = job ceiling share: 20s = 900s / 45.
    # Temporary submit-hang diagnostics; remove before merge.
    timed_process("openssl",
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
    )
    attempts: list[bool] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/":
                body = (f'<!doctype html><title>Sign in fixture</title><h1>Sign in fixture</h1>'
                        f'<input id="top-field" aria-label="Top field"><iframe title="Sign in" '
                        f'src="https://localhost:{self.server.server_port}/login" '
                        'style="width:500px;height:250px;border:0"></iframe>')
            elif self.path == "/login":
                body = ('<!doctype html><title>Sign in</title><form method="post" action="/login">'
                        '<label>Username <input id="user" name="user" type="email" autocomplete="username"></label><br>'
                        '<label>Password <input id="pw" name="pw" type="password" autocomplete="current-password"></label><br>'
                        '<button id="go" type="submit">Sign in</button></form>')
            else:
                self.send_error(404)
                return
            self._send(body)

        def do_POST(self):  # noqa: N802
            fields = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
            password_ok = fields.get("pw") == [password]
            attempts.append(password_ok)
            valid = self.path == "/login" and fields.get("user") == [USERNAME] and password_ok
            self._send("<!doctype html><title>Signed in</title><p>Signed in</p>" if valid else
                       "<!doctype html><title>Failed</title><p>Sign-in failed</p>")

        def _send(self, body: str) -> None:
            payload = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    try:
        yield f"https://127.0.0.1:{port}", f"https://localhost:{port}", cert, attempts
    finally:
        server.shutdown()
        # Temporary submit-hang diagnostics; remove before merge.
        started = time.monotonic()
        thread.join(timeout=5)
        record_step(f"duration: fixture thread join ({time.monotonic() - started:.2f}s)")
        server.server_close()


class JourneyEvidence:
    """Capture only the browser's rendered page; route decisions are described in the log."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=False)
        self.folder = folder
        self.steps: list[str] = []

    async def frame(self, endpoint: str, description: str) -> None:
        number = len(self.steps) + 1
        async with browser_cdp.CdpClient(endpoint) as client:
            result = await client.call("Page.captureScreenshot", format="png")
        (self.folder / f"{number:02d}.png").write_bytes(base64.b64decode(result["data"]))
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self.steps.append(f"- {number:02d}.png — {now} — {description}")

    def write(self) -> None:
        import shutil

        video = "video: not made (no frames)"
        if self.steps and not shutil.which("ffmpeg"):
            video = "video: not made (ffmpeg not found)"
        elif self.steps:
            try:
                # Not measured in job log; bound = job ceiling share: 20s = 900s / 45.
                # Temporary submit-hang diagnostics; remove before merge.
                result = timed_process("ffmpeg",
                    ["ffmpeg", "-loglevel", "error", "-framerate", "1", "-i", str(self.folder / "%02d.png"),
                     "-pix_fmt", "yuv420p", str(self.folder / "journey.mp4")], check=False, timeout=20,
                )
                video = "video: made" if result.returncode == 0 else f"video: not made (ffmpeg exit {result.returncode})"
            except subprocess.TimeoutExpired:
                video = "video: not made (ffmpeg timed out)"
            except OSError:
                video = "video: not made (ffmpeg could not start)"
        (self.folder / "journey.md").write_text(
            "# Saved-login journey\n\n"
            "The private key-store values file contains the saved test password. "
            "All other scanned state, workspace and log files must exclude it. "
            "The images show the browser page; the save and approval are exercised through their application routes.\n\n"
            + "\n".join(self.steps) + "\n\n" + video + "\n", encoding="utf-8",
        )


async def cleanup_browser(owner, evidence: JourneyEvidence, prior_failure: bool) -> None:
    try:
        await bounded("browser cleanup", owner.shutdown())
    except pytest.fail.Exception:
        with (evidence.folder / "journey.md").open("a", encoding="utf-8") as report:
            report.write("\nBrowser cleanup timed out.\n")
        if not prior_failure:
            raise


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_failure", [False, True])
async def test_cleanup_timeout_keeps_evidence_and_prior_failure(tmp_path, prior_failure):
    class StalledOwner:
        async def shutdown(self):
            raise TimeoutError

    evidence = JourneyEvidence(tmp_path / "evidence")
    evidence.write()
    if prior_failure:
        await cleanup_browser(StalledOwner(), evidence, prior_failure)
    else:
        with pytest.raises(pytest.fail.Exception, match="browser cleanup"):
            await cleanup_browser(StalledOwner(), evidence, prior_failure)
    assert "Browser cleanup timed out." in (evidence.folder / "journey.md").read_text()


def test_failed_video_encoder_does_not_fail_journey(tmp_path, monkeypatch):
    from types import SimpleNamespace

    evidence = JourneyEvidence(tmp_path / "evidence")
    evidence.steps.append("frame")
    monkeypatch.setattr("shutil.which", lambda _: "/fake/ffmpeg")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=7))
    evidence.write()
    assert "video: not made (ffmpeg exit 7)" in (evidence.folder / "journey.md").read_text()


def test_https_fixture_distinguishes_sites_and_accepts_only_the_test_login(tmp_path):
    password = secrets.token_hex(24)
    with https_site(tmp_path, password) as (top, frame, cert, attempts):
        context = ssl.create_default_context(cafile=str(cert))
        with urllib.request.urlopen(top, context=context, timeout=5) as response:  # nosec B310 - loopback fixture
            assert f'{frame}/login' in response.read().decode()
        with urllib.request.urlopen(f"{frame}/login", context=context, timeout=5) as response:  # nosec B310
            assert b'type="password"' in response.read()
        body = urllib.parse.urlencode({"user": USERNAME, "pw": password}).encode()
        request = urllib.request.Request(f"{frame}/login", data=body)
        with urllib.request.urlopen(request, context=context, timeout=5) as response:  # nosec B310
            assert b"Signed in" in response.read()
        assert attempts == [True]
        body = urllib.parse.urlencode({"user": USERNAME, "pw": "wrong"}).encode()
        request = urllib.request.Request(f"{frame}/login", data=body)
        with urllib.request.urlopen(request, context=context, timeout=5) as response:  # nosec B310
            assert b"Sign-in failed" in response.read()
        assert attempts == [True, False]


@pytest.mark.asyncio
async def test_bounded_wait_names_the_stalled_step():
    with pytest.raises(pytest.fail.Exception, match="Journey timed out: test step"):
        await bounded("test step", asyncio.sleep(1), seconds=0.01)


def scan_secrets(roots: list[Path], allowed: Path, password: str) -> None:
    """Check every file without disclosing the value or naming any matching file in an error."""
    allowed = allowed.resolve(strict=True)
    assert stat.S_IMODE(allowed.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(allowed.stat().st_mode) == 0o600
    if password not in json.loads(allowed.read_bytes()).values():
        pytest.fail("Password missing from the key store", pytrace=False)
    variants = {password.encode(), urllib.parse.quote_plus(password).encode(),
                json.dumps(password, ensure_ascii=True)[1:-1].encode(), SENTINEL.encode(),
                urllib.parse.quote_plus(SENTINEL).encode(),
                json.dumps(SENTINEL, ensure_ascii=True)[1:-1].encode()}
    for root in roots:
        assert root.is_dir(), "A required scan root is missing"
        for directory, subdirs, files in os.walk(root, followlinks=False,
                                                  onerror=lambda error: (_ for _ in ()).throw(error)):
            for name in subdirs + files:
                item = Path(directory) / name
                assert not item.is_symlink(), "A scan root contains a symlink"
            for name in files:
                item = Path(directory) / name
                if item.resolve(strict=True) == allowed:
                    continue
                contents = item.read_bytes()
                if any(value in contents for value in variants):
                    pytest.fail("Password found outside the key store", pytrace=False)


def test_scan_checks_all_password_encodings_and_file_permissions(tmp_path):
    folder = tmp_path / "keys"
    folder.mkdir(mode=0o700)
    allowed = folder / "values.json"
    password = secrets.token_hex(12) + '+/"'
    password += SENTINEL + "x"
    allowed.write_text(json.dumps({"test": password}), encoding="utf-8")
    allowed.chmod(0o600)
    scan_secrets([tmp_path], allowed, password)
    variants = {
        "raw password": password,
        "URL-encoded password": urllib.parse.quote_plus(password),
        "JSON-escaped password": json.dumps(password)[1:-1],
        "sentinel run": SENTINEL,
        "URL-encoded sentinel run": urllib.parse.quote_plus(SENTINEL),
        "JSON-escaped sentinel run": json.dumps(SENTINEL)[1:-1],
    }
    for form in variants.values():
        (tmp_path / "log").write_text(form, encoding="utf-8")
        with pytest.raises(pytest.fail.Exception, match="outside the key store"):
            scan_secrets([tmp_path], allowed, password)
    (tmp_path / "log").unlink()
    allowed.chmod(0o644)
    with pytest.raises(AssertionError):
        scan_secrets([tmp_path], allowed, password)


def trust_for_browser(home: Path, cert: Path) -> None:
    """Install the fixture CA in this test process's private NSS databases only."""
    for nss in (home / ".pki" / "nssdb", home / ".local" / "share" / "pki" / "nssdb"):
        nss.mkdir(parents=True)
        db = f"sql:{nss}"
        # Not measured in job log; bound = job ceiling share: 20s = 900s / 45.
        # Temporary submit-hang diagnostics; remove before merge.
        timed_process("certutil initialize", ["certutil", "-N", "-d", db, "--empty-password"], check=True, capture_output=True, timeout=20)
        # Not measured in job log; bound = job ceiling share: 20s = 900s / 45.
        # Temporary submit-hang diagnostics; remove before merge.
        timed_process("certutil trust", ["certutil", "-A", "-d", db, "-n", "journey fixture", "-t", "C,,", "-i", str(cert)],
                       check=True, capture_output=True, timeout=20)


def seed_scripted_turn(db_path: Path, thread: str, person: str):
    """Admit a real turn for the scripted tool bridge, with no provider call."""
    import sqlite3
    from core.turn_core import persist_turn_start
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_driver import admit_input

    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    db.execute("INSERT INTO threads (id,user_id,title,model,created_at,updated_at) VALUES (?,?,?,?,?,?)",
               (thread, person, "Fresh agent", "mock/test-model", "t", "t"))
    db.commit()
    turn = f"{thread}-turn"
    admission = admit_input(thread, role="user", content="Sign in to the fixture", intent="apply_now",
                            message_id=f"{turn}-input", turn_id=turn, boot_epoch="test-boot", admitted_at="t", db=db)
    assert admission.batch is not None
    begin_batch_write(admission.batch, attempt_id=f"{turn}-write", started_at="t", db=db)
    settle_batch_write(f"{turn}-write", outcome="accepted", db=db)
    identity = persist_turn_start(turn, thread, "mock/test-model", "test", db=db)
    db.commit()
    db.close()
    return identity


async def scripted_call(registry, thread: str, identity, name: str, arguments: dict, number: int) -> str:
    """Use the real harness bridge and durable tool-result publication."""
    from infra.database import get_db
    from subagents.child_thread import persist_assistant_step
    from subagents.harness_tool_bridge import execute_tool

    call_id = f"journey-call-{number}"
    db = get_db()
    step = persist_assistant_step(thread, content="", tool_uses=[{"id": call_id, "name": name,
                                                                  "arguments": arguments}],
                                  turn_id=identity.turn_id, db=db)
    db.commit()
    db.close()
    result = await execute_tool(registry, thread_id=thread, turn_identity=identity,
                                invocation_id=f"journey-invocation-{number}", provider_tool_call_id=call_id,
                                assistant_step_id=step, name=name, arguments=arguments)
    return str(result)


async def person_click_frame(person, endpoint: str, frame_origin: str, selector: str) -> None:
    """Send pane mouse events at the frame field's position in the top viewport."""
    from tests.test_browser_login_capture_e2e import page_value
    from tests.test_browser_login_frames_real import _frame_eval

    top = await page_value(endpoint, "(() => {const b = document.querySelector('iframe').getBoundingClientRect();"
                                     "return {x:b.x,y:b.y}})()")
    inner = await _frame_eval(endpoint, frame_origin,
                              f"(() => {{const b = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                              "return {x:b.x+b.width/2,y:b.y+b.height/2}})()")
    for event_type, button, count in (("mouseMoved", "none", 0), ("mousePressed", "left", 1),
                                      ("mouseReleased", "left", 1)):
        await person._send("input_mouse", {"eventType": event_type, "x": top["x"] + inner["x"],
                                           "y": top["y"] + inner["y"], "button": button, "clickCount": count})


async def frame_signed_in(endpoint: str, origin: str) -> bool | None:
    from tests.test_browser_login_frames_real import _frame_eval

    try:
        text = await _frame_eval(endpoint, origin, "document.body.innerText")
        return True if text == "Signed in" else None
    except (AssertionError, OSError, KeyError):
        return None


# Temporary submit-hang diagnostics; remove before merge.
from tests.test_browser_login_capture_e2e import Person as DiagnosticPersonBase


# Temporary submit-hang diagnostics; remove before merge.
class DiagnosticPerson(DiagnosticPersonBase):
    async def _send(self, kind: str, event: dict) -> None:
        from host_access import browser_pane

        if kind != "input_keyboard" or event.get("key") != "Enter":
            await super()._send(kind, event)
            return
        await browser_pane.before_person_input(self.thread_id, kind, event, "pane")
        await browser_pane.key_event(self.thread_id, event, "pane")


# Temporary submit-hang diagnostics; remove before merge.
async def stall_evidence(endpoint, origin, attempts, evidence, iteration):
    from tests.test_browser_login_frames_real import _frame_eval

    record_step(f"submit stalled: attempts={len(attempts)} verdicts={attempts}")
    try:
        state = await timed_probe("stall frame",
            _frame_eval(endpoint, origin, "({href: location.href, body: document.body.innerText})"))
        record_step(f"submit stalled: frame={json.dumps(state)}")
    except Exception as exc:
        record_step(f"submit stalled: frame read unavailable ({type(exc).__name__})")

    async def probe(method, **params):
        async with browser_cdp.CdpClient(endpoint) as cdp:
            return await cdp.call(method, **params)

    for method, params in (("Runtime.evaluate", {"expression": "1"}), ("Target.getTargets", {})):
        try:
            result = await timed_probe(method, probe(method, **params))
            if method == "Target.getTargets":
                targets = [{"type": item.get("type"), "url": item.get("url")}
                           for item in result.get("targetInfos", [])]
                record_step(f"submit stalled: targets={json.dumps(targets)}")
            else:
                record_step("submit stalled: Runtime.evaluate ok")
        except Exception as exc:
            record_step(f"submit stalled: {method} unavailable ({type(exc).__name__})")

    async def screenshot():
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call("Page.captureScreenshot", format="png")
        (evidence.folder / f"stall-{iteration}.png").write_bytes(base64.b64decode(result["data"]))

    try:
        await timed_probe("stall screenshot", screenshot())
        record_step(f"submit stalled: screenshot stall-{iteration}.png")
    except Exception as exc:
        record_step(f"submit stalled: screenshot unavailable ({type(exc).__name__})")


# Temporary submit-hang diagnostics; remove before merge.
async def submit_hang_loop(top, origin, password, attempts, evidence, monkeypatch, caplog):
    from uuid import uuid4
    from host_access import browser_control
    from host_access.browser_sessions import BrowserSessionOwner
    from host_access.processes import PROCESS_OWNER
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_capture_e2e import _open_sign_in
    from tests.test_browser_login_frames_real import _frame_eval, _ready

    from auth_fixtures import OWNER_USER
    from infra.database import get_db

    stalls = {"keyDown": 0, "keyUp": 0}
    ack_hits = 0
    for i in range(1, 41):
        log_start = len(caplog.records)
        record_step(f"iteration {i}/40")
        thread = f"diagnostic-person-{uuid4().hex}"
        db = get_db()
        db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
                   (thread, OWNER_USER, "Diagnostic sign in", "t", "t"))
        db.commit()
        db.close()
        owner = BrowserSessionOwner(namespace="corsia-login-diagnostic", instance_key=uuid4().hex)
        monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: owner)
        monkeypatch.setattr(PROCESS_OWNER, "run_browser", owner.run)
        browser_control.pane_connected(thread, "pane")
        iteration_start = len(attempts)
        try:
            endpoint = await bounded("diagnostic open", _open_sign_in(owner, thread, top))

            async def frame_ready():
                return await _ready(endpoint, origin)

            await bounded("diagnostic frame ready", _until(frame_ready))
            person = DiagnosticPerson(owner, thread, endpoint)
            await bounded("diagnostic focus username", person_click_frame(person, endpoint, origin, "#user"))
            await bounded("diagnostic type username", person.type(USERNAME))
            await bounded("diagnostic focus password", person_click_frame(person, endpoint, origin, "#pw"))
            await bounded("diagnostic type password", person.type(password))
            username_ok = await bounded("diagnostic username value", _frame_eval(endpoint, origin, "document.querySelector('#user').value")) == USERNAME
            password_ok = await bounded("diagnostic password value", _frame_eval(endpoint, origin, "document.querySelector('#pw').value")) == password
            assert username_ok and password_ok, "diagnostic field values differ"
            for event_type in ("keyDown", "keyUp"):
                event = {"eventType": event_type, "key": "Enter", "code": "Enter", "keyCode": 13,
                         "text": "\r" if event_type == "keyDown" else "", "modifiers": 0}
                try:
                    await bounded(f"diagnostic Enter {event_type}", person._send("input_keyboard", event), 10)
                except pytest.fail.Exception:
                    stalls[event_type] += 1
                    record_step(f"stalls: 1/40, keyDown {stalls['keyDown']}, keyUp {stalls['keyUp']}")
                    await stall_evidence(endpoint, origin, attempts[iteration_start:], evidence, i)
                    break
            if not any(stalls.values()):
                async def submitted():
                    return True if len(attempts) > iteration_start else None

                await bounded("diagnostic sign-in submission", _until(submitted))
                assert attempts[-1], "diagnostic sign-in rejected"
                await bounded("diagnostic sign-in result", _until(lambda: frame_signed_in(endpoint, origin)))
        finally:
            for record in caplog.records[log_start:]:
                if record.name == browser_cdp.__name__ and record.msg == "input acknowledgement timed out: %s %s":
                    ack_hits += 1
                    record_step(f"ack bound hit: {record.args[1]}")
            browser_control.pane_disconnected(thread, "pane")
            try:
                await bounded("diagnostic browser shutdown", owner.shutdown())
            except pytest.fail.Exception:
                if not any(stalls.values()):
                    raise
                record_step("diagnostic cleanup timed out after stall")
        if any(stalls.values()):
            break
    record_step(f"ack bound hits: {ack_hits}/40")
    count = sum(stalls.values())
    line = f"stalls: {count}/40, keyDown {stalls['keyDown']}, keyUp {stalls['keyUp']}"
    record_step(line)
    if count:
        pytest.fail(line, pytrace=False)


async def person_saves(owner, thread, top, origin, password, client, headers, evidence, attempts):
    from host_access import browser_login_capture, browser_steps
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_capture_e2e import _open_sign_in
    from tests.test_browser_login_frames_real import _frame_eval, _ready

    endpoint = await bounded("open person browser", _open_sign_in(owner, thread, top))
    await bounded("person sign-in frame ready", _until(lambda: _ready(endpoint, origin)))
    await bounded("capture sign-in frame", evidence.frame(endpoint, "Cross-site sign-in form before the person's input"))
    person = DiagnosticPerson(owner, thread, endpoint)
    await bounded("focus username", person_click_frame(person, endpoint, origin, "#user"))
    await bounded("type username", person.type(USERNAME))
    await bounded("focus password", person_click_frame(person, endpoint, origin, "#pw"))
    await bounded("type password", person.type(password))
    await bounded("capture entered credentials", evidence.frame(endpoint, "Person entered a username and a masked password"))
    # Temporary submit-hang diagnostics; remove before merge. The two 5s reads
    # are bounded independently so a stalled CDP read cannot hide the timeout.
    for event_type in ("keyDown", "keyUp"):
        event = {"eventType": event_type, "key": "Enter", "code": "Enter", "keyCode": 13,
                 "text": "\r" if event_type == "keyDown" else "", "modifiers": 0}
        try:
            await bounded(f"Enter {event_type}", person._send("input_keyboard", event))
        except pytest.fail.Exception:
            record_step(f"submit stalled: attempts={len(attempts)} verdicts={attempts}")
            try:
                state = await timed_probe("journey stall frame",
                    _frame_eval(endpoint, origin, "({href: location.href, body: document.body.innerText})"))
                record_step(f"submit stalled: frame={json.dumps(state)}")
            except Exception as exc:
                record_step(f"submit stalled: frame read unavailable ({type(exc).__name__})")
            try:
                await timed_probe("journey stall screenshot", evidence.frame(endpoint, "state when submit stalled"))
            except Exception as exc:
                record_step(f"submit stalled: screenshot unavailable ({type(exc).__name__})")
            raise

    async def submitted():
        return True if attempts else None

    await bounded("person sign-in submission", _until(submitted))
    if not attempts[-1]:
        pytest.fail("sign-in rejected: typed password differs", pytrace=False)
    await bounded("person sign-in result", _until(lambda: frame_signed_in(endpoint, origin)))
    await bounded("snapshot after sign-in", owner.run(thread, ("snapshot",), session="existing"))
    async def drain_capture():
        while browser_login_capture._tasks:
            await asyncio.gather(*list(browser_login_capture._tasks))

    await bounded("save capture tasks", drain_capture())
    assert browser_steps.password_step(thread) is None
    offer = await bounded("read save offer", client.get("/api/saved-logins/offer", params={"thread_id": thread}, headers=headers))
    assert offer.status_code == 200
    assert offer.json()["offer"]["site"] == origin
    assert offer.json()["offer"]["username"] == USERNAME
    await bounded("capture save offer", evidence.frame(endpoint, "Person signed in; the backend exposed the save offer"))
    saved = await bounded("save login", client.post("/api/saved-logins/offer/save", json={"thread_id": thread}, headers=headers))
    assert saved.status_code == 200 and saved.json() == {"saved": True}
    listing = await bounded("list saved logins", client.get("/api/saved-logins", headers=headers))
    assert listing.status_code == 200
    logins = listing.json()["logins"]
    assert len(logins) == 1 and logins[0]["site"] == origin and logins[0]["username"] == USERNAME
    assert "password" not in logins[0] and "value" not in logins[0]
    await bounded("capture saved login", evidence.frame(endpoint, "Save accepted and the logins list returned site and username"))


async def agent_signs_in(owner, thread, db_path, top, origin, client, headers, evidence):
    from auth_fixtures import OWNER_USER
    from host_access.decision_capability import INTERACTIVE_UI_HEADER, USER_DECISION_HEADER
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_capture_e2e import page_value
    from tests.test_browser_login_frames_real import _ready
    from tools.browser import BrowserOpenTool
    from tools.browser_actions import BrowserFillTool
    from tools.registry import ToolRegistry

    identity = seed_scripted_turn(db_path, thread, OWNER_USER)
    registry = ToolRegistry()
    registry.register(BrowserOpenTool())
    registry.register(BrowserFillTool())
    outputs = [await bounded("agent opens browser", scripted_call(registry, thread, identity, "browser_open", {"url": top}, 1))]
    endpoint = await bounded("get agent page", owner.page_endpoint(thread))
    await bounded("agent sign-in frame ready", _until(lambda: _ready(endpoint, origin)))
    await bounded("capture agent sign-in", evidence.frame(endpoint, "Fresh agent opened the cross-site sign-in page"))
    login = {"site": origin, "username": USERNAME}
    outputs.append(await bounded("agent requests fill", scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 2)))
    if origin not in outputs[-1] or USERNAME not in outputs[-1]:
        pytest.fail("The fill request did not identify its site and username", pytrace=False)
    pending = await bounded("read fill request", client.get("/api/host-access/leases", params={"root_thread_id": thread},
                               headers={**headers, INTERACTIVE_UI_HEADER: "1"}))
    assert pending.status_code == 200
    fills = [row for row in pending.json()["leases"] if row["kind"] == "fill"]
    assert len(fills) == 1 and fills[0]["state"] == "awaiting_user"
    request = fills[0]
    assert request["site"] == origin and request["username"] == USERNAME
    await bounded("capture pending fill", evidence.frame(endpoint, "Fill is pending; the approval is on the Activity route"))
    approved = await bounded("approve fill", client.post(f'/api/host-access/leases/fills/{request["id"]}/approve',
                                 json={"revision": request["revision"], "application_hash": request["application_hash"],
                                       "duration_seconds": 600},
                                 headers={**headers, USER_DECISION_HEADER: request["decision_capability"]}))
    assert approved.status_code == 200
    outputs.append(await bounded("agent fills login", scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 3)))
    await bounded("agent sign-in result", _until(lambda: frame_signed_in(endpoint, origin)))
    assert await bounded("check top frame", page_value(endpoint, "document.querySelector('#top-field').value")) == ""
    await bounded("capture filled sign-in", evidence.frame(endpoint, "Approved fill submitted the frame and it shows Signed in"))
    return outputs


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("CORSIA_BROWSER_E2E") != "1", reason="requires isolated native browser runner")
async def test_saved_login_cross_site_journey(isolated_db, tmp_path, monkeypatch, caplog):
    """Person saves through the pane; a fresh scripted agent requests and uses the saved login."""
    import logging
    from uuid import uuid4

    import httpx
    from fastapi import FastAPI
    from api import host_access as host_api, saved_logins as login_api
    from auth_fixtures import OWNER_SESSION_TOKEN, OWNER_USER
    from host_access import browser_control
    from host_access.browser_sessions import BrowserSessionOwner
    from host_access.processes import PROCESS_OWNER
    from infra import config, key_store_values
    from infra.database import get_db

    caplog.set_level(logging.DEBUG)
    inherited_roots = [Path(config.STATE_ROOT), Path(config.WORKSPACE)]
    root = tmp_path / "state"
    workspace = tmp_path / "workspace"
    logs = Path(os.environ["CORSIA_JOURNEY_LOG_DIR"])
    home = tmp_path / "home"
    for folder in (root, workspace, home):
        folder.mkdir()
    monkeypatch.setattr(config, "STATE_ROOT", root)
    monkeypatch.setattr(config, "WORKSPACE", workspace)
    monkeypatch.setenv("CORSIA_STATE_DIR", str(root))
    monkeypatch.setenv("CORSIA_WORKSPACE", str(workspace))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(home / ".cache"))
    password = secrets.token_hex(16) + "+/"
    password += SENTINEL + "x"
    person_thread = f"journey-person-{uuid4().hex}"
    agent_thread = f"journey-agent-{uuid4().hex}"
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (person_thread, OWNER_USER, "First sign in", "t", "t"))
    db.commit()
    db.close()
    owner = BrowserSessionOwner(namespace="corsia-login-journey", instance_key=uuid4().hex)
    monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: owner)
    monkeypatch.setattr(PROCESS_OWNER, "run_browser", owner.run)
    app = FastAPI()
    app.include_router(login_api.router)
    app.include_router(host_api.router)
    headers = {"Authorization": f"Bearer {OWNER_SESSION_TOKEN}"}
    evidence = JourneyEvidence(Path(os.environ["CORSIA_JOURNEY_EVIDENCE_DIR"]))
    browser_control.pane_connected(person_thread, "pane")
    owner_stopped = False
    try:
        with https_site(tmp_path, password) as (top, origin, cert, attempts):
            trust_for_browser(home, cert)
            # Temporary submit-hang diagnostics; remove before merge.
            await submit_hang_loop(top, origin, password, attempts, evidence, monkeypatch, caplog)
            monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: owner)
            monkeypatch.setattr(PROCESS_OWNER, "run_browser", owner.run)
            attempts.clear()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await person_saves(owner, person_thread, top, origin, password, client, headers, evidence, attempts)

                outputs = await agent_signs_in(owner, agent_thread, isolated_db, top, origin, client, headers, evidence)
                assert attempts == [True, True]
                db = get_db()
                rows = [dict(row) for row in db.execute("SELECT thread_id,site,created_at,result FROM saved_login_fill_audit")]
                messages = [dict(row) for row in db.execute("SELECT role,content,metadata FROM messages WHERE thread_id=?",
                                                             (agent_thread,))]
                db.close()
                assert len(rows) == 1 and rows[0]["thread_id"] == agent_thread and rows[0]["site"] == origin
                assert rows[0]["created_at"] and rows[0]["result"] == "filled"
                assert any(row["role"] == "tool" for row in messages)
                await bounded("browser shutdown", owner.shutdown())
                owner_stopped = True
                variants = (password, urllib.parse.quote_plus(password), json.dumps(password)[1:-1],
                            SENTINEL, urllib.parse.quote_plus(SENTINEL), json.dumps(SENTINEL)[1:-1])
                visible = json.dumps({"outputs": outputs, "messages": messages, "logs": caplog.text,
                                      "records": [repr(record.__dict__) for record in caplog.records]}, ensure_ascii=False)
                if any(value in visible for value in variants):
                    pytest.fail("Password found in agent output, transcript or captured logs", pytrace=False)
                scan_secrets([root, workspace, logs, tmp_path, *inherited_roots],
                             key_store_values.keys_dir() / key_store_values.VALUES_FILE, password)
    finally:
        prior_failure = sys.exc_info()[0] is not None
        evidence.write()
        browser_control.pane_disconnected(person_thread, "pane")
        if not owner_stopped:
            await cleanup_browser(owner, evidence, prior_failure)
