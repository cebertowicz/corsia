"""A sign-in form in a frame of the page's own site, on real Chrome: found, offered, filled and settled like one in the page.

Chrome runs such a frame in the page's own process, so one session reaches the page and every frame of its site.
Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary (as test_browser_frame_password_real.py). CI runs
this file in browser-native.yml.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest

import infra.saved_login_fills as fills
from host_access import browser_cdp, browser_control, browser_dom_write, browser_login_capture as capture
from host_access import browser_login_fill as login_fill, browser_pane, browser_step_lifecycle, browser_steps
from host_access.browser_session_state import BrowserSessionError
from infra import saved_logins
from tests.test_browser_frame_password_real import CHROME, _chrome, _until
from tests.test_browser_login_clipped_real import (  # noqa: F401 - clipped is a fixture
    ACCOUNT, MARKER, WRONG, _Owner, _agent_fill, _granted, clipped)
from tests.test_browser_login_frames_real import LOGIN, _probe
from tests.test_browser_person_step import THREAD, plan  # noqa: F401 - plan is a fixture

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not CHROME, reason="set CORSIA_TEST_CHROME to a Chrome binary")]

BOX = '<input id="pw" type="password" style="width:120px; height:24px">'
SIZE = "width:400px;height:200px;border:0"
CLIP = '<div style="height:0; overflow:hidden">{}</div>'


def _frame(src: str, style: str = "") -> str:
    return f"<iframe src='{src}' style='{SIZE};{style}'></iframe>"


def _shadow(markup: str, mode: str = "closed") -> str:
    return f"<div id=h></div><script>h.attachShadow({{mode: '{mode}'}}).innerHTML = {json.dumps(markup)}</script>"


# What the frames below hold. OTHER is another site, which Chrome runs in its own process.
INSIDE = {
    "/box": BOX, "/empty": "<p>Nothing to sign in to</p>", "/box-clipped": CLIP.format(BOX), "/shadow": _shadow(BOX),
    "/shadow-clipped": CLIP.format(_shadow(BOX)), "/around": _frame("/box"), "/around-other": _frame("OTHER/box"),
    "/around-clipped": CLIP.format(_frame("/box")),
}
# Each page, and whether the person can see its one password box.
PAGES = {
    "/top": (BOX, True),
    "/own": (_frame("/box"), True),
    "/own-second": (_frame("/empty") + _frame("/box"), True),
    "/own-srcdoc": (f"<iframe srcdoc='{BOX}' style='{SIZE}'></iframe>", True),
    "/own-shadow": (_frame("/shadow"), True),
    "/own-in-own": (_frame("/around"), True),
    "/own-in-shadow": (_shadow(_frame("/box"), "open"), True),
    "/other": (_frame("OTHER/box"), True),
    "/own-in-other": (_frame("OTHER/around"), True),
    "/other-in-own": (_frame("/around-other"), True),
    "/top-shadow-clipped": (CLIP.format(_shadow(BOX)), False),
    "/own-box-clipped": (_frame("/box-clipped"), False),
    "/own-shadow-clipped": (_frame("/shadow-clipped"), False),
    "/own-clipped": (CLIP.format(_frame("/box")), False),
    "/own-transparent": (_frame("/box", "opacity:0"), False),
    "/own-in-clipped-shadow": (CLIP.format(_shadow(_frame("/box"))), False),
    "/own-in-own-inner-clipped": (_frame("/around-clipped"), False),
    "/own-in-own-outer-clipped": (CLIP.format(_frame("/around")), False),
}
# What the page's button does to its box: the box turns to text, or a new text box with the same value takes its place.
SHOW = {
    "same": "pw.type = 'text'",
    "swap": "const plain = document.createElement('input'); plain.id = 'plain'; plain.value = pw.value; pw.replaceWith(plain)",
}
FIELD = "position:absolute; left:10px; top:10px; width:200px; height:60px; margin:0; box-sizing:border-box"
FIELDS = {"input": f'<input id="t" style="{FIELD}">', "textarea": f'<textarea id="t" style="{FIELD}"></textarea>',
          "select": f'<select id="t" style="{FIELD}"><option>first<option>second</select>'}


def _pages() -> dict[str, str]:
    pages = {**INSIDE, **{path: markup for path, (markup, _shown) in PAGES.items()}}
    for kind, change in SHOW.items():
        pages[f"/sign-in-{kind}"] = (f"{BOX}<input id=show type=checkbox style='width:24px; height:24px'><script>"
                                     f"show.addEventListener('change', () => {{ {change}; }})</script>")
        pages[f"/show-{kind}"] = _frame(f"/sign-in-{kind}")
    for kind, markup in FIELDS.items():
        pages[f"/field-{kind}"] = markup
        # The frame starts close to the page's corner, so a box measured from the frame's corner still meets the field.
        pages[f"/near-{kind}"] = _frame(f"/field-{kind}", "position:absolute; left:12px; top:12px")
    pages.update({"/login": LOGIN, "/login-own": _frame("/login"), "/login-clipped": CLIP.format(_frame("/login")),
                  "/login-transparent": _frame("/login", "opacity:0")})
    return pages


@contextmanager
def _site():
    pages = _pages()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            other = f"http://localhost:{self.server.server_port}"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"<!doctype html><body style='margin:0'>{pages.get(self.path, '')}".replace("OTHER", other).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


async def _loaded(endpoint: str, url: str) -> bool | None:
    """The page at `url` with every frame in it: a page's load waits for its frames."""
    async with browser_cdp.CdpClient(endpoint) as cdp:
        answer = await cdp.call("Runtime.evaluate", returnByValue=True,
                                expression=f"location.href === {json.dumps(url)} && document.readyState === 'complete'")
    return True if answer["result"].get("value") is True else None


async def _in_frame(endpoint: str, expression: str) -> object:
    """The expression's value in the page's one frame, which the page can reach: they share an origin."""
    async with browser_cdp.CdpClient(endpoint) as cdp:
        answer = await cdp.call("Runtime.evaluate", returnByValue=True, expression=f"frames[0].eval({json.dumps(expression)})")
    assert "exceptionDetails" not in answer, answer
    return answer["result"].get("value")


async def test_a_password_box_shows_only_when_every_frame_around_it_does():
    with _site() as site, _chrome(f"{site}/empty") as endpoint:
        answers = {}
        for path in PAGES:
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call("Page.navigate", url=site + path)
            await _until(lambda url=site + path: _loaded(endpoint, url))
            answers[path] = len((await browser_cdp.page_password_probe(endpoint, {})).shown_nodes)
    assert answers == {path: int(shown) for path, (_markup, shown) in PAGES.items()}


@pytest.mark.parametrize("change", list(SHOW))
@pytest.mark.parametrize("presses", ["person", "agent"])
async def test_a_sign_in_in_an_own_site_frame_is_the_persons(plan, monkeypatch, presses, change):  # noqa: F811
    """The step opens before anything is typed. It holds while that box is there, as text too; once the page has put
    another in its place, the page stays restricted."""
    with _site() as site, _chrome(f"{site}/show-{change}") as endpoint:
        async def probe(known):
            return await browser_cdp.page_password_probe(endpoint, known)

        async def page_endpoint(*_args):
            return endpoint

        async def agent(*command):
            return await browser_control.check_page_access(THREAD, probe, command, session="session-one")

        monkeypatch.setattr(browser_pane, "session_identity", lambda _thread: "session-one")
        monkeypatch.setattr(browser_pane, "_page_endpoint", page_endpoint)
        # Only the agent's own check settles the step; a timed one could fall in the middle of the change.
        monkeypatch.setattr(browser_step_lifecycle, "REPROBE_EVERY", 60)
        monkeypatch.setattr(browser_step_lifecycle, "REPROBE_AFTER_INPUT", 60)
        browser_control.pane_connected(THREAD, "pane", None, probe, session=lambda: "session-one")
        await _until(lambda: _loaded(endpoint, f"{site}/show-{change}"))
        with pytest.raises(BrowserSessionError, match="asks for a password"):
            await agent("snapshot", "-i")
        assert browser_steps.password_step(THREAD) is not None

        async def person(kind, event):
            await browser_pane.before_person_input(THREAD, kind, event, "pane")
            send = browser_cdp.dispatch_mouse_event if kind == "input_mouse" else browser_cdp.dispatch_key_event
            await send(endpoint, event)
            browser_control.person_input(THREAD)

        async def press(element):
            at = await _in_frame(endpoint, f"(() => {{ const b = {element}.getBoundingClientRect();"
                                " return {x: b.x + b.width / 2, y: b.y + b.height / 2}; })()")
            for kind, button, count in (("mouseMoved", "none", 0), ("mousePressed", "left", 1), ("mouseReleased", "left", 1)):
                await person("input_mouse", {"eventType": kind, **at, "button": button, "clickCount": count})

        await press("pw")
        for kind in ("keyDown", "keyUp"):
            await person("input_keyboard", {"eventType": kind, "key": "q", "code": "KeyQ", "keyCode": 81,
                                            "text": "q" if kind == "keyDown" else "", "modifiers": 0})
        assert await _in_frame(endpoint, "pw.value") == "q"

        async def all_refused():
            for command in (("snapshot",), ("snapshot", "-i"), ("screenshot", "shot.png"), ("click", "#show")):
                with pytest.raises(BrowserSessionError, match="asks for a password"):
                    await agent(*command)

        await all_refused()
        if presses == "agent":
            return
        await press("show")
        assert await _in_frame(endpoint, "(document.getElementById('plain') || pw).type") == "text"
        if change == "same":
            await all_refused()
            return
        for command in (("snapshot",), ("snapshot", "-i")):
            assert (await agent(*command)).filled_field_visit
        with pytest.raises(BrowserSessionError, match="until you open another page or reload"):
            await agent("screenshot", "shot.png")


@pytest.mark.parametrize(("path", "read"), [("/login-own", True), ("/login-clipped", False), ("/login-transparent", False)])
async def test_a_login_is_offered_from_an_own_site_frame_only_while_it_shows(monkeypatch, path, read):
    capture._reset_for_tests()
    with _site() as site, _chrome(site + path) as endpoint:
        monkeypatch.setattr(capture, "_secure_site", lambda origin: origin == site)
        await _until(lambda: _loaded(endpoint, site + path))
        await _in_frame(endpoint, f"user.value = {json.dumps(ACCOUNT)}; pw.value = {json.dumps(MARKER)}")
        probe = await _until(lambda: _probe(endpoint))
        found = await capture._submit(THREAD, endpoint, SimpleNamespace(nodes=probe.visible_nodes))
    capture._reset_for_tests()
    assert found == ((site, ACCOUNT, MARKER) if read else None)


async def test_a_refused_saved_password_in_an_own_site_frame_marks_the_login_out_of_date(clipped, monkeypatch):  # noqa: F811
    """The site refuses the password and keeps its box shown and empty, so the fill is never taken for a sign-in."""
    top, _other, posts = clipped
    monkeypatch.setattr(fills, "_approvals", {})
    login = _granted(top, WRONG)
    with _chrome(f"{top}/own.html") as endpoint:
        status = await _agent_fill(endpoint, f"{top}/signin.html", login)
    await login_fill._result(_Owner(), "clipped-thread", login, status)
    assert posts == [{"user": [ACCOUNT], "pw": [WRONG]}]
    assert status == "rejected"
    assert saved_logins.get_login(login.id).status == saved_logins.STATUS_OUT_OF_DATE


@pytest.mark.parametrize("kind", list(FIELDS))
async def test_a_field_near_the_corner_of_an_own_site_frame_takes_the_agents_value(kind):
    async def box_only(args, _timeout=10):
        """agent-browser's answer for a box in a frame: measured from the frame's own corner."""
        data = {"x": 10, "y": 10, "width": 200, "height": 60} if args[:2] == ("get", "box") else {}
        return SimpleNamespace(stdout=json.dumps({"success": True, "data": data}), stderr="", returncode=0)

    with _site() as site, _chrome(f"{site}/near-{kind}") as endpoint:
        await _until(lambda: _loaded(endpoint, f"{site}/near-{kind}"))
        command = ("select" if kind == "select" else "fill", "@e1", "second")
        assert await browser_dom_write.shared_action(box_only, endpoint, command) == "ok"
        assert await _in_frame(endpoint, "t.value") == "second"
