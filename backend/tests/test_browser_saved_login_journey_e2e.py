"""Cross-site saved-login journey on the isolated native-browser runner."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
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
from typing import Awaitable, Callable

import pytest

from host_access import browser_cdp

USERNAME = "person@example.test"
SENTINEL = "éééééééé"  # Files: the whole run (one é's 2 bytes occur by chance in binary). Text: one é, one keystroke.
# What the fixture site sends as its one-time code, and the two pages its code half serves: what the journey's
# signed-in marker reads, and the code page it lands on instead (no password field on it).
CODE = "493817"
SESSION_EXPIRED = "<!doctype html><title>Session expired</title><p>Session expired</p>"
SIGNED_IN = "<!doctype html><title>Signed in</title><p>Signed in</p>"
CODE_PAGE = ('<!doctype html><title>Enter code</title><form method="post" action="/code">'
             '<label>Code <input id="code" name="code" type="text" inputmode="numeric" '
             'autocomplete="one-time-code"></label><br>'
             '<button id="verify" type="submit">Verify</button></form>')


def record_step(message: str) -> None:
    log_dir = os.environ.get("CORSIA_JOURNEY_LOG_DIR")
    if log_dir:
        with (Path(log_dir) / "steps.log").open("a", encoding="utf-8") as log:
            log.write(message + "\n")


# Run 46783793147: slowest step was open at 0.63s; 20s allows ample margin.
async def bounded(step: str, operation, seconds: float = 20):
    started = time.monotonic()
    record_step(f"started: {step}")
    try:
        result = await asyncio.wait_for(operation, timeout=seconds)
    except TimeoutError:
        record_step(f"timed out: {step} ({time.monotonic() - started:.2f}s)")
        pytest.fail(f"Journey timed out: {step}", pytrace=False)
    except AssertionError as exc:
        record_step(f"failed: {step}")
        raise AssertionError(f"Journey step failed: {step}") from exc
    record_step(f"completed: {step} ({time.monotonic() - started:.2f}s)")
    return result


@contextmanager
def https_site(tmp_path: Path, password: str, code: str | None = None, markers: list[str] | None = None):
    """An HTTPS page at 127.0.0.1 with its form on the distinct localhost site.

    With `code`, a correct password sets a challenge cookie and lands on the code page. A matching code and
    cookie sign in, a missing cookie expires the session, and a wrong code with the cookie shows the page again.
    Without code mode, every page is as before.
    """
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
         "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    attempts: list[bool] = []
    challenge = secrets.token_hex(16)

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
            elif self.path == "/code" and code is not None:
                body = CODE_PAGE
            else:
                self.send_error(404)
                return
            self._send(body)

        def do_POST(self):  # noqa: N802
            fields = urllib.parse.parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
            if code is not None and self.path == "/code":
                from http.cookies import SimpleCookie
                cookies = SimpleCookie()
                cookies.load(self.headers.get("Cookie", ""))
                if "challenge" not in cookies or cookies["challenge"].value != challenge:
                    self._send(SESSION_EXPIRED)
                else:
                    self._send(SIGNED_IN if fields.get("code") == [code] else CODE_PAGE)
                return
            password_ok = fields.get("pw") == [password]
            attempts.append(password_ok)
            valid = self.path == "/login" and fields.get("user") == [USERNAME] and password_ok
            if valid and code is not None:
                self._send(CODE_PAGE, challenge_cookie=True)  # Ask for the code before signing in.
                return
            self._send(SIGNED_IN if valid else
                       "<!doctype html><title>Failed</title><p>Sign-in failed</p>")

        def _send(self, body: str, challenge_cookie: bool = False) -> None:
            if markers is not None:
                markers.append({SIGNED_IN: "Signed in", SESSION_EXPIRED: "Session expired",
                                CODE_PAGE: "Enter code"}.get(body, "none"))
            payload = body.encode()
            self.send_response(200)
            if challenge_cookie:
                self.send_header("Set-Cookie", f"challenge={challenge}; Path=/; Secure; SameSite=None")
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
        thread.join(timeout=5)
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
                result = subprocess.run(
                    ["ffmpeg", "-loglevel", "error", "-framerate", "1", "-i", str(self.folder / "%02d.png"),
                     "-pix_fmt", "yuv420p", str(self.folder / "journey.mp4")], check=False,
                )
                video = "video: made" if result.returncode == 0 else f"video: not made (ffmpeg exit {result.returncode})"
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


def test_https_fixture_code_page_asks_for_the_code_that_site_sent(tmp_path):
    """With a code, a correct password lands on the code page; its right code signs in and a wrong one does not."""
    password = secrets.token_hex(16)
    with https_site(tmp_path, password, code=CODE) as (top, frame, cert, attempts):
        context = ssl.create_default_context(cafile=str(cert))
        body = urllib.parse.urlencode({"user": USERNAME, "pw": password}).encode()
        request = urllib.request.Request(f"{frame}/login", data=body)
        with urllib.request.urlopen(request, context=context, timeout=5) as response:  # nosec B310 - loopback fixture
            page = response.read()
            cookie = response.headers["Set-Cookie"].split(";", 1)[0]
        assert b'type="password"' not in page and b'autocomplete="one-time-code"' in page
        wrong = urllib.request.Request(f"{frame}/code", data=urllib.parse.urlencode({"code": "000000"}).encode(),
                                       headers={"Cookie": cookie})
        with urllib.request.urlopen(wrong, context=context, timeout=5) as response:  # nosec B310
            assert b'autocomplete="one-time-code"' in response.read()
        right = urllib.request.Request(f"{frame}/code", data=urllib.parse.urlencode({"code": CODE}).encode())
        with urllib.request.urlopen(right, context=context, timeout=5) as response:  # nosec B310
            assert b"Session expired" in response.read()
        right.add_header("Cookie", cookie)
        with urllib.request.urlopen(right, context=context, timeout=5) as response:  # nosec B310
            assert b"Signed in" in response.read()
        assert attempts == [True]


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
        subprocess.run(["certutil", "-N", "-d", db, "--empty-password"], check=True, capture_output=True)
        subprocess.run(["certutil", "-A", "-d", db, "-n", "journey fixture", "-t", "C,,", "-i", str(cert)],
                       check=True, capture_output=True)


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


async def frame_asks_for_code(endpoint: str, origin: str) -> bool | None:
    """Whether the frame shows the site's one-time-code page, read the way frame_signed_in reads Signed in."""
    from tests.test_browser_login_frames_real import _frame_eval

    try:
        return True if await _frame_eval(endpoint, origin, "!!document.getElementById('code')") else None
    except (AssertionError, OSError, KeyError):
        return None


def snapshot_ref(snapshot: str, role: str, label: str) -> str:
    """The @ref of one element in an agent snapshot, named by its role and accessible name.

    Page content never reaches the failure text: a saved login's password can show in a snapshot's field values,
    so a snapshot that doesn't name the element exactly once fails with counts alone.
    """
    found = [ref for line in snapshot.splitlines() if role in line and label in line
             for ref in re.findall(r"\[ref=(e\d+)\]", line)]
    if len(found) != 1:
        pytest.fail(f"The snapshot showed {len(found)} {role} named '{label}', so its ref is not clear",
                    pytrace=False)
    return f"@{found[0]}"


def no_refusal(label: str, output: str) -> str:
    """One agent browser call's output, checked to be neither an error nor a page refusal."""
    from host_access import browser_control

    assert not output.startswith("Error"), f"The {label} call came back as an error"
    for name, refusal in (("a password page", browser_control.PASSWORD_PAGE_NO_STEP),
                          ("a password read", browser_control.PASSWORD_READ_REFUSED),
                          ("a saved fill", browser_control.SAVED_FILL_REFUSED),
                          ("a filled field", browser_control.FILLED_FIELD_REFUSED),
                          ("a person step", browser_control.PERSON_STEP)):
        assert refusal not in output, f"The {label} call was refused as {name}"
    return output


def code_call_stored(messages: list[dict]) -> bool:
    """Whether the agent's own stored browser_fill call carries the code it typed."""
    for row in messages:
        metadata = row["metadata"]
        if not isinstance(metadata, str) or CODE not in metadata or "browser_fill" not in metadata:
            continue
        for call in json.loads(metadata).get("llm_tool_calls", []):
            function = call.get("function") or {}
            if function.get("name") == "browser_fill" and CODE in function.get("arguments", ""):
                return True
    return False


async def person_saves(owner, thread, top, origin, password, client, headers, evidence, attempts,
                       sign_in_result: Callable[[str, str], Awaitable[bool | None]] = frame_signed_in):
    from host_access import browser_login_capture, browser_steps
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_capture_e2e import Person, _open_sign_in
    from tests.test_browser_login_frames_real import _frame_eval, _ready

    endpoint = await bounded("open person browser", _open_sign_in(owner, thread, top))
    await bounded("person sign-in frame ready", _until(lambda: _ready(endpoint, origin)))
    await bounded("capture sign-in frame", evidence.frame(endpoint, "Cross-site sign-in form before the person's input"))
    person = Person(owner, thread, endpoint)
    await bounded("focus username", person_click_frame(person, endpoint, origin, "#user"))
    await bounded("type username", person.type(USERNAME))
    await bounded("focus password", person_click_frame(person, endpoint, origin, "#pw"))
    await bounded("type password", person.type(password))
    username_ok = await bounded("username value", _frame_eval(endpoint, origin, "document.querySelector('#user').value")) == USERNAME
    password_ok = await bounded("password value", _frame_eval(endpoint, origin, "document.querySelector('#pw').value")) == password
    assert username_ok and password_ok, "Sign-in field values differ"
    await bounded("capture entered credentials", evidence.frame(endpoint, "Person entered a username and a masked password"))
    await bounded("submit sign-in", person.enter())

    async def submitted():
        return True if attempts else None

    await bounded("person sign-in submission", _until(submitted))
    if not attempts[-1]:
        pytest.fail("sign-in rejected: typed password differs", pytrace=False)
    await bounded("person sign-in result", _until(lambda: sign_in_result(endpoint, origin)))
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
    saved = await bounded("save login", client.post("/api/saved-logins/offer/save", json={"thread_id": thread, "offer_id": offer.json()["offer"]["offer_id"]}, headers=headers))
    assert saved.status_code == 200 and saved.json() == {"saved": True}
    listing = await bounded("list saved logins", client.get("/api/saved-logins", headers=headers))
    assert listing.status_code == 200
    logins = listing.json()["logins"]
    assert len(logins) == 1 and logins[0]["site"] == origin and logins[0]["username"] == USERNAME
    assert "password" not in logins[0] and "value" not in logins[0]
    await bounded("capture saved login", evidence.frame(endpoint, "Save accepted and the logins list returned site and username"))


async def agent_signs_in(owner, thread, db_path, top, origin, client, headers, evidence):
    """An agent approved before it opens the sign-in page is pointed to the fill, and the person gets no step.

    The approval comes first: a page opened without one is the person's step already, and stays theirs.
    """
    from auth_fixtures import OWNER_USER
    from host_access import browser_control, browser_step_lifecycle
    from host_access.decision_capability import INTERACTIVE_UI_HEADER, USER_DECISION_HEADER
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_capture_e2e import page_value
    from tests.test_browser_login_frames_real import _ready
    from tools.browser import BrowserOpenTool
    from tools.browser_actions import BrowserFillTool, BrowserSnapshotTool
    from tools.registry import ToolRegistry

    identity = seed_scripted_turn(db_path, thread, OWNER_USER)
    registry = ToolRegistry()
    registry.register(BrowserOpenTool())
    registry.register(BrowserFillTool())
    registry.register(BrowserSnapshotTool())
    login = {"site": origin, "username": USERNAME}
    outputs = [await bounded("agent requests fill", scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 1))]
    if origin not in outputs[-1] or USERNAME not in outputs[-1]:
        pytest.fail("The fill request did not identify its site and username", pytrace=False)
    pending = await bounded("read fill request", client.get("/api/host-access/leases", params={"root_thread_id": thread},
                               headers={**headers, INTERACTIVE_UI_HEADER: "1"}))
    assert pending.status_code == 200
    fills = [row for row in pending.json()["leases"] if row["kind"] == "fill"]
    assert len(fills) == 1 and fills[0]["state"] == "awaiting_user"
    request = fills[0]
    assert request["site"] == origin and request["username"] == USERNAME
    approved = await bounded("approve fill", client.post(f'/api/host-access/leases/fills/{request["id"]}/approve',
                                 json={"revision": request["revision"], "application_hash": request["application_hash"],
                                       "duration_seconds": 600},
                                 headers={**headers, USER_DECISION_HEADER: request["decision_capability"]}))
    assert approved.status_code == 200
    outputs.append(await bounded("agent opens browser", scripted_call(registry, thread, identity, "browser_open", {"url": top}, 2)))
    endpoint = await bounded("get agent page", owner.page_endpoint(thread))
    await bounded("agent sign-in frame ready", _until(lambda: _ready(endpoint, origin)))
    await bounded("capture agent sign-in", evidence.frame(endpoint, "Fresh agent, approved already, opened the cross-site sign-in page"))
    # Approved, the sign-in page is the agent's to fill: listing tabs or looking at it first names the login and
    # asks the person for nothing.
    for number, (label, look) in enumerate((("tab list", {"list_tabs": True}), ("snapshot", {})), 3):
        outputs.append(await bounded(f"agent {label} before filling",
                                     scripted_call(registry, thread, identity, "browser_snapshot", look, number)))
        if browser_control.PASSWORD_SAVED_LOGIN.format(site=origin, username=USERNAME) not in outputs[-1]:
            # Name the fixed refusal that came back, never the output itself: a snapshot can show a field's value.
            fixed = ("PASSWORD_PAGE", "PASSWORD_PAGE_NO_STEP", "PASSWORD_PAGE_UNRECORDED", "PAGE_CHECK_REFUSED")
            came = [name for name in fixed if getattr(browser_control, name) in outputs[-1]] or "no fixed refusal"
            pytest.fail(f"The {label} on an approved login's page did not name the fill; it gave {came}", pytrace=False)
        assert not browser_step_lifecycle.has_step(thread)
    outputs.append(await bounded("agent fills login", scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 5)))
    await bounded("agent sign-in result", _until(lambda: frame_signed_in(endpoint, origin)))
    assert await bounded("check top frame", page_value(endpoint, "document.querySelector('#top-field').value")) == ""
    await bounded("capture filled sign-in", evidence.frame(endpoint, "Approved fill submitted the frame and it shows Signed in"))
    assert not browser_step_lifecycle.has_step(thread)
    return outputs


async def agent_fills_the_code(owner, thread, db_path, top, origin, client, headers, evidence,
                               *, approval_ends=False, markers=None):
    """A fresh agent signs in with the saved login, then reads the code that site sent and fills it itself."""
    from auth_fixtures import OWNER_USER
    from host_access.decision_capability import INTERACTIVE_UI_HEADER, USER_DECISION_HEADER
    from infra.saved_login_results import FILLED
    from tests.test_browser_frame_password_real import _until
    from tests.test_browser_login_frames_real import _ready
    from tools.browser import BrowserOpenTool
    from tools.browser_actions import BrowserClickTool, BrowserFillTool, BrowserSnapshotTool
    from tools.registry import ToolRegistry

    identity = seed_scripted_turn(db_path, thread, OWNER_USER)
    registry = ToolRegistry()
    registry.register(BrowserOpenTool())
    registry.register(BrowserFillTool())
    registry.register(BrowserSnapshotTool())
    registry.register(BrowserClickTool())
    outputs = [no_refusal("open", await bounded("agent opens browser",
               scripted_call(registry, thread, identity, "browser_open", {"url": top}, 1)))]
    endpoint = await bounded("get agent page", owner.page_endpoint(thread))
    await bounded("agent sign-in frame ready", _until(lambda: _ready(endpoint, origin)))
    await bounded("capture agent sign-in", evidence.frame(endpoint, "Fresh agent opened the cross-site sign-in page"))
    login = {"site": origin, "username": USERNAME}
    outputs.append(no_refusal("fill request", await bounded("agent requests fill",
                   scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 2))))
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
    signed_in = await bounded("agent fills login",
                              scripted_call(registry, thread, identity, "browser_fill", {"saved_login": login}, 3))
    # The site asks for the code it just sent, so the fill's own line reports a sign-in while the page is not there.
    assert FILLED.format(site=origin, username=USERNAME) in signed_in, "The saved fill did not report a sign-in"
    outputs.append(no_refusal("saved fill", signed_in))
    await bounded("code page shows", _until(lambda: frame_asks_for_code(endpoint, origin)))
    await bounded("capture code page", evidence.frame(
        endpoint, "The approved fill signed in, and the site asks for the code it sent"))
    snapshot = await bounded("agent reads the code page",
                             scripted_call(registry, thread, identity, "browser_snapshot", {}, 4))
    outputs.append(no_refusal("snapshot", snapshot))
    field = snapshot_ref(snapshot, "textbox", "Code")
    button = snapshot_ref(snapshot, "button", "Verify")
    if approval_ends:
        outcome = await after_approval_ends(owner, thread, registry, identity, client, headers, request["id"],
                                            origin, field, button, evidence, markers)
        return outputs, outcome
    outputs.append(no_refusal("code fill", await bounded("agent fills the code",
                   scripted_call(registry, thread, identity, "browser_fill", {"selector": field, "text": CODE}, 5))))
    outputs.append(no_refusal("submit", await bounded("agent sends the code",
                   scripted_call(registry, thread, identity, "browser_click", {"selector": button}, 6))))
    await bounded("agent sign-in after the code", _until(lambda: frame_signed_in(endpoint, origin)))
    await bounded("capture signed in after the code", evidence.frame(
        endpoint, "The code the site sent was filled, and the page shows Signed in"))
    return outputs, None


async def after_approval_ends(owner, thread, registry, identity, client, headers, approval_id,
                              origin, field, button, evidence, markers):
    """Observe stale refs after the grant's site clear has completed."""
    from auth_fixtures import OWNER_USER
    from host_access import (browser_grant_cleanup, browser_grant_effects, browser_grant_records,
                             browser_session_commands)
    from host_access.browser_domain import url_domain
    from host_access.decision_capability import INTERACTIVE_UI_HEADER, USER_DECISION_HEADER
    from tests.test_browser_frame_password_real import _until

    leases = await bounded("read active approval", client.get(
        "/api/host-access/leases", params={"root_thread_id": thread},
        headers={**headers, INTERACTIVE_UI_HEADER: "1"}))
    assert leases.status_code == 200
    approval = next(row for row in leases.json()["leases"] if row["id"] == approval_id)
    profile = browser_grant_effects.owner_profile(OWNER_USER)
    domain = url_domain(origin)
    # The clear's own outcome (cleared, deferred, clear_failed, superseded, browser_closed), as the product emits it.
    # A clear that finds no running saved-profile browser reports deferred and keeps the record PENDING for that
    # profile's next launch, so the clear has ended when it reports an outcome with the fence lowered.
    clear_outcomes: list[str] = []
    emit = browser_grant_cleanup.emit_product_event

    def recorded_emit(name, action, properties=None, **kwargs):
        if name == "browser_signout" and action == "site_clear" and properties:
            clear_outcomes.append(str(properties.get("outcome")))
        return emit(name, action, properties=properties, **kwargs)

    async def cleared():
        if browser_grant_records.fenced(profile) or not clear_outcomes:
            return None
        return clear_outcomes[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(browser_grant_cleanup, "emit_product_event", recorded_emit)
        revoked = await bounded("revoke approval", client.post(
            f"/api/host-access/leases/fills/{approval_id}/revoke",
            json={"revision": approval["revision"], "application_hash": approval["application_hash"]},
            headers={**headers, USER_DECISION_HEADER: approval["decision_capability"]}))
        assert revoked.status_code == 200
        try:
            outcome = await bounded("grant site clear", _until(cleared))
        except BaseException:
            pending = await asyncio.to_thread(browser_grant_records.pending, profile)
            holders = [(runtime.record.thread_id == thread, runtime.record.profile == profile)
                       for runtime in owner._sessions.values()]
            record_step(f"site clear state: outcomes={clear_outcomes} fenced={browser_grant_records.fenced(profile)} "
                        f"pending={domain in pending} holders(agent, saved profile)={holders}")
            raise
    record_step(f"site clear outcomes: {clear_outcomes}")
    assert outcome in ("cleared", "deferred"), f"The site clear ended {clear_outcomes}"
    # The agent is not told (Ubuntu run 50207621884): the snapshot still shows the code field under the same refs,
    # and the fill and click answer as usual. The caller asserts the site side: no cookies and no sign-in.
    steps = []
    for number, name, args in ((5, "browser_snapshot", {}),
                               (6, "browser_fill", {"selector": field, "text": CODE}),
                               (7, "browser_click", {"selector": button})):
        output = await bounded(f"after revoke {name}", scripted_call(registry, thread, identity, name, args, number))
        browser_endpoint = await bounded("browser endpoint after step",
                                         browser_session_commands.browser_endpoint(owner, thread))
        async with browser_cdp.CdpClient(browser_endpoint) as cdp:
            targets = (await cdp.call("Target.getTargets"))["targetInfos"]
            cookies = (await cdp.call("Storage.getCookies"))["cookies"]
        pages = [{"url": row.get("url", ""), "title": row.get("title", "")}
                 for row in targets if row.get("type") == "page"]
        site_cookies = [row for row in cookies if row.get("domain", "").lstrip(".") == "localhost"]
        page_targets = await bounded("page targets after step", asyncio.to_thread(browser_cdp.page_targets, browser_endpoint))
        # The active target may have been closed by the clear; capture a surviving page without switching tabs.
        page = page_targets[0]["webSocketDebuggerUrl"]
        await bounded("capture after revoke step", evidence.frame(page, f"After {name} following approval end"))
        steps.append({"tool": name, "output": output, "pages": pages, "site_cookie_count": len(site_cookies),
                      "marker": markers[-1] if markers else "none"})
    return steps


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
                key = SENTINEL[0]  # Person.type sends one key event per character, so a per-key log holds one é.
                variants = (password, urllib.parse.quote_plus(password), json.dumps(password)[1:-1],
                            key, urllib.parse.quote_plus(key), json.dumps(key)[1:-1])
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


async def code_page_journey(isolated_db, tmp_path, monkeypatch, caplog, *, approval_ends=False):
    """The same journey where the site asks for a code after the password: the agent fills the code it was sent."""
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
    person_thread = f"code-journey-person-{uuid4().hex}"
    agent_thread = f"code-journey-agent-{uuid4().hex}"
    db = get_db()
    db.execute("INSERT INTO threads (id,user_id,title,created_at,updated_at) VALUES (?,?,?,?,?)",
               (person_thread, OWNER_USER, "First sign in", "t", "t"))
    db.commit()
    db.close()
    owner = BrowserSessionOwner(namespace="corsia-code-journey", instance_key=uuid4().hex)
    monkeypatch.setattr(PROCESS_OWNER, "browser_sessions", lambda: owner)
    monkeypatch.setattr(PROCESS_OWNER, "run_browser", owner.run)
    app = FastAPI()
    app.include_router(login_api.router)
    app.include_router(host_api.router)
    headers = {"Authorization": f"Bearer {OWNER_SESSION_TOKEN}"}
    # A folder of its own inside the journey's evidence, so both journeys' frames reach one artifact.
    evidence = JourneyEvidence(Path(os.environ["CORSIA_JOURNEY_EVIDENCE_DIR"]) /
                               ("approval-ended" if approval_ends else "code-after-sign-in"))
    if approval_ends:
        # The test ASGI app has no lifespan to capture the application event loop.
        from infra import app_loop
        monkeypatch.setattr(app_loop, "_LOOP", asyncio.get_running_loop())
    browser_control.pane_connected(person_thread, "pane")
    owner_stopped = False
    try:
        markers = []
        with https_site(tmp_path, password, code=CODE, markers=markers) as (top, origin, cert, attempts):
            trust_for_browser(home, cert)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await person_saves(owner, person_thread, top, origin, password, client, headers, evidence,
                                   attempts, sign_in_result=frame_asks_for_code)

                outputs, outcome = await agent_fills_the_code(owner, agent_thread, isolated_db, top, origin, client,
                                                              headers, evidence, approval_ends=approval_ends,
                                                              markers=markers)
                # The person's sign-in and the agent's saved fill; the code's own POST is not a password one.
                assert attempts == [True, True]
                db = get_db()
                rows = [dict(row) for row in db.execute("SELECT thread_id,site,created_at,result FROM saved_login_fill_audit")]
                messages = [dict(row) for row in db.execute("SELECT role,content,metadata FROM messages WHERE thread_id=?",
                                                             (agent_thread,))]
                db.close()
                # One fill's history row: the saved login. Filling the code is the agent's own command.
                assert len(rows) == 1 and rows[0]["thread_id"] == agent_thread and rows[0]["site"] == origin
                assert rows[0]["created_at"] and rows[0]["result"] == "filled"
                assert any(row["role"] == "tool" for row in messages)
                if not approval_ends:
                    assert code_call_stored(messages), "The code the agent filled is not in its stored browser_fill call"
                await bounded("browser shutdown", owner.shutdown())
                owner_stopped = True
                key = SENTINEL[0]  # Person.type sends one key event per character, so a per-key log holds one é.
                variants = (password, urllib.parse.quote_plus(password), json.dumps(password)[1:-1],
                            key, urllib.parse.quote_plus(key), json.dumps(key)[1:-1])
                visible = json.dumps({"outputs": outputs, "outcome": outcome, "messages": messages, "logs": caplog.text,
                                      "records": [repr(record.__dict__) for record in caplog.records]}, ensure_ascii=False)
                if any(value in visible for value in variants):
                    pytest.fail("Password found in agent output, transcript or captured logs", pytrace=False)
                if approval_ends:
                    outcome_path = evidence.folder / "outcome.json"
                    outcome_path.write_text(json.dumps({"steps": outcome}, indent=2), encoding="utf-8")
                    recorded = json.loads(outcome_path.read_text(encoding="utf-8"))
                    assert len(recorded["steps"]) == 3 and all(
                        set(row) == {"tool", "output", "pages", "site_cookie_count", "marker"}
                        for row in recorded["steps"])
                scan_secrets([root, workspace, logs, tmp_path, *inherited_roots],
                             key_store_values.keys_dir() / key_store_values.VALUES_FILE, password)
                if approval_ends:
                    if "Signed in" in markers or any(
                            page["title"] == "Signed in" for row in outcome for page in row["pages"]):
                        pytest.fail("The agent reached Signed in after the approval ended", pytrace=False)
                    # At every stale-ref step the site's cookies, the code page's challenge included, are gone.
                    if any(row["site_cookie_count"] != 0 for row in outcome):
                        pytest.fail("The site's cookies survived the approval's end", pytrace=False)
    finally:
        prior_failure = sys.exc_info()[0] is not None
        evidence.write()
        browser_control.pane_disconnected(person_thread, "pane")
        if not owner_stopped:
            await cleanup_browser(owner, evidence, prior_failure)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("CORSIA_BROWSER_E2E") != "1", reason="requires isolated native browser runner")
async def test_saved_login_code_page_journey(isolated_db, tmp_path, monkeypatch, caplog):
    await code_page_journey(isolated_db, tmp_path, monkeypatch, caplog)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("CORSIA_BROWSER_E2E") != "1", reason="requires isolated native browser runner")
async def test_saved_login_code_after_approval_ends(isolated_db, tmp_path, monkeypatch, caplog):
    await code_page_journey(isolated_db, tmp_path, monkeypatch, caplog, approval_ends=True)
