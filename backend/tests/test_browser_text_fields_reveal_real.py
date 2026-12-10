"""A tapped field cut by the view is eased into it on real Chrome: no jump, done within motion.md's 400 ms for a scroll to a
target, and at once for a viewer who asked for reduced motion.

Runs only when CORSIA_TEST_CHROME names a Chrome or Chromium binary, like test_browser_frame_password_real, whose headless
Chrome it reuses. Each page logs where it is scrolled on every animation frame, so a test reads the scroll as it was drawn.
"""
import asyncio
import json
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
import websockets

from host_access import browser_cdp, browser_field_reveal, browser_text_fields
from tests.test_browser_frame_password_real import CHROME, _chrome, _until

pytestmark = pytest.mark.skipif(not CHROME, reason="set CORSIA_TEST_CHROME to a Chrome binary")

# Headless Chrome settles its view size a moment after the page loads, so each page's `place` puts its fields once the
# test has seen the size hold. Each frame then logs [time, page scroll, the box's scroll, the note's own scroll].
_LOG = ("<script>window.__log = []; window.__row = (t) => { const box = document.getElementById('box'), note = document.getElementById('f');"
        " return [t, scrollY, box ? box.scrollTop : 0, note && note.localName === 'textarea' ? note.scrollTop : 0]; };"
        " const tick = (t) => { __log.push(__row(t)); if (__log.length < 2000) requestAnimationFrame(tick); }; requestAnimationFrame(tick);</script>")
_FIELD = "position:absolute; left:10px; width:160px; margin:0; border:0; padding:0"
_PAGES = {
    # A field 12 px past the view's bottom: 20 px to show it with the gap (the review's short reveal).
    "/short.html": f"<body style='margin:0; height:3000px'><input id=f style='{_FIELD}; height:24px'>"
                   "<script>window.place = () => { f.style.top = (innerHeight - 12) + 'px'; }</script>",
    # A 300 px note 280 px above the view's top once the page is scrolled 400 px: a 280 px reveal upwards.
    "/long.html": f"<body style='margin:0; height:3000px'><textarea id=f style='{_FIELD}; top:120px; height:300px'></textarea>"
                  "<script>window.place = () => scrollTo(0, 400)</script>",
    # A note at the bottom of a scrolling box that fills the view; the page itself doesn't scroll. The note's own lines are
    # scrolled 50 px down and must stay so.
    "/box.html": "<body style='margin:0; overflow:hidden'><div id=box style='position:relative; height:100vh; overflow:auto'>"
                 f"<div style='height:3000px'></div><textarea id=f style='{_FIELD}; height:60px'></textarea></div>"
                 "<script>window.place = () => { f.textContent = 'line\\n'.repeat(40); f.style.top = (innerHeight - 30) + 'px'; f.scrollTop = 50; }</script>",
    # A field in a cross-origin frame (run out of process) whose top 60 px show: the field ends 14 px past the view's bottom,
    # and the frame's own page can't scroll, so the page around the frame moves 22 px.
    "/framed.html": "<body style='margin:0; height:3000px'><iframe id=frame style='position:absolute; left:0; width:300px; height:100px;"
                    " border:0'></iframe><script>window.place = () => { const frame = document.getElementById('frame');"
                    " frame.style.top = (innerHeight - 60) + 'px'; frame.onload = () => { window.framed = true; };"
                    " frame.src = FRAME + '/inner.html'; }</script>",
    "/inner.html": f"<body style='margin:0'><input id=f style='{_FIELD}; top:50px; height:24px'></body>",
}


@contextmanager
def _site():
    """Every page on 127.0.0.1 and the framed page's frame on localhost: two sites, so Chrome runs the frame out of process."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler protocol name
            body = _PAGES.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            page = (body or "").replace("FRAME", json.dumps(f"http://localhost:{self.server.server_port}"))
            self.wfile.write((page + (_LOG if body and self.path != "/inner.html" else "")).encode())

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


async def _eval(endpoint: str, expression: str):
    async with browser_cdp.CdpClient(endpoint) as cdp:
        result = await cdp.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
    return result["result"].get("value")


async def _tap(endpoint: str, x: float, y: float) -> None:
    for kind in ("mousePressed", "mouseReleased"):
        await browser_cdp.dispatch_mouse_event(endpoint, {"eventType": kind, "x": x, "y": y, "button": "left", "clickCount": 1})


@asynccontextmanager
async def _opened(name: str):
    """The page loaded at a view size that holds, its fields placed for it, drawing as a pane's screencast makes it draw
    (headless Chrome draws a still page only when something asks for frames): (endpoint, width, height)."""
    with _site() as site, _chrome(f"{site}/{name}.html") as page:
        seen: list[object] = []

        async def settled():
            seen.append(await _eval(page, "document.readyState === 'complete' && [innerWidth, innerHeight]"))
            return seen[-1] if len(seen) >= 3 and seen[-1] and seen[-1] == seen[-2] == seen[-3] else None

        width, height = await _until(settled)
        await _eval(page, "place()")
        # A loaded host can take longer than the sleep below to load the framed page's frame; a tap before that hits no field.
        await _until(lambda: _eval(page, "!document.getElementById('frame') || window.framed === true || null"))
        async with websockets.connect(page, max_size=2**25) as socket:
            async def ack() -> None:
                async for raw in socket:
                    message = json.loads(raw)
                    if message.get("method") == "Page.screencastFrame":
                        await socket.send(json.dumps({"id": 2, "method": "Page.screencastFrameAck",
                                                      "params": {"sessionId": message["params"]["sessionId"]}}))

            await socket.send(json.dumps({"id": 1, "method": "Page.startScreencast", "params": {"format": "jpeg", "quality": 30}}))
            acking = asyncio.create_task(ack())
            try:
                await asyncio.sleep(0.5)  # The framed page's frame loads, too.
                yield page, width, height
            finally:
                acking.cancel()
                await asyncio.gather(acking, return_exceptions=True)


def _motion(log: list, column: int) -> dict:
    """The drawn scroll positions in `column`: the total move, the largest one-frame step, how many frames it moved in, how
    long it moved (from the frame before it started), the longest gap between those frames (how finely the host's drawing
    can time it), and each step as (ms, px) for a failure's message."""
    values = [row[column] for row in log]
    times = [row[0] for row in log]
    moving = [index for index in range(1, len(values)) if values[index] != values[index - 1]]
    if not moving:
        return {"total": 0, "step": 0, "frames": 0, "ms": 0, "gap": 0, "steps": []}
    first, last = moving[0], moving[-1]
    return {"total": values[last] - values[first - 1], "step": max(abs(values[i] - values[i - 1]) for i in moving),
            "frames": len(moving), "ms": times[last] - times[first - 1],
            "gap": max(times[i] - times[i - 1] for i in range(first, last + 1)),
            "steps": [(round(times[i] - times[first - 1]), values[i] - values[i - 1]) for i in moving]}


async def _reveal(page: str, width: float, height: float, mode: str, tap: tuple[float, float]):
    """Tap, then the reveal's read: the boxes it reports and every drawn frame from just before it to just after."""
    await _tap(page, *tap)
    # The log starts where the page is now, even if the host draws no frame before the reveal moves it.
    await _eval(page, "__log.length = 0; __log.push(__row(performance.now())); 0")
    fields, _focused = await browser_text_fields.probe_fields(page, width, height, mode)
    # The read returns as the ease starts. Once it has surely ended, the log ends with the first frame drawn after that,
    # however late the host draws it, and a plain read finds the focused field where the reveal's read said it would end.
    await asyncio.sleep(browser_field_reveal.REVEAL_SECONDS)
    ended = await _eval(page, "performance.now()")
    log = await _until(lambda: _eval(page, f"__log[__log.length - 1][0] > {ended} ? __log : null"), 5)
    after, _focused = await browser_text_fields.probe_fields(page, width, height)
    assert {key: pytest.approx(value, abs=1) for key, value in _focused_box(fields).items()} == _focused_box(after)
    return fields, log


def _focused_box(fields: list[dict]) -> dict:
    return {key: value for key, value in _focused(fields).items() if key in ("x", "y", "width", "height")}


def _focused(fields: list[dict]) -> dict:
    return next(field for field in fields if field.get("focused"))


def _eased(motion: dict) -> None:
    """Over several drawn frames, no one frame carrying half the move, lasting over 150 ms (the last pixel can land well
    before --dur-drawer's 320 ms ends) and inside motion.md's 400 ms, read to the host's frame timing: how many frames a
    person sees depends on how fast the host draws, and a loaded host draws fewer and later."""
    assert motion["frames"] >= 3 and motion["step"] <= abs(motion["total"]) / 2, motion["steps"]
    assert 150 <= motion["ms"] <= 400 + motion["gap"], f'{motion["steps"]} in {motion["ms"]} ms'


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["short", "long"])
async def test_a_cut_field_is_eased_into_view_with_no_jump_and_within_400_ms(name):
    async with _opened(name) as (page, width, height):
        fields, log = await _reveal(page, width, height, "smooth", (40, height - 6) if name == "short" else (40, 10))
    motion = _motion(log, 1)
    field = _focused(fields)
    if name == "short":
        assert motion["total"] == pytest.approx(20, abs=1) and field["y"] + field["height"] + 8 == pytest.approx(height, abs=1)
    else:
        assert motion["total"] == pytest.approx(-280, abs=1) and field["y"] == pytest.approx(0, abs=1)
    _eased(motion)


@pytest.mark.asyncio
async def test_reduced_motion_moves_the_page_at_once_for_the_panes_crossfade_to_hide():
    async with _opened("short") as (page, width, height):
        fields, log = await _reveal(page, width, height, "instant", (40, height - 6))
    motion = _motion(log, 1)
    assert motion["frames"] == 1 and motion["total"] == pytest.approx(20, abs=1)
    assert _focused(fields)["y"] + 24 + 8 == pytest.approx(height, abs=1)


@pytest.mark.asyncio
async def test_a_note_in_a_scrolling_box_moves_the_box_and_keeps_its_own_lines():
    async with _opened("box") as (page, width, height):
        fields, log = await _reveal(page, width, height, "smooth", (40, height - 10))
    box, note, root = _motion(log, 2), _motion(log, 3), _motion(log, 1)
    assert box["total"] == pytest.approx(38, abs=1) and note["frames"] == 0 and root["frames"] == 0 and log[-1][3] == 50
    _eased(box)
    field = _focused(fields)
    assert field["y"] + field["height"] + 8 == pytest.approx(height, abs=1)


@pytest.mark.asyncio
async def test_a_field_in_a_cross_origin_frame_eases_the_page_around_the_frame():
    async with _opened("framed") as (page, width, height):
        fields, log = await _reveal(page, width, height, "smooth", (40, height - 5))
    motion = _motion(log, 1)
    assert motion["total"] == pytest.approx(22, abs=1)
    _eased(motion)
    field = _focused(fields)
    assert field["y"] + field["height"] + 8 == pytest.approx(height, abs=1)


@pytest.mark.asyncio
async def test_the_persons_wheel_mid_reveal_stops_it_where_it_is():
    async with _opened("long") as (page, width, height):
        await _tap(page, 40, 10)
        await browser_text_fields.probe_fields(page, width, height, "smooth")
        # The read returned as the ease started; the wheel comes in the middle of it.
        await asyncio.sleep(0.15)
        await browser_cdp.dispatch_mouse_event(page, {"eventType": "mouseWheel", "x": 200, "y": 200, "deltaX": 0, "deltaY": 120})
        await asyncio.sleep(0.3)
        # Left to itself the reveal ends at 120; the wheel stopped it on the way and scrolled down from there.
        assert await _eval(page, "scrollY") > 140


