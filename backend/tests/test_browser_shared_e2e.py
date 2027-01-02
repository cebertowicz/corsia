"""Real agent-browser proof for shared page-context actions.

Run this host-only integration test through the isolated CORSIA test environment:
CORSIA_BROWSER_E2E=1 ... python -m pytest backend/tests/test_browser_shared_e2e.py -m integration
"""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import contextmanager
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import signal
import statistics
from threading import Thread
import tempfile
import time

from uuid import uuid4

import pytest
import websockets

from host_access import (
    browser_cdp, browser_cdp_frames, browser_control, browser_dom_frames, browser_dom_write, browser_pane_state, browser_screencast,
    browser_session_commands, browser_steps,
    browser_step_lifecycle as lifecycle,
)
from tools import browser_runtime, browser_run_steps
from host_access.browser_session_state import BrowserSessionError
from host_access.browser_sessions import BrowserSessionOwner


PLAIN = """<!doctype html><title>Plain fixture</title>
<input id=user value=person><input id=agent><button id=agent-button>Do it</button><output id=result></output><output id=frame></output>
<script>
let pointer = null, clicks = 0;
document.addEventListener('pointermove', event => { pointer = [event.clientX, event.clientY]; document.querySelector('#frame').textContent = pointer.join(','); });
document.querySelector('#agent-button').addEventListener('click', () => { clicks++; document.querySelector('#result').textContent = String(clicks); });
</script>"""

KEYBOARD = """<!doctype html><title>Keyboard fixture</title>
<input id=field value=old>"""

FORM = """<!doctype html><title>Form fixture</title>
<form><input id=field value=old><output id=result></output></form>
<script>
const field = document.querySelector('#field');
document.querySelector('form').addEventListener('submit', event => { event.preventDefault(); document.querySelector('#result').textContent = field.value; });
</script>"""

# This deliberately loads the real React UMD distribution: the controlled input exercises React's
# value-setter/event path rather than a lookalike implementation.
REACT = """<!doctype html><title>React fixture</title>
<script src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
<script src="https://unpkg.com/react-dom@18/umd/react-dom.production.min.js"></script>
<div id=root></div><output id=frame></output>
<script>
let pointer = null;
document.addEventListener('pointermove', event => { pointer = [event.clientX, event.clientY]; document.querySelector('#frame').textContent = pointer.join(','); });
window.addEventListener('load', () => {
  const h = React.createElement;
  function Fixture() {
    const [value, setValue] = React.useState(''); const [clicks, setClicks] = React.useState(0);
    return h(React.Fragment, null,
      h('input', {id: 'user', defaultValue: 'person'}),
      h('input', {id: 'agent', value, onChange: event => setValue(event.target.value)}),
      h('button', {id: 'agent-button', onClick: () => setClicks(clicks + 1)}, 'Do it'),
      h('output', {id: 'result'}, value + ':' + clicks));
  }
  ReactDOM.createRoot(document.querySelector('#root')).render(h(Fixture));
});
</script>"""


# Page-context writes: a dropdown, an SVG target, a rich-text editor, a covered button, one far below
# the fold and one a sticky header can sit over, beside the person's own field.
WRITES = """<!doctype html><title>Writes fixture</title>
<header style="position:sticky;top:0;height:80px;z-index:1;background:#eee">Header</header>
<input id=user value=person>
<select id=choice><option value=a>Ay</option><option value=b>Bee</option></select>
<svg width=60 height=40><rect id=shape width=60 height=40 fill=teal></rect></svg>
<div id=rich contenteditable>rich</div>
<div style="position:relative"><button id=covered>Under</button><div style="position:absolute;inset:0;background:white"></div></div>
<div style="height:600px"></div><button id=sticky>Under the header</button>
<div style="height:3000px"></div><button id=far>Far</button>
<script>
window.clicks = {shape: 0, far: 0, covered: 0, sticky: 0};
for (const id of Object.keys(window.clicks)) document.getElementById(id).addEventListener('click', () => { window.clicks[id]++; });
</script>"""

# A link inside a frame, 40px from the frame's left and 30px from its top; the page above it holds other
# elements at the same distance from the page's corner, which is where a frame-relative box wrongly lands.
FRAME_LINK = """<!doctype html><title>Frame inner</title><body style="margin:0">
<a id=go href="#" style="position:absolute;left:40px;top:30px;display:block;width:100px;height:20px">Go</a>
<script>
window.clicks = 0;
document.querySelector('#go').addEventListener('click', event => { event.preventDefault(); window.clicks++; });
</script>"""
# The same link under a white sheet that fills the frame.
FRAME_COVERED = FRAME_LINK + '<div style="position:fixed;inset:0;background:white"></div>'
FRAME_OUTER = """<!doctype html><title>Frame outer</title><body style="margin:8px">
<div style="height:60px">top</div>
<iframe src="__FRAME__" style="width:600px;height:240px;border:0"></iframe>"""
# Two frames laid out alike, side by side; the second one's link is under the sheet that fills that frame.
FRAME_TWINS = """<!doctype html><title>Frame twins</title><body style="margin:8px">
<div style="height:60px">top</div>
<iframe src="/frame-link.html" style="width:300px;height:120px;border:0"></iframe>
<iframe src="/frame-covered.html" style="width:300px;height:120px;border:0"></iframe>"""
# Two embeds laid out alike, the second below the fold, as repeated video players or payment widgets are.
FRAME_TWINS_OFF_SCREEN = """<!doctype html><title>Frame twins off screen</title><body style="margin:8px">
<div style="height:60px">top</div>
<iframe src="__FRAME__" style="width:300px;height:120px;border:0;display:block"></iframe>
<div style="height:3000px">spacer</div>
<iframe src="__FRAME__" style="width:300px;height:120px;border:0;display:block"></iframe>"""
# Two embeds laid out alike, both in view, the second only 20px tall: its link sits below its own fold.
FRAME_TWINS_SCROLLED = """<!doctype html><title>Frame twins scrolled</title><body style="margin:8px">
<div style="height:60px">top</div>
<iframe src="/frame-link.html" style="width:300px;height:120px;border:0;display:block"></iframe>
<iframe src="/frame-link.html" style="width:300px;height:20px;border:0;display:block"></iframe>"""
# The same embed twice: once in the page, and once inside a cross-site wrapper at its corner, as embed wrappers
# and ad slots nest it. __WRAP__ is the wrapper's address.
FRAME_NESTED = """<!doctype html><title>Frame nested</title><body style="margin:8px">
<div style="height:60px">top</div>
<iframe src="/frame-link.html" style="width:300px;height:120px;border:0;display:block"></iframe>
<iframe src="__WRAP__" style="width:300px;height:120px;border:0;display:block"></iframe>"""
FRAME_WRAP = """<!doctype html><title>Frame wrapper</title><body style="margin:0">
<iframe src="__FRAME__" style="width:300px;height:120px;border:0;display:block"></iframe>"""
# Controls under a full-page layer that lets clicks through (pointer-events: none), as toast and
# overlay containers do, and one control under a layer that really covers it.
LAYER = """<!doctype html><title>Layer fixture</title>
<nav><button id=nav>Menu</button></nav>
<main><a id=card href="#card">Open the card</a></main>
<div style="position:relative"><button id=blocked>Blocked</button><div style="position:absolute;inset:0;background:white"></div></div>
<div style="position:fixed;inset:0;z-index:10;pointer-events:none"></div>
<script>
window.clicks = {nav: 0, card: 0, blocked: 0};
for (const id of Object.keys(window.clicks)) document.getElementById(id).addEventListener('click', event => {
  event.preventDefault(); window.clicks[id]++; });
</script>"""

# A popup sign-in, as "Sign in with ..." buttons open one; the popup closes itself once the sign-in finishes.
POPUP = """<!doctype html><title>Popup fixture</title>
<button id=open onclick="window.open('/popup-target.html', 'signin', 'width=400,height=400')">Sign in</button>"""

# Password fields the probe must find without reading the whole DOM: in a same-origin frame, in open
# and closed shadow roots, and named only by autocomplete, on a page whose DOM is over 1 MiB.
PROBE = """<!doctype html><title>Probe fixture</title>
<div id=bulk></div>
<iframe id=frame srcdoc="<input type=password id=inframe>"></iframe>
<div id=open-host></div><div id=closed-host></div>
<input id=auto autocomplete="username current-password">
<input type=password id=hidden style="display:none">
<script>
document.querySelector('#bulk').textContent = 'x'.repeat(1200000);
document.querySelector('#open-host').attachShadow({mode: 'open'}).innerHTML = '<input type=password id=inopen>';
document.querySelector('#closed-host').attachShadow({mode: 'closed'}).innerHTML = '<input type=password id=inclosed>';
</script>"""

# A one-document sign-in: submitting hides the password field and shows a code field.
SIGN_IN = """<!doctype html><title>Sign in</title>
<input id=user value=person><input type=password id=pw value=hunter2><input id=code value=123456 hidden>"""
# A sign-in page with an empty password field, for the person to type into.
EMPTY_SIGN_IN = """<!doctype html><title>Sign in</title>
<input id=user><input type=password id=pw>"""
# A sign-in held only in a session cookie (no expiry), as many sites keep one.
SESSION_SIGN_IN = """<!doctype html><title>Signed in</title><script>
document.cookie = location.pathname.slice(1, -5) + '=1; path=/'; document.title = document.cookie;
</script>"""
COOKIES = """<!doctype html><title>Cookies</title><script>document.title = document.cookie || 'none';</script>"""
KEEP = """<!doctype html><title>Kept</title><script>localStorage.setItem('kept', '1');</script>"""
STORAGE = """<!doctype html><title>Storage</title><script>document.title = 'kept=' + localStorage.getItem('kept');</script>"""

# A form submitted on Enter, whose choice and typed text land in the title (a saved sign-in cannot read page text).
CHOICE_FORM = """<!doctype html><title>Choice form</title>
<form><select id=choice><option value=a>Ay</option><option value=b>Bee</option></select><input id=q value=x>
<div id=hover>Over</div><div style="height:3000px"></div></form>
<script>
document.querySelector('form').addEventListener('submit', event => {
  event.preventDefault(); document.title = 'sent:' + document.querySelector('#choice').value + ':' + document.querySelector('#q').value;
});
document.querySelector('#hover').addEventListener('mouseover', () => { window.hovered = true; });
</script>"""

# A dropdown and a button under a white overlay, and an option label that must not reach an agent.
COVERED = """<!doctype html><title>Covered fixture</title>
<div style="position:relative"><select id=cs><option value=x>Secret option label</option></select>
<button id=cb>Secret button text</button><div style="position:absolute;inset:0;background:white"></div></div>"""


# Fields a hit test has trouble with: a dropdown far down a page that scrolls smoothly, one under a cover beside a text field
# under one, and one under a cover of exactly its own size.
HARD_FILLS = """<!doctype html><title>Hard fills fixture</title><style>html{scroll-behavior:smooth}.c{position:absolute;inset:0;background:white}</style>
<div style="position:relative"><select id=under><option value=a>Ay</option><option value=b>Bee</option></select><input id=text value=old><div class=c></div></div>
<div style="position:relative;display:inline-block"><select id=same aria-label=Same><option value=a>Ay</option><option value=b>Bee</option></select><div class=c></div></div>
<div style="height:4000px"></div><select id=far><option value=a>Ay</option><option value=b>Bee</option></select><div style="height:2000px"></div>"""


@contextmanager
def fixture_server():
    pages = {"/plain.html": PLAIN.encode(), "/keyboard.html": KEYBOARD.encode(), "/form.html": FORM.encode(), "/react.html": REACT.encode(),
             "/writes.html": WRITES.encode(), "/probe.html": PROBE.encode(), "/sign-in.html": SIGN_IN.encode(),
             "/holder.html": SESSION_SIGN_IN.encode(), "/copy.html": SESSION_SIGN_IN.encode(), "/cookies.html": COOKIES.encode(),
             "/choice.html": CHOICE_FORM.encode(), "/covered.html": COVERED.encode(), "/hard-fills.html": HARD_FILLS.encode(),
             "/frame-link.html": FRAME_LINK.encode(), "/frame-covered.html": FRAME_COVERED.encode(),
             "/frame-twins.html": FRAME_TWINS.encode(), "/frame-twins-scrolled.html": FRAME_TWINS_SCROLLED.encode(),
             "/popup.html": POPUP.encode(), "/popup-target.html": b"<!doctype html><title>Popup target</title>",
             "/layer.html": LAYER.encode(), "/keep.html": KEEP.encode(), "/storage.html": STORAGE.encode(),
             "/empty-sign-in.html": EMPTY_SIGN_IN.encode()}
    frame_pages = {"/frame-same.html": "same", "/frame-cross.html": "cross", "/frame-covered-outer.html": "covered",
                   "/frame-twins-off-same.html": "same", "/frame-twins-off-cross.html": "cross"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            if self.path == "/no-content":
                # A reply with no page in it: the browser stays on the page it was showing.
                self.send_response(204)
                self.end_headers()
                return
            body = pages.get(self.path)
            port = self.server.server_port
            if self.path in ("/frame-nested-same.html", "/frame-nested-cross.html"):
                # The wrapper is on another site (localhost); its own frame is on the wrapper's site, in the
                # wrapper's process, or back on the page's site, in a process of its own.
                inner = "same" if self.path.endswith("-same.html") else "cross"
                body = FRAME_NESTED.replace("__WRAP__", f"http://localhost:{port}/frame-wrap-{inner}.html").encode()
            elif self.path in ("/frame-wrap-same.html", "/frame-wrap-cross.html"):
                inner = "/frame-link.html" if self.path.endswith("-same.html") else f"http://127.0.0.1:{port}/frame-link.html"
                body = FRAME_WRAP.replace("__FRAME__", inner).encode()
            if body is None and self.path in frame_pages:
                # localhost is another site than 127.0.0.1, so Chrome runs that frame in its own process.
                frame = {"same": "/frame-link.html", "covered": "/frame-covered.html",
                         "cross": f"http://localhost:{self.server.server_port}/frame-link.html"}[frame_pages[self.path]]
                outer = FRAME_TWINS_OFF_SCREEN if self.path.startswith("/frame-twins-off-") else FRAME_OUTER
                body = outer.replace("__FRAME__", frame).encode()
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_scripted_steps_guard_a_mock_password_page(tmp_path, monkeypatch):
    """The runner reaches the real session path and stops on the password guard."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"scripted-steps-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-scripted-steps", instance_key=uuid4().hex)

    commands = []

    class ProcessOwner:
        async def run_browser(self, thread, args, **kwargs):
            kwargs["show_window"] = False
            reply = await owner.run(thread, args, session="new" if args[0] == "open" else "existing", **kwargs)
            commands.append((args, reply))
            return reply

    path = tmp_path / "skills/local/steps"
    path.mkdir(parents=True)
    (path.parent / "SKILL.md").write_text("---\nname: local\ndescription: Use for local setup.\n---\nSetup.\n", encoding="utf-8")
    password_steps = []
    _quiet_password_steps(monkeypatch, password_steps)
    browser_control.pane_connected(thread_id, "pane")
    monkeypatch.setattr(browser_runtime, "PROCESS_OWNER", ProcessOwner())
    monkeypatch.setattr(browser_run_steps.config, "WORKSPACE", tmp_path)
    try:
        with fixture_server() as origin:
            (path / "mock.json").write_text(json.dumps({"domains": ["127.0.0.1"], "steps": [{
                "id": "password-page", "says": "Open the mock password page.", "action": "goto", "url": f"{origin}/probe.html"
            }]}), encoding="utf-8")
            result = json.loads(await browser_run_steps.BrowserRunStepsTool().execute("local/mock", _thread_id=thread_id))
        # The page opened, so its step is done; the guard's message hands the rest to the person.
        assert result["ok"] is True and result["steps"] == ["password-page"], (result, commands)
        assert result["message"].startswith(browser_control.PASSWORD_PAGE)
        assert password_steps == ["opened"]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        # The agent's close is refused while the person's password step owns the page.
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_installed_setup_steps_run_in_native_browser(tmp_path, monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"installed-steps-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-installed-steps", instance_key=uuid4().hex)

    class ProcessOwner:
        async def run_browser(self, thread, args, **kwargs):
            kwargs["show_window"] = False
            return await owner.run(thread, args, session="new" if args[0] == "open" else "existing", **kwargs)

    path = tmp_path / "skills/shared-setup/steps"
    path.mkdir(parents=True)
    (path.parent / "SKILL.md").write_text("---\nname: shared-setup\ndescription: Use for shared setup.\n---\nSetup.\n", encoding="utf-8")
    monkeypatch.setattr(browser_run_steps.config, "WORKSPACE", tmp_path)
    monkeypatch.setattr(browser_runtime, "PROCESS_OWNER", ProcessOwner())
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            (path / "run.json").write_text(json.dumps({"domains": ["127.0.0.1"], "steps": [
                {"id": "open", "says": "Open", "action": "goto", "url": f"{origin}/plain.html"},
                {"id": "click", "says": "Click", "action": "click", "selector": "#agent-button"},
            ]}), encoding="utf-8")
            result = json.loads(await browser_run_steps.BrowserRunStepsTool().execute("shared-setup/run", _thread_id=thread_id))
            assert result == {"ok": True, "steps": ["open", "click"]}
            text = await owner.run(thread_id, ("get", "text", "#result"), session="existing")
            assert text == "1" or json.loads(text).get("text") == "1", text
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_sign_in_outlives_its_browser_closing_and_a_copys_reaches_the_profile_in_place(monkeypatch):
    """A session-cookie sign-in survives the saved profile closing; one made on a copy reaches it without a reload."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_launch, browser_session_launch
    owner_key = f"signin-e2e-{uuid4().hex}"
    monkeypatch.setattr(browser_launch, "_owner_key", lambda thread_id: owner_key)
    holder, other = f"signin-holder-{uuid4().hex}", f"signin-copy-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-signin-e2e", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert (await owner.run(holder, ("open", f"{origin}/holder.html"))).startswith("holder=1")
            await owner.close_thread(holder)
            assert (await owner.run(holder, ("open", f"{origin}/cookies.html"))).startswith("holder=1")
            await owner.run(holder, ("open", f"{origin}/plain.html"))
            assert "copy=1" in await owner.run(other, ("open", f"{origin}/copy.html"))
            assert owner._sessions[other].record.copy_of == holder
            await owner.close_thread(other)
            assert json.loads(await owner.run(holder, ("get", "url"), session="existing"))["url"] == f"{origin}/plain.html"
            assert "copy=1" in await owner.run(holder, ("open", f"{origin}/cookies.html"))
    finally:
        await owner.shutdown()
        profile = browser_launch.profile_dir(holder)
        assert profile is not None
        browser_session_launch.kept_signins_path(str(profile)).unlink(missing_ok=True)
        import shutil
        shutil.rmtree(profile, ignore_errors=True)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_saved_sign_in_selects_an_option_and_submits_with_enter(tmp_path, monkeypatch):
    """F1: on a session with a saved sign-in, select, scroll, hover and press act in the page; a key off the list is refused."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_session_launch

    async def saved_profile(_thread_id, *, fallback=False):
        # Linux refuses a saved profile at admission, so the job's browser would run without one. The record
        # still carries it, and that is what puts a session behind the saved-sign-in command rules.
        return str(tmp_path / "profile"), None

    monkeypatch.setattr(browser_session_launch, "resolve_profile", saved_profile)
    thread_id = f"verbs-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-verbs-e2e", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/choice.html"))).startswith("Error:")
            record = owner._sessions[thread_id].record
            assert record.profile or record.copy_of
            with pytest.raises(BrowserSessionError, match="use browser_snapshot"):
                await owner.run(thread_id, ("eval", "1"), session="existing")
            assert await owner.run(thread_id, ("select", "#choice", "b"), session="existing") == "Done."
            assert await owner.run(thread_id, ("hover", "#hover"), session="existing") == "Done."
            assert await owner.run(thread_id, ("scroll", "down", "300"), session="existing") == "Done."
            assert "clicked" in await owner.run(thread_id, ("click", "#q"), session="existing")
            with pytest.raises(BrowserSessionError, match="Enter, Tab, Shift\\+Tab"):
                await owner.run(thread_id, ("press", "Control+a"), session="existing")
            assert await owner.run(thread_id, ("press", "Enter"), session="existing") == "Done."
            assert "sent:b:x" in await owner.run(thread_id, ("get", "title"), session="existing")
    finally:
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_copy_starts_signed_in_without_opening_a_tab_in_the_holders_browser(monkeypatch):
    """A second agent starts from the holder's sign-in right after the holder's browser relaunches on another site.

    Reading the sign-in must not open a tab or load a page in the holder's browser: that is what stalled the
    copy past its limit and started it signed out.
    """
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_launch, browser_session_launch
    owner_key = f"copy-e2e-{uuid4().hex}"
    monkeypatch.setattr(browser_launch, "_owner_key", lambda thread_id: owner_key)
    holder, other = f"copy-holder-{uuid4().hex}", f"copy-copy-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-copy-e2e", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            other_site = origin.replace("127.0.0.1", "localhost")
            assert (await owner.run(holder, ("open", f"{origin}/holder.html"))).startswith("holder=1")
            await owner.close_thread(holder)
            for attempt in range(3):
                # The holder's agent was on the signed-in site, then moved to another one.
                await owner.run(holder, ("open", f"{origin}/cookies.html"))
                await owner.run(holder, ("open", f"{other_site}/keep.html"))
                async with websockets.connect(owner._sessions[holder].chrome.endpoint, max_size=None) as watch:
                    await watch.send(json.dumps({"id": 1, "method": "Target.setDiscoverTargets", "params": {"discover": True}}))
                    while json.loads(await asyncio.wait_for(watch.recv(), 5)).get("id") != 1:
                        pass  # The tabs already open are announced before the answer.
                    started = time.monotonic()
                    assert (await owner.run(other, ("open", f"{origin}/cookies.html"))).startswith("holder=1"), attempt
                    seconds = time.monotonic() - started
                    opened = []
                    with contextlib.suppress(asyncio.TimeoutError):
                        while True:
                            event = json.loads(await asyncio.wait_for(watch.recv(), 0.5))
                            info = event.get("params", {}).get("targetInfo", {})
                            if event.get("method") == "Target.targetCreated" and info.get("type") == "page":
                                opened.append(info.get("url"))
                assert opened == [], (attempt, opened)
                assert owner._sessions[other].record.copy_of == holder
                assert owner._sessions[other].record.profile_notice is None, attempt
                assert seconds < 20, (attempt, seconds)
                assert "kept=1" in await owner.run(other, ("open", f"{other_site}/storage.html")), attempt
                await asyncio.gather(owner.close_thread(other), owner.close_thread(holder))
    finally:
        await owner.shutdown()
        profile = browser_launch.profile_dir(holder)
        assert profile is not None
        browser_session_launch.kept_signins_path(str(profile)).unlink(missing_ok=True)
        import shutil
        shutil.rmtree(profile, ignore_errors=True)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("pane", [False, True], ids=["pane-closed", "pane-open"])
async def test_select_by_ref_and_visible_label_shows_the_option_chosen_in_the_next_snapshot(monkeypatch, pane):
    """F1: the agent names a dropdown by its snapshot ref and an option by the label it reads there; the next
    snapshot shows that option chosen, with or without the person watching."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"verbs-label-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-verbs-label", instance_key=uuid4().hex)
    monkeypatch.setattr(browser_session_commands, "emit_product_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(browser_dom_write, "emit_product_event", lambda *_args, **_kwargs: None)
    if pane:
        browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/choice.html"), show_window=pane,
                                        session="new")).startswith("Error:")
            before = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            ref = re.search(r"combobox \[[^\]]*ref=(e\d+)\]: Ay", before)
            assert ref and re.search(r'option "Ay" \[selected', before), before
            assert await owner.run(thread_id, ("select", f"@{ref[1]}", "Bee"), session="existing") == ("ok" if pane else '{"selected": ["Bee"]}')
            after = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            assert re.search(r"combobox \[[^\]]*\]: Bee", after), after
            assert re.search(r'option "Bee" \[selected', after) and not re.search(r'option "Ay" \[selected', after), after
            assert await cdp_value(owner, thread_id, "document.querySelector('#choice').value") == "b"
    finally:
        if pane:
            browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_back_to_a_fragment_address_after_a_held_page_loads_a_new_document(tmp_path, monkeypatch):
    """F1: going back to an address with a #fragment can't restore what was typed, once the session held a page."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_session_launch

    async def saved_profile(_thread_id, *, fallback=False):
        return str(tmp_path / "profile"), None

    monkeypatch.setattr(browser_session_launch, "resolve_profile", saved_profile)
    thread_id = f"verbs-back-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-verbs-back", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            where = "location.pathname + location.hash"
            await owner.run(thread_id, ("open", f"{origin}/choice.html"))
            await owner.run(thread_id, ("open", f"{origin}/form.html#step"), session="existing")
            await owner.run(thread_id, ("fill", "#field", "typed"), session="existing")
            assert await cdp_value(owner, thread_id, "document.querySelector('#field').value") == "typed"
            await owner.run(thread_id, ("open", f"{origin}/plain.html"), session="existing")
            # The session has held a page (the password guard applied to an earlier visit).
            browser_control._guarded_visits[thread_id] = {"earlier": browser_control.PasswordReadGuard("earlier", frozenset())}
            assert await owner.run(thread_id, ("back",), session="existing") == "Done."
            # The same entry, address and fragment kept, with a fresh document.
            assert await cdp_value(owner, thread_id, where) == "/form.html#step"
            assert await cdp_value(owner, thread_id, "document.querySelector('#field').value") == "old"
            # The reload added no entry and dropped no forward entry: back gets past it, and forward returns.
            assert await owner.run(thread_id, ("back",), session="existing") == "Done."
            assert await cdp_value(owner, thread_id, where) == "/choice.html"
            assert await owner.run(thread_id, ("forward",), session="existing") == "Done."
            assert await cdp_value(owner, thread_id, where) == "/form.html#step"
            assert await owner.run(thread_id, ("forward",), session="existing") == "Done."
            assert await cdp_value(owner, thread_id, where) == "/plain.html"
    finally:
        browser_control._guarded_visits.pop(thread_id, None)
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_agents_own_open_leaves_a_sign_in_page_the_person_typed_on(tmp_path, monkeypatch):
    """#3817: with no task open, the person types on a sign-in page; browser_open to another address leaves it
    with no task, returns nothing they typed, and back loads that page fresh, its field empty."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_session_launch

    # The person's shared browser runs on its saved profile; back and forward load a held page fresh only there.
    async def saved_profile(_thread_id, *, fallback=False):
        return str(tmp_path / "profile"), None

    monkeypatch.setattr(browser_session_launch, "resolve_profile", saved_profile)
    steps: list[str] = []
    _quiet_password_steps(monkeypatch, steps)
    typed = "typed-by-person-3817"
    thread_id = f"own-open-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-own-open", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            await owner.run(thread_id, ("open", f"{origin}/plain.html"))
            # The person goes to the sign-in page and types its password, as the pane's paste does; no task is open.
            endpoint = await owner.page_endpoint(thread_id)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call("Page.enable")
                await cdp.call("Page.navigate", url=f"{origin}/empty-sign-in.html")
            await _until(lambda: cdp_value(owner, thread_id, "document.readyState === 'complete' && !!document.querySelector('#pw')"))
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call("Runtime.evaluate", expression="document.querySelector('#pw').focus()")
                await cdp.call("Input.insertText", text=typed)
            assert await cdp_value(owner, thread_id, "document.querySelector('#pw').value") == typed
            assert steps == [] and not lifecycle.has_step(thread_id)

            # browser_open's own three commands, as tools/browser.py builds them.
            target = f"{origin}/plain.html"
            replies = [
                await owner.run(thread_id, ("get", "url"), session="existing", navigation_url=target),
                await owner.run(thread_id, ("eval", f"location.href = {json.dumps(target)}; 'navigating'"),
                                session="existing", navigation_url=target),
                await owner.run(thread_id, ("wait", "--load", "networkidle"), session="existing", timeout=15,
                                navigation_url=target),
            ]
            assert not any(reply.startswith("Error") for reply in replies), replies
            assert not any(typed in reply for reply in replies), replies
            assert steps == [] and not lifecycle.has_step(thread_id)
            assert await cdp_value(owner, thread_id, "location.pathname") == "/plain.html"

            # Back reloads the page left (the session has held a password page), so nothing typed comes back.
            back = await owner.run(thread_id, ("back",), session="existing")
            assert typed not in back, back
            await _until(lambda: cdp_value(owner, thread_id, "location.pathname === '/empty-sign-in.html' && !!document.querySelector('#pw')"))
            assert await cdp_value(owner, thread_id, "document.querySelector('#pw').value") == ""
    finally:
        lifecycle._steps.pop(thread_id, None)
        browser_control._guarded_visits.pop(thread_id, None)
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_after_a_decline_an_open_that_never_leaves_keeps_the_page_refused(monkeypatch):
    """#3254: after the person declines a sign-in page, browser_open to an address that answers 204 leaves the
    page where it was, so the next snapshot is still refused and shows nothing; an open that does leave frees
    the agent, with no new task."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    steps: list[str] = []
    _quiet_password_steps(monkeypatch, steps)
    thread_id = f"decline-exit-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-decline-exit", instance_key=uuid4().hex)

    async def run(args: tuple[str, ...], **kwargs) -> str:
        # A refusal as the agent reads it.
        try:
            return await owner.run(thread_id, args, session="existing", **kwargs)
        except BrowserSessionError as exc:
            return f"Error: {exc}"

    async def own_open(target: str) -> list[str]:
        # browser_open's own three commands, as tools/browser.py builds them.
        return [
            await run(("get", "url"), navigation_url=target),
            await run(("eval", f"location.href = {json.dumps(target)}; 'navigating'"), navigation_url=target),
            await run(("wait", "--load", "networkidle"), timeout=15, navigation_url=target),
        ]

    try:
        with fixture_server() as origin:
            await owner.run(thread_id, ("open", f"{origin}/sign-in.html"))
            refused = await run(("snapshot",))
            assert refused.startswith("Error") and steps == ["opened"], refused
            # The person closes the task without finishing it.
            monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node_id: "closed")

            replies = await own_open(f"{origin}/no-content")
            # The known residual, as under R9: the open's own reads pass on a page that didn't leave. They give
            # only its address and that loading settled, none of its content.
            assert [json.loads(replies[0]), replies[1], json.loads(replies[2])] == [
                {"url": f"{origin}/sign-in.html"}, "navigating", {"state": "networkidle"}], replies
            assert await cdp_value(owner, thread_id, "location.pathname") == "/sign-in.html"
            for command in (("snapshot",), ("get", "title"), ("reload",)):
                reply = await run(command)
                assert reply == f"Error: {browser_control.PASSWORD_DECLINED}", (command, reply)

            replies = await own_open(f"{origin}/plain.html")
            assert not any(reply.startswith("Error") for reply in replies), replies
            assert await cdp_value(owner, thread_id, "location.pathname") == "/plain.html"
            assert not (await run(("snapshot",))).startswith("Error")
            assert steps == ["opened"] and not lifecycle.has_step(thread_id)
    finally:
        lifecycle._steps.pop(thread_id, None)
        browser_control._guarded_visits.pop(thread_id, None)
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_saved_sign_in_shows_an_agent_no_page_text_in_a_target_verbs_error(tmp_path, monkeypatch):
    """F1: agent-browser names the element covering a target; the agent gets a fixed text for it."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_agent_verbs as verbs, browser_session_launch

    async def saved_profile(_thread_id, *, fallback=False):
        return str(tmp_path / "profile"), None

    monkeypatch.setattr(browser_session_launch, "resolve_profile", saved_profile)
    thread_id = f"verb-errors-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-verb-errors", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            await owner.run(thread_id, ("open", f"{origin}/covered.html"))
            for verb in ("hover", "select", "scrollintoview"):
                tail = ("Secret option label",) if verb == "select" else ()
                assert await owner.run(thread_id, (verb, "#nope", *tail), session="existing") == verbs.NOT_FOUND
            for target in ("#cs", "#cb"):
                assert await owner.run(thread_id, ("hover", target), session="existing") == verbs.COVERED
            for verb, target in (("select", "#cs"), ("scrollintoview", "#cb")):
                tail = ("Secret option label",) if verb == "select" else ()
                result = await owner.run(thread_id, (verb, target, *tail), session="existing")
                assert result == verbs.ACKNOWLEDGED and "Secret" not in result
    finally:
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [signal.SIGKILL, signal.SIGTERM])
async def test_an_agents_next_command_after_its_chrome_ends_gets_a_working_signed_in_browser(monkeypatch, ending):
    """Chrome crashing (SIGKILL) or being quit (SIGTERM) leaves the next command a fresh browser, still signed in."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    from host_access import browser_launch, browser_session_launch
    owner_key = f"restart-e2e-{uuid4().hex}"
    monkeypatch.setattr(browser_launch, "_owner_key", lambda thread_id: owner_key)
    thread = f"restart-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-restart-e2e", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert (await owner.run(thread, ("open", f"{origin}/holder.html"))).startswith("holder=1")
            # Chrome writes a new cookie to the profile some seconds after it is set; a close writes it at once.
            await owner.close_thread(thread)
            await owner.run(thread, ("open", f"{origin}/plain.html"))
            profile = owner._sessions[thread].record.profile
            assert profile is not None
            chrome = owner._sessions[thread].chrome
            os.kill(chrome.process.pid, ending)
            await asyncio.wait_for(chrome.process.wait(), 10)
            first = await owner.run(thread, ("open", f"{origin}/cookies.html"))
            assert first.startswith("holder=1"), first
            assert "started again" in first, first
            assert owner._sessions[thread].chrome is not chrome and owner._sessions[thread].record.profile == profile
            assert (await owner.run(thread, ("open", f"{origin}/cookies.html"))).startswith("holder=1")
    finally:
        await owner.shutdown()
        profile = browser_launch.profile_dir(thread)
        assert profile is not None
        browser_session_launch.kept_signins_path(str(profile)).unlink(missing_ok=True)
        import shutil
        shutil.rmtree(profile, ignore_errors=True)


async def cdp_value(owner: BrowserSessionOwner, thread_id: str, expression: str):
    endpoint = await owner.page_endpoint(thread_id)
    async with browser_cdp.CdpClient(endpoint) as cdp:
        result = await cdp.call("Runtime.evaluate", expression=expression, returnByValue=True)
    return result["result"].get("value")


async def _until(check, seconds: float = 15.0) -> None:
    """Wait for a page condition the test's own navigation sets up; a read during the load may fail and is retried.

    15 s is browser_open's own load wait (tools/browser.py), so a page that loads for an agent loads here.
    """
    deadline = time.monotonic() + seconds
    while True:
        with contextlib.suppress(Exception):
            if await check():
                return
        if time.monotonic() > deadline:
            raise AssertionError("the page never reached the condition")
        await asyncio.sleep(0.1)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("fixture", "expected"), [("plain.html", "1"), ("react.html", "AB:1")])
async def test_shared_agent_actions_preserve_person_focus_caret_and_pointer(fixture, expected):
    """A pane-connected agent mutates its targets through CDP DOM calls, never user input."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-e2e-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-e2e", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/{fixture}"), show_window=True, session="new")).startswith("Error:")
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            textboxes = re.findall(r"textbox \[ref=(e\d+)\]", snapshot)
            button = re.search(r"button \"Do it\" \[ref=(e\d+)\]", snapshot)
            assert len(textboxes) >= 2 and button is not None, snapshot
            agent_ref, button_ref = f"@{textboxes[1]}", f"@{button.group(1)}"
            # The person's caret is in their own field and their pointer rests at a distinct coordinate.
            await cdp_value(owner, thread_id, "document.querySelector('#user').focus(); document.querySelector('#user').setSelectionRange(1, 4); null")
            endpoint = await owner.page_endpoint(thread_id)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call("Input.dispatchMouseEvent", type="mouseMoved", x=17, y=23)
            before = await cdp_value(owner, thread_id, "({ active: document.activeElement.id, start: document.querySelector('#user').selectionStart, end: document.querySelector('#user').selectionEnd, pointer })")

            assert await owner.run(thread_id, ("fill", agent_ref, "A"), session="existing") == "ok"
            assert await owner.run(thread_id, ("type", agent_ref, "B"), session="existing") == "ok"
            assert await owner.run(thread_id, ("click", button_ref), session="existing") == "ok"

            after = await cdp_value(owner, thread_id, "({ active: document.activeElement.id, start: document.querySelector('#user').selectionStart, end: document.querySelector('#user').selectionEnd, pointer, result: document.querySelector('#result').textContent })")
            assert before == {"active": "user", "start": 1, "end": 4, "pointer": [17, 23]}
            assert after == {**before, "result": expected}
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cdp_mouse_dispatch_clicks_the_visible_page():
    """The pane sends pointer input to Chrome's current page target."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-mouse-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-mouse", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/plain.html"), show_window=True, session="new")).startswith("Error:")
            endpoint = await owner.page_endpoint(thread_id)
            point = await cdp_value(owner, thread_id, "(() => { const box = document.querySelector('#agent-button').getBoundingClientRect(); return { x: box.x + box.width / 2, y: box.y + box.height / 2 }; })()")
            for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
                await browser_cdp.dispatch_mouse_event(endpoint, {
                    "eventType": event_type, "x": point["x"], "y": point["y"],
                    "button": "none" if event_type == "mouseMoved" else "left",
                    "clickCount": 0 if event_type == "mouseMoved" else 1,
                })
            assert await cdp_value(owner, thread_id, "document.querySelector('#result').textContent") == "1"
    finally:
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cdp_keyboard_dispatch_preserves_meta_shortcuts():
    """The shared pane bypasses agent-browser's modifier-less stream input."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-keyboard-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-keyboard", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/keyboard.html"), show_window=True, session="new")).startswith("Error:")
            endpoint = await owner.page_endpoint(thread_id)
            await cdp_value(owner, thread_id, "document.querySelector('#field').focus(); null")
            await browser_cdp.dispatch_key_event(endpoint, {"eventType": "keyDown", "key": "Meta", "code": "MetaLeft", "keyCode": 91, "text": "", "modifiers": 4})
            await browser_cdp.dispatch_key_event(endpoint, {"eventType": "keyDown", "key": "a", "code": "KeyA", "keyCode": 65, "text": "", "modifiers": 4})
            assert await cdp_value(owner, thread_id, "[field.selectionStart, field.selectionEnd]") == [0, 3]
    finally:
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_shared_pane_cdp_shortcut_sequence_submits_a_form():
    """A shortcut, text and submit delivered serially through CDP replace and submit one field."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-form-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-form", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/form.html"), show_window=True, session="new")).startswith("Error:")
            endpoint = await owner.page_endpoint(thread_id)
            for event_type, button, click_count in (("mouseMoved", "none", 0), ("mousePressed", "left", 1), ("mouseReleased", "left", 1)):
                await browser_cdp.dispatch_mouse_event(endpoint, {"eventType": event_type, "x": 20, "y": 20, "button": button, "clickCount": click_count})
            for event in (
                {"eventType": "keyDown", "key": "Meta", "code": "MetaLeft", "keyCode": 91, "text": "", "modifiers": 4},
                {"eventType": "keyDown", "key": "a", "code": "KeyA", "keyCode": 65, "text": "", "modifiers": 4},
                {"eventType": "keyUp", "key": "a", "code": "KeyA", "keyCode": 65, "text": "", "modifiers": 4},
                {"eventType": "keyUp", "key": "Meta", "code": "MetaLeft", "keyCode": 91, "text": "", "modifiers": 0},
                *({"eventType": kind, "key": letter, "code": f"Key{letter.upper()}", "keyCode": ord(letter.upper()), "text": letter if kind == "keyDown" else "", "modifiers": 0} for letter in "next" for kind in ("keyDown", "keyUp")),
                {"eventType": "keyDown", "key": "Enter", "code": "Enter", "keyCode": 13, "text": "\r", "modifiers": 0},
                {"eventType": "keyUp", "key": "Enter", "code": "Enter", "keyCode": 13, "text": "", "modifiers": 0},
            ):
                await browser_cdp.dispatch_key_event(endpoint, event)
            assert await cdp_value(owner, thread_id, "({ value: field.value, result: document.querySelector('#result').textContent })") == {"value": "next", "result": "next"}
    finally:
        await owner.close_thread(thread_id)


def _quiet_password_steps(monkeypatch, steps: list[str]) -> None:
    """Record the person's password step instead of writing a plan, and report nothing to a pane."""
    async def open_step(_thread_id, step):
        lifecycle._steps[_thread_id] = step
        lifecycle._start_reprobe(_thread_id, step)
        step.node_id = "password-step"
        steps.append("opened")

    async def settle_step(_thread_id, _step):
        steps.append("settled")

    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node_id: None)
    monkeypatch.setattr(lifecycle, "_open_step", open_step)
    monkeypatch.setattr(lifecycle, "_settle_step", settle_step)
    monkeypatch.setattr(browser_steps, "publish_password_page", lambda *_args: None)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_shared_writes_select_click_svg_and_scroll_but_refuse_what_they_cannot_prove(monkeypatch):
    """AR1: each write applies in the page or is refused; none falls back to the person's input."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-writes-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-writes", instance_key=uuid4().hex)
    refusals = []
    monkeypatch.setattr(browser_dom_write, "emit_product_event",
                        lambda _surface, action, **kwargs: refusals.append((action, kwargs["properties"].get("reason"))))
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/writes.html"), show_window=True, session="new")).startswith("Error:")
            await cdp_value(owner, thread_id, "document.querySelector('#user').focus(); document.querySelector('#user').setSelectionRange(1, 4); null")
            assert await owner.run(thread_id, ("select", "#choice", "Bee"), session="existing") == "ok"
            assert await owner.run(thread_id, ("click", "#shape"), session="existing") == "ok"
            assert await owner.run(thread_id, ("click", "#far"), session="existing") == "ok"
            # In view, but with its centre under the sticky header: the write scrolls it clear first.
            await cdp_value(owner, thread_id, (
                "(() => { const r = document.querySelector('#sticky').getBoundingClientRect();"
                " window.scrollBy(0, r.top + r.height / 2 - 40); return null; })()"))
            assert await owner.run(thread_id, ("click", "#sticky"), session="existing") == "ok"
            with pytest.raises(browser_dom_write.DomWriteRefused, match="rich-text editor"):
                await owner.run(thread_id, ("fill", "#rich", "agent"), session="existing")
            with pytest.raises(browser_dom_write.DomWriteRefused, match=r"another element covers it \(a <div>\)"):
                await owner.run(thread_id, ("click", "#covered"), session="existing")
            with pytest.raises(browser_dom_write.DomWriteRefused, match="no option"):
                await owner.run(thread_id, ("select", "#choice", "Missing"), session="existing")
            page = await cdp_value(owner, thread_id, (
                "({ choice: document.querySelector('#choice').value, clicks: window.clicks,"
                " rich: document.querySelector('#rich').textContent, active: document.activeElement.id,"
                " start: document.querySelector('#user').selectionStart, end: document.querySelector('#user').selectionEnd })"))
            assert page == {"choice": "b", "clicks": {"shape": 1, "far": 1, "covered": 0, "sticky": 1}, "rich": "rich",
                            "active": "user", "start": 1, "end": 4}
            assert refusals == [("agent_write_refused", "rich_text"), ("agent_write_refused", "covered"),
                                ("agent_write_refused", "no_option")]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


async def frame_link_ref(owner: BrowserSessionOwner, thread_id: str, *, links: int = 1) -> str:
    """The agent's ref for the link inside the frame (the last of ``links``), once the frames have loaded."""
    for _ in range(50):
        snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
        found = re.findall(r'link \\?"Go\\?" \[ref=(e\d+)\]', snapshot)
        if len(found) >= links:
            return f"@{found[-1]}"
        await asyncio.sleep(0.1)
    raise AssertionError(f"the frame's link never appeared in the snapshot: {snapshot}")


async def frame_clicks(owner: BrowserSessionOwner, thread_id: str, *, cross_site: bool) -> int:
    """How many times the page inside the frame saw its link clicked."""
    if not cross_site:
        return await cdp_value(owner, thread_id, "document.querySelector('iframe').contentWindow.clicks")
    # Cross-site frames are flattened sessions on the page connection.
    seen = []
    async with browser_cdp.CdpClient(await owner.page_endpoint(thread_id)) as cdp:
        pending = [cdp]
        while pending:
            parent = pending.pop()
            for child, _owner, _loader in await browser_cdp_frames.child_frames(cdp, parent):
                href = (await child.call("Runtime.evaluate", expression="location.href", returnByValue=True))["result"].get("value")
                seen.append(href)
                if isinstance(href, str) and href.endswith("/frame-link.html"):
                    return (await child.call("Runtime.evaluate", expression="window.clicks", returnByValue=True))["result"]["value"]
                pending.append(child)
    raise AssertionError(f"no frame target shows the fixture's frame: {seen}")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_fill_on_a_dropdown_with_no_pane_chooses_its_option():
    """With no pane open, a fill on a dropdown chooses the option by label or value, as the pane-open write does.

    The native fill cleared the choice (no option selected) and still answered that it filled the target.
    A fill on a text field still goes to the native fill. A dropdown that is far down a page that scrolls smoothly, or
    under a cover, is chosen from too, and a covered text field is still filled.
    """
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"closed-fill-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-closed-fill", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/writes.html"), session="new")).startswith("Error:")
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            found = re.search(r"combobox[^\[\n]*\[[^\]]*ref=(e\d+)\]", snapshot)
            assert found, snapshot
            ref = "@" + found[1]
            by_label = await owner.run(thread_id, ("fill", "#choice", "Bee"), session="existing")
            chosen_by_label = await cdp_value(owner, thread_id, "document.querySelector('#choice').value")
            by_value = await owner.run(thread_id, ("fill", ref, "a"), session="existing")
            chosen_by_value = await cdp_value(owner, thread_id, "document.querySelector('#choice').value")
            text = await owner.run(thread_id, ("fill", "#user", "agent"), session="existing")
            typed = await cdp_value(owner, thread_id, "document.querySelector('#user').value")
            await owner.run(thread_id, ("open", f"{origin}/hard-fills.html"), session="existing")
            hard = {target: await owner.run(thread_id, ("fill", target, "Bee"), session="existing") for target in ("#under", "#text", "#far")}
            # A ref is matched by its box alone, which a cover of the same size shares.
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            same = re.search(r"Same[^\n]*?ref=(e\d+)", snapshot)
            assert same, snapshot
            hard["#same"] = await owner.run(thread_id, ("fill", "@" + same[1], "Bee"), session="existing")
            held = await cdp_value(owner, thread_id, "['#under', '#text', '#far', '#same'].map(field => document.querySelector(field).value).join()")
        assert (chosen_by_label, chosen_by_value, typed) == ("b", "a", "agent")
        assert "filled" not in by_label and "Bee" in by_label, by_label
        assert "filled" not in by_value and not by_value.startswith("Error:"), by_value
        assert "filled" in text, text
        assert held == "b,Bee,b,b", (held, hard)
        assert ["filled" in hard[target] for target in ("#under", "#text", "#far", "#same")] == [False, True, False, False], hard
    finally:
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_shared_click_by_ref_passes_a_layer_that_lets_clicks_through(monkeypatch):
    """With the pane open, a click by ref reaches a control under a pointer-events: none layer,
    as the person's click would, and a control under a layer that takes clicks is still refused."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-layer-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-layer", instance_key=uuid4().hex)
    monkeypatch.setattr(browser_session_commands, "emit_product_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(browser_dom_write, "emit_product_event", lambda *_args, **_kwargs: None)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/layer.html"), show_window=True, session="new")).startswith("Error:")
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            refs = {name: re.search(rf'"{label}" \[ref=(e\d+)\]', snapshot) for name, label in
                    (("nav", "Menu"), ("card", "Open the card"), ("blocked", "Blocked"))}
            assert all(refs.values()), snapshot
            assert await owner.run(thread_id, ("click", f"@{refs['nav'][1]}"), session="existing") == "ok"
            assert await owner.run(thread_id, ("click", f"@{refs['card'][1]}"), session="existing") == "ok"
            with pytest.raises(browser_dom_write.DomWriteRefused, match=r"another element covers it \(a <div>\)"):
                await owner.run(thread_id, ("click", f"@{refs['blocked'][1]}"), session="existing")
            assert await cdp_value(owner, thread_id, "window.clicks") == {"nav": 1, "card": 1, "blocked": 0}
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


async def _shared_page_path(owner: BrowserSessionOwner, thread_id: str) -> str | None:
    """The path of the page the pane shows, read through the resolver the pane and the agent share."""
    async with browser_cdp.CdpClient(await owner.page_endpoint(thread_id)) as cdp:
        result = await cdp.call("Runtime.evaluate", expression="location.pathname", returnByValue=True)
    return result["result"].get("value")


async def _shared_page_reaches(owner: BrowserSessionOwner, thread_id: str, path: str) -> tuple[str | None, str]:
    """Wait up to 5 s for the shared page to be ``path``; return the last path and tab list seen."""
    seen, tabs = None, ""
    for _ in range(20):
        seen = await _shared_page_path(owner, thread_id)
        tabs = await owner.run(thread_id, ("tab", "list"), session="existing")
        if seen == path:
            break
        await asyncio.sleep(0.25)
    return seen, tabs


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(("page", "cross_site"), [("frame-same.html", False), ("frame-cross.html", True)])
async def test_a_click_on_a_link_inside_a_frame_applies_to_that_link(page, cross_site):
    """A link in a same-origin frame and in a cross-site frame (its own process) is clicked, not refused as covered."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/{page}"), show_window=True, session="new")).startswith("Error:")
            ref = await frame_link_ref(owner, thread_id)
            assert await owner.run(thread_id, ("click", ref), session="existing") == "ok"
            assert await frame_clicks(owner, thread_id, cross_site=cross_site) == 1
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_probe_and_write_walk_find_the_same_documents():
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread = f"frame-walk-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-frame-walk", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread, ("open", f"{origin}/frame-cross.html"), session="new")).startswith("Error:")
            await frame_link_ref(owner, thread)
            endpoint = await owner.page_endpoint(thread)
            async with browser_cdp.CdpClient(endpoint) as page:
                _, documents = await browser_cdp_frames.search_page(page, browser_cdp._password_inputs, browser_cdp._visible)
                probe_ids = set()
                for session, _shown in documents.values():
                    tree = (await session.call("Page.getFrameTree"))["frameTree"]
                    probe_ids.add(tree["frame"]["id"])
                    probe_ids.update(browser_dom_frames._descendants(tree))
            async with browser_cdp.CdpClient(endpoint) as page:
                tree = (await page.call("Page.getFrameTree"))["frameTree"]
                walk = await browser_dom_frames.walk_frames(page)
                write_ids = {tree["frame"]["id"]}
                cross_owner = None
                for frame in walk.frames:
                    if frame.cross_process:
                        cross_owner = frame.owner
                        await frame.session.call(
                            "Runtime.evaluate", expression="document.body.insertAdjacentHTML('beforeend', '<input type=password>')")
                    frame_id = frame.frame_id
                    if frame_id is None:
                        frame_id = (await frame.session.call("Page.getFrameTree"))["frameTree"]["frame"]["id"]
                    write_ids.add(frame_id)
            assert len(probe_ids) >= 2 and probe_ids == write_ids
            probe = await browser_cdp.page_password_probe(endpoint, {})
            assert cross_owner is not None
            assert any(browser_cdp_frames.frame_owner(key) == cross_owner for key in probe.present_nodes)
    finally:
        await owner.close_thread(thread)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_holds_cap_counts_an_unchecked_document_as_a_match(monkeypatch):
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread = f"frame-cap-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-frame-cap", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread, ("open", f"{origin}/plain.html"), session="new")).startswith("Error:")
            await cdp_value(owner, thread, "document.body.insertAdjacentHTML('beforeend', '<div></div>'.repeat(20)); null")
            box = {"x": 900000, "y": 900000, "width": 11, "height": 13}
            async with browser_cdp.CdpClient(await owner.page_endpoint(thread)) as page:
                monkeypatch.setattr(browser_dom_frames, "_HOLDS_LIMIT", 100)
                assert await browser_dom_frames._holds(page, None, box) is False
                monkeypatch.setattr(browser_dom_frames, "_HOLDS_LIMIT", 5)
                assert await browser_dom_frames._holds(page, None, box) is True
    finally:
        await owner.close_thread(thread)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_covered_link_inside_a_frame_is_still_refused():
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-covered-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame-covered", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/frame-covered-outer.html"), show_window=True, session="new")).startswith("Error:")
            ref = await frame_link_ref(owner, thread_id)
            with pytest.raises(browser_dom_write.DomWriteRefused, match=r"another element covers it \(a <div>\)"):
                await owner.run(thread_id, ("click", ref), session="existing")
            assert await frame_clicks(owner, thread_id, cross_site=False) == 0
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_covered_link_in_one_of_two_frames_laid_out_alike_is_refused_as_ambiguous():
    """The ref names the covered frame's link; the other frame's uncovered look-alike is not clicked in its place."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-twins-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame-twins", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/frame-twins.html"), show_window=True, session="new")).startswith("Error:")
            ref = await frame_link_ref(owner, thread_id, links=2)
            with pytest.raises(browser_dom_write.DomWriteRefused, match="more than one frame"):
                await owner.run(thread_id, ("click", ref), session="existing")
            clicks = "[...document.querySelectorAll('iframe')].map(frame => frame.contentWindow.clicks)"
            assert await cdp_value(owner, thread_id, clicks) == [0, 0]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("page", ["frame-twins-off-same.html", "frame-twins-off-cross.html"])
async def test_a_link_in_an_embed_below_the_fold_with_a_look_alike_in_view_is_refused_as_ambiguous(page):
    """The ref names the lower embed's link; the look-alike in view is not clicked in its place."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-twins-off-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame-twins-off", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/{page}"), show_window=True, session="new")).startswith("Error:")
            ref = await frame_link_ref(owner, thread_id, links=2)
            with pytest.raises(browser_dom_write.DomWriteRefused, match="more than one frame"):
                await owner.run(thread_id, ("click", ref), session="existing")
            if page == "frame-twins-off-same.html":
                clicks = "[...document.querySelectorAll('iframe')].map(frame => frame.contentWindow.clicks)"
                assert await cdp_value(owner, thread_id, clicks) == [0, 0]
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_link_below_its_own_frames_fold_is_never_written_in_a_look_alike_frame():
    """The ref names the short frame's link, out of that frame's own view; the taller twin's link is never clicked."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-twins-scrolled-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame-twins-scrolled", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/frame-twins-scrolled.html"), show_window=True, session="new")).startswith("Error:")
            ref = await frame_link_ref(owner, thread_id, links=2)
            refused = None
            try:
                await owner.run(thread_id, ("click", ref), session="existing")
            except browser_dom_write.DomWriteRefused as exc:
                refused = exc
            clicks = await cdp_value(owner, thread_id, "[...document.querySelectorAll('iframe')].map(frame => frame.contentWindow.clicks)")
            # Refused as ambiguous, or written in the short frame if measuring the box scrolled it into its view.
            assert (refused is not None and refused.reason == "ambiguous" and clicks == [0, 0]) or (
                refused is None and clicks == [0, 1]), (refused, clicks)
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("page", ["frame-nested-same.html", "frame-nested-cross.html"])
async def test_a_link_in_an_embed_nested_in_a_cross_site_frame_is_never_written_in_a_look_alike(page):
    """The ref names the nested embed's link; the page's own look-alike embed, laid out alike, is never clicked."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-frame-nested-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-frame-nested", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/{page}"), show_window=True, session="new")).startswith("Error:")
            try:
                # The snapshot lists the page's embed first and the nested one last.
                ref = await frame_link_ref(owner, thread_id, links=2)
            except AssertionError:
                # agent-browser 0.31.2 lists the page's own embed's link but not the nested one's, so no ref can
                # name the nested link.
                snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
                assert len(re.findall(r'link \\?"Go\\?"', snapshot)) == 1, snapshot
            else:
                with pytest.raises(browser_dom_write.DomWriteRefused):
                    await owner.run(thread_id, ("click", ref), session="existing")
            assert await cdp_value(owner, thread_id, "document.querySelector('iframe').contentWindow.clicks") == 0
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_shared_click_opens_the_popup_its_button_opens():
    """With the pane open, an agent's click opens a sign-in popup, as the person's own click would.

    The popup becomes the shared page (the pane's and the agent's), and when it closes itself, as a sign-in
    popup does once it finishes, both return to the page that opened it.
    """
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-popup-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-popup", instance_key=uuid4().hex)
    browser_control.pane_connected(thread_id, "pane")
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/popup.html"), show_window=True, session="new")).startswith("Error:")
            assert await owner.run(thread_id, ("click", "#open"), session="existing") == "ok"
            seen, tabs = await _shared_page_reaches(owner, thread_id, "/popup-target.html")
            assert seen == "/popup-target.html" and "/popup-target.html" in tabs, (seen, tabs)
            async with browser_cdp.CdpClient(await owner.page_endpoint(thread_id)) as cdp:
                await cdp.call("Runtime.evaluate", expression="setTimeout(() => window.close(), 0); null")
            seen, tabs = await _shared_page_reaches(owner, thread_id, "/popup.html")
            assert seen == "/popup.html" and "/popup-target.html" not in tabs, (seen, tabs)
    finally:
        browser_control.pane_disconnected(thread_id, "pane")
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_password_probe_finds_frame_and_shadow_fields_on_a_page_over_one_mebibyte(monkeypatch):
    """AR3: the probe reaches every in-process document and shadow root without the whole DOM."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-probe-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-probe", instance_key=uuid4().hex)
    steps = []
    _quiet_password_steps(monkeypatch, steps)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/probe.html"), show_window=False, session="new")).startswith("Error:")
            # The pane's own resolver: the agent's read of this page would be refused.
            endpoint = await owner.page_endpoint(thread_id)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                for _ in range(50):
                    loaded = await cdp.call("Runtime.evaluate", returnByValue=True, expression=(
                        "!!document.querySelector('#frame').contentDocument?.querySelector('#inframe')"))
                    if loaded["result"].get("value"):
                        break
                    await asyncio.sleep(0.1)
                size = await cdp.call("Runtime.evaluate", returnByValue=True,
                                      expression="document.documentElement.outerHTML.length")
            assert size["result"]["value"] > 2**20
            probe = await browser_cdp.page_password_probe(endpoint, {})
            # The frame's, both shadow roots' and the autocomplete-named field; never the hidden one.
            assert len(probe.visible_nodes) == 4, probe
            assert probe.target == endpoint
            # The agent is refused on this page and the person's step opens.
            with pytest.raises(BrowserSessionError, match="asks for a password"):
                await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            assert steps == ["opened"]
    finally:
        await owner.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_settled_password_visit_refuses_reads_of_its_hidden_field_by_ref_or_selector(monkeypatch):
    """AR2: once the field hides, a value or attribute read that locates it, or can't be located, is refused."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-read-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-read", instance_key=uuid4().hex)
    steps = []
    _quiet_password_steps(monkeypatch, steps)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/sign-in.html"), show_window=False, session="new")).startswith("Error:")
            with pytest.raises(BrowserSessionError, match="asks for a password"):
                await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            # The person submits: the page hides the password field and shows a code field.
            endpoint = await owner.page_endpoint(thread_id)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call("Runtime.evaluate", expression="pw.hidden = true; code.hidden = false; null")
            snapshot = await owner.run(thread_id, ("snapshot", "-i"), session="existing")
            assert steps == ["opened", "settled"]
            refs = re.findall(r"textbox \[ref=(e\d+)\]", snapshot)
            assert len(refs) == 2, snapshot
            # The person filled the password field on this page, so until it reloads or navigates the other fields'
            # values aren't read either, even by ref.
            for command in (("get", "value", f"@{refs[1]}"), ("get", "value", "#user")):
                with pytest.raises(BrowserSessionError, match="filled in a password field on this page"):
                    await owner.run(thread_id, command, session="existing")
            for command in (("get", "value", "#pw"), ("get", "attr", "#pw", "value"), ("get", "value", "input[type=password]"),
                            ("eval", "pw.value")):
                with pytest.raises(BrowserSessionError, match="has shown a password field"):
                    await owner.run(thread_id, command, session="existing")
    finally:
        await owner.close_thread(thread_id)


@contextlib.asynccontextmanager
async def pane_screencast(endpoint: str):
    """Run the pane's own screencast of the page, yielding a reader of its next frame's metadata."""
    frames: asyncio.Queue[dict] = asyncio.Queue()
    cast = browser_screencast.PaneScreencast(endpoint, lambda message: frames.put_nowait(json.loads(message)))
    running = asyncio.create_task(cast.run())

    async def next_frame() -> dict:
        arrived = asyncio.ensure_future(frames.get())
        await asyncio.wait({arrived, running}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        if not arrived.done():
            arrived.cancel()
            # A screencast that ended explains the missing frame better than a timeout.
            assert not running.done(), running.exception() if not running.cancelled() else "cancelled"
            raise AssertionError("no frame within 5 s")
        frame = arrived.result()
        assert frame["type"] == "frame" and frame["data"], frame
        return frame["metadata"]

    try:
        yield cast, frames, next_frame
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_shared_pane_input_to_frame_latency_reports_distribution():
    """Stage-one latency check: 15 visible pointer updates on the isolated shared-browser stack."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-latency-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-latency", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            assert not (await owner.run(thread_id, ("open", f"{origin}/plain.html"), show_window=True, session="new")).startswith("Error:")
            endpoint = await owner.page_endpoint(thread_id)
            async with pane_screencast(endpoint) as (_cast, frames, next_frame):
                # Starting a screencast sends the current picture without any page change.
                await next_frame()
                samples = []
                for index in range(15):
                    while not frames.empty():
                        frames.get_nowait()
                    started = time.perf_counter_ns()
                    await browser_cdp.dispatch_mouse_event(endpoint, {
                        "eventType": "mouseMoved", "x": 300 + index, "y": 24, "button": "none", "clickCount": 0})
                    await next_frame()
                    samples.append((time.perf_counter_ns() - started) / 1_000_000)
        ordered = sorted(samples)
        p95 = ordered[round((len(ordered) - 1) * .95)]
        print(f"input_to_frame_ms samples={len(samples)} median={statistics.median(samples):.1f} p95={p95:.1f}")
    finally:
        await owner.close_thread(thread_id)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pane_screencast_follows_a_viewport_change_and_an_agent_screenshot():
    """The pane keeps getting frames after its size changes and while the agent takes screenshots."""
    if os.environ.get("CORSIA_BROWSER_E2E") != "1":
        pytest.skip("set CORSIA_BROWSER_E2E=1 in the isolated host browser environment")
    thread_id = f"shared-screencast-{uuid4().hex}"
    owner = BrowserSessionOwner(namespace="corsia-shared-screencast", instance_key=uuid4().hex)
    try:
        with fixture_server() as origin:
            # Headless, as the pane's browser opens by default: a visible window under an emulated
            # viewport can skip the frame for a one-glyph change, which says nothing about the stream.
            assert not (await owner.run(thread_id, ("open", f"{origin}/plain.html"), show_window=False, session="new")).startswith("Error:")
            endpoint = await owner.page_endpoint(thread_id)
            async with pane_screencast(endpoint) as (cast, frames, next_frame):
                shown = (await next_frame())["deviceWidth"]
                # Registered as the pane's cast, so the command path restarts it as it does in the app.
                browser_pane_state.screencast_started(thread_id, "pane", cast)
                try:
                    # 419 is narrower than Chrome's smallest window, so its frames hold the page beside
                    # the window's overflow; the pane must still get the page's own size.
                    for width, height in ((419, 653), (542, 845), (419, 745)):
                        cast.capture_at(width * 2, height * 2)
                        assert not (await owner.run(thread_id, ("set", "viewport", str(width), str(height), "2"), session="existing")).startswith("Error:")
                        # A frame sent before the command shows the page at its earlier size. Then the
                        # restart sends the current picture at once, at the new size, with no page change
                        # to prompt it.
                        while (seen := (await next_frame())["deviceWidth"]) != width:
                            assert seen == shown, (seen, shown, width)
                        shown = width
                        # The agent's screenshot still works mid-screencast, and the pane keeps streaming after it.
                        with tempfile.TemporaryDirectory() as folder:
                            shot = f"{folder}/agent.jpg"
                            assert not (await owner.run(thread_id, ("screenshot", shot), session="existing")).startswith("Error:")
                            assert os.path.getsize(shot) > 0
                        while not frames.empty():
                            frames.get_nowait()
                        await browser_cdp.dispatch_mouse_event(endpoint, {
                            "eventType": "mouseMoved", "x": 30 + width % 7, "y": 24, "button": "none", "clickCount": 0})
                        # A page change after the screenshot still reaches the pane, and the screenshot's
                        # temporary capture size never does.
                        assert (await next_frame())["deviceWidth"] == width
                finally:
                    browser_pane_state.screencast_ended(thread_id, "pane", cast)
    finally:
        await owner.close_thread(thread_id)
