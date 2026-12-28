"""Explicit real-native job: no provider calls and no browser sandbox bypass.

Select with CORSIA_NATIVE_BROWSER_TEST=1 and absolute binary/Chrome paths.
Generic integration suites do not install or launch this optional native dependency.
"""
import asyncio
from contextlib import AsyncExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sys
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import psutil
import pytest
from host_access import browser_cdp, browser_cli, browser_control, browser_pane, browser_screencast
from host_access import browser_identity as identity
from host_access.browser_session_commands import SESSION_RESTARTED
from host_access.browser_sessions import BrowserSessionError, BrowserSessionOwner
from ws import browser_clipboard, browser_stream
from ws.browser_frames import PaneFrames
from tests.browser_native_window import PHASE_SECONDS, wait_for_headed_window, wait_for_window_map

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    os.environ.get('CORSIA_NATIVE_BROWSER_TEST') != '1', reason='explicit native-browser job only',
)]

# The run's first Chrome launch on a cold hosted runner once took 32.7 s, past run()'s 30 s
# default; later launches take seconds. Warm it once so no test's own budget pays for it.
# Best effort, tried once: a Chrome that cannot launch fails in the tests that cover it.
COLD_START_SECONDS = 90.0
_warmed: list[bool] = []


@pytest.fixture
async def native_owner(monkeypatch, tmp_path):
    binary = Path(os.environ['CORSIA_NATIVE_BROWSER_BINARY']).resolve(strict=True)
    chrome = Path(os.environ['CORSIA_NATIVE_CHROME_BINARY']).resolve(strict=True)
    assert os.geteuid() != 0, 'native browser smoke must run as an ordinary user'
    for key in tuple(os.environ):
        if key.startswith('AGENT_BROWSER_'):
            monkeypatch.delenv(key)
    # Stock native adds --no-sandbox merely when CI exists. Removing this
    # process-local hint preserves Chrome's sandbox; never weaken host policy.
    monkeypatch.delenv('CI', raising=False)
    config = tmp_path / 'agent-browser.json'
    config.write_text('{}')
    monkeypatch.setenv('AGENT_BROWSER_CONFIG', str(config))
    monkeypatch.setenv('AGENT_BROWSER_EXECUTABLE_PATH', str(chrome))
    monkeypatch.setenv('AGENT_BROWSER_PROFILE', str(tmp_path / 'chrome-profile'))
    owner = BrowserSessionOwner(namespace='corsia-test', binary=str(binary))
    assert owner.socket_dir.parent == identity.default_socket_root()
    try:
        if not _warmed:
            _warmed.append(True)
            await owner.run('native-warm-up', ['open', 'about:blank'], timeout=COLD_START_SECONDS)
            await owner.close_thread('native-warm-up')
        yield owner
    finally:
        await owner.shutdown()
        assert owner.live_count() == 0
        if owner.socket_dir.exists():
            shutil.rmtree(owner.socket_dir)


async def test_display_secret_and_sign_in_are_distinguished_in_chrome(native_owner):
    thread_id = 'native-display-secret'
    assert not (await native_owner.run(thread_id, ['open', 'about:blank'])).startswith('Error:')
    endpoint = await native_owner.page_endpoint(thread_id)
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <div><input type="password" value="fixture" readonly></div>
          <div><div><input type="password" value="fixture"></div><div><button>Show</button><button>Regenerate</button></div></div>`""")
    assert not (await browser_cdp.page_password_probe(endpoint, {})).visible_nodes
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <form><input type="email"><div><input type="password" value="fixture" readonly>
          <button type="button" aria-label="Show password">Show</button></div><button>Sign in</button></form>`""")
    assert len((await browser_cdp.page_password_probe(endpoint, {})).visible_nodes) == 1
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <div><input type="password" value="fixture"><button>Show</button></div>`""")
    assert not (await browser_cdp.page_password_probe(endpoint, {})).visible_nodes
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <div><input type="password"><button>Show password</button><div role="button">Next</div></div>`""")
    assert len((await browser_cdp.page_password_probe(endpoint, {})).visible_nodes) == 1
    async with browser_cdp.CdpClient(endpoint) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <div><input type="password" readonly onfocus="this.readOnly=false"><button>Sign in</button></div>`""")
    assert len((await browser_cdp.page_password_probe(endpoint, {})).visible_nodes) == 1


async def test_a_filled_pages_snapshot_hides_each_value_and_name_that_repeats_it_in_chrome(native_owner, monkeypatch):
    """Chrome names a table cell and a label's checkbox after what the fields inside them hold."""
    thread_id = 'native-filled-names'
    assert not (await native_owner.run(thread_id, ['open', 'about:blank'])).startswith('Error:')
    async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread_id)) as cdp:
        await cdp.call('Runtime.evaluate', expression="""document.body.innerHTML = `
          <table><tr><td>Email</td><td><input value="Typed1"></td></tr></table>
          <table border="1"><tr><th>User name</th><td><input value="Typed2"></td></tr>
          <tr><th>Notes</th><td><textarea>Typed3&#10;Typed4&#10;- Typed6&#10;- buy Typed7</textarea>
          <button>Save note</button></td></tr>
          <tr><th>Draft</th><td><div contenteditable>Typed8<br>- see <a href="#rules">rules</a> Typed9</div><button>Save draft</button></td></tr>
          <tr><th>Code</th><td>${[7, 1, 7].map(digit => `<input size="1" value="${digit}">`).join('')}</td></tr></table>
          <label><input type="checkbox">Send <input value="Typed5"> copies</label><button>Sign in</button>`""")
    # A page that isn't restricted prints them all.
    shown = await native_owner.run(thread_id, ['snapshot'], session='existing', notice=False)
    assert re.search(r'cell "Typed2"', shown) and re.search(r'checkbox "Send Typed5 copies"', shown), shown
    monkeypatch.setattr(browser_control.browser_step_lifecycle, 'finished_visit', lambda *_: True)
    for args in (['snapshot'], ['snapshot', '-i']):
        hidden = await native_owner.run(thread_id, args, session='existing', notice=False)
        assert 'Typed' not in hidden and not re.search(r'cell "7', hidden), hidden
        assert all(f'"{name}"' in hidden for name in ('Sign in', 'User name', 'Save note', 'Draft', 'Save draft', 'Code')), hidden
    # The checkbox lost its name, not its ref.
    checkbox = re.search(r'- checkbox \[name hidden\] \[checked=false, ref=(e\d+)\]', hidden)
    assert checkbox, hidden
    pressed = await native_owner.run(thread_id, ['click', f'@{checkbox[1]}'], session='existing', notice=False)
    assert not pressed.startswith('Error:'), pressed
    async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread_id)) as cdp:
        checked = await cdp.call('Runtime.evaluate', expression="document.querySelector('[type=checkbox]').checked")
    assert checked['result']['value'] is True


async def test_get_text_on_a_filled_page_reads_a_heading_and_refuses_editable_areas_in_chrome(native_owner, monkeypatch):
    """The area, an element in it, a cell around it, one in a frame, four in closed shadow roots, and design mode.

    A textarea counts when it has text of its own: alone, held by a cell or a hidden section, in a frame, in a closed root.
    """
    framed = b'<h2>Framed title</h2><div contenteditable><h3>Framed note</h3></div><textarea aria-label="Framed area">Typed</textarea>'

    async def serve(reader, writer):
        body = framed if b' /framed ' in await reader.readuntil(b'\r\n\r\n') else b'<p>Page</p>'
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s' % (len(body), body))
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def get_text(shown, line):
        ref = re.search(line + r'.*?ref=(e\d+)', shown)
        assert ref, shown
        return await native_owner.run(thread_id, ['get', 'text', f'@{ref[1]}'], session='existing', notice=False)

    thread_id = 'native-editable-text'
    server = await asyncio.start_server(serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    try:
        assert not (await native_owner.run(thread_id, ['open', f'http://127.0.0.1:{port}/'])).startswith('Error:')
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread_id)) as cdp:
            made = await cdp.call('Runtime.evaluate', awaitPromise=True, expression="""new Promise((done) => {
              document.body.innerHTML = `<h1>Page title</h1>
              <div contenteditable role="textbox" aria-label="Note">Typed <b role="heading" aria-level="3">Inner</b></div>
              <table border="1"><tr><th>Plain</th><td>Cell <p contenteditable>Typed</p></td></tr></table>
              <div><p-1 style="display: contents"></p-1></div>
              <section style="position: relative; width: 300px; height: 60px"><p-2 style="display: contents"></p-2></section>
              <section style="position: relative; width: 300px; height: 60px"><p-3 style="position: absolute; left: 0; top: 0"></p-3></section>
              <p-0></p-0>
              <textarea aria-label="Kept area" class="kept"></textarea>
              <table border="1"><tr><td aria-label="Holder"><textarea class="kept"></textarea></td>
              <td aria-label="Form"><form>Sign in <textarea id="token" style="display: none"></textarea></form></td></tr></table>
              <section aria-label="Hidden later"><textarea class="kept"></textarea></section>
              <iframe width="400" height="200"></iframe><div style="height: 3000px"></div><h2>Far title</h2>`;
              document.querySelector('p-0').attachShadow({mode: 'open'}).innerHTML = '<div><p-4 style="display: contents"></p-4></div>';
              for (const at of [1, 2, 3, 4]) {
                const host = (at === 4 ? document.querySelector('p-0').shadowRoot : document).querySelector(`p-${at}`);
                const place = at === 2 || at === 3 ? 'position: absolute; left: 0; top: 0; width: 300px; height: 60px' : '';
                host.attachShadow({mode: 'closed'}).innerHTML =
                  `<div contenteditable role="textbox" aria-label="Closed ${at}" style="${place}">Typed</div><h2>Beside ${at}</h2>`
                  + (at === 1 ? '<textarea aria-label="Closed area">Typed</textarea>' : '');
              }
              for (const area of document.querySelectorAll('.kept')) area.value = area.defaultValue = 'Typed';
              document.querySelector('#token').value = 'Set by the page';
              const frame = document.querySelector('iframe');
              frame.onload = () => done(true);
              frame.src = 'http://localhost:%d/framed';
            })""" % port)
            assert 'exceptionDetails' not in made, made
        shown = await native_owner.run(thread_id, ['snapshot'], session='existing', notice=False)
        # A page that isn't restricted reads them all.
        assert 'Typed' in await get_text(shown, 'textbox "Note"')
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread_id)) as cdp:
            await cdp.call('Runtime.evaluate', expression="document.querySelector('[aria-label=\"Hidden later\"]').style.visibility = 'hidden'")
        monkeypatch.setattr(browser_control.browser_step_lifecycle, 'finished_visit', lambda *_: True)
        for line, text in (('heading "Page title"', 'Page title'), ('rowheader "Plain"', 'Plain'), ('cell "Form"', 'Sign in'),
                           ('heading "Framed title"', 'Framed title'), ('heading "Far title"', 'Far title'),
                           *((f'heading "Beside {at}"', f'Beside {at}') for at in range(1, 5))):
            assert text in await get_text(shown, line)
        for line in ('textbox "Note"', 'heading "Inner"', '- cell ', r'paragraph (?=.*editable)', 'heading "Framed note"',
                     'textbox "Kept area"', 'cell "Holder"', 'region "Hidden later"', 'textbox "Framed area"', 'textbox "Closed area"',
                     *(f'textbox "Closed {at}"' for at in range(1, 5))):
            with pytest.raises(BrowserSessionError, match='get text is refused'):
                await get_text(shown, line)
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread_id)) as cdp:
            await cdp.call('Runtime.evaluate', expression="document.designMode = 'on'")
        with pytest.raises(BrowserSessionError, match='get text is refused'):
            await get_text(shown, 'heading "Page title"')
    finally:
        server.close()
        await server.wait_closed()


async def test_pane_open_is_the_stock_clients_current_page(native_owner, monkeypatch):
    async def serve(reader, writer):
        # Read the whole request first: closing with unread bytes resets the connection instead.
        await reader.readuntil(b'\r\n\r\n')
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\nConnection: close\r\n\r\nBrowser test')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(serve, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    url = f'http://127.0.0.1:{port}/'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    try:
        opened = await browser_pane.open_url('native-pane-open', url)
        assert not opened.startswith('Error:'), f'pane open={opened!r}'
        runtime = native_owner._sessions['native-pane-open']
        binding = runtime.record.binding
        assert binding is not None, f'pane open={opened!r}'
        # Read through the owner on the existing session only, so a relaunch fails instead of hiding a lost
        # binding. Like BrowserOpenTool, suppress the one-time notice before parsing get url.
        owner_url = await native_owner.run('native-pane-open', ['get', 'url'], session='existing', notice=False)
        binding_after_owner = (await native_owner._observe(runtime)).binding
        result = await native_owner._invoke(native_owner._session_argv(runtime, ['get', 'url']), timeout=30)
        binding_after_raw = (await native_owner._observe(runtime)).binding
        diagnostic = (f'pane open={opened!r}; agent get url={owner_url!r}; '
                      f'raw returncode={result.returncode}, stdout={result.stdout!r}, stderr={result.stderr!r}')
        assert browser_cli.json_object(owner_url).get('url') == url, diagnostic
        assert binding_after_owner == binding, diagnostic
        assert result.returncode == 0, diagnostic
        data = browser_cli.json_object(result.stdout).get('data', {})
        assert data.get('lifecycle', {}).get('reused') is True, diagnostic
        assert data.get('lifecycle', {}).get('launched') is False, diagnostic
        assert binding_after_raw == binding, diagnostic
        assert data.get('url') == url, diagnostic
    finally:
        server.close()
        await server.wait_closed()


async def test_native_open_outcome_remains_cleanable(native_owner):
    """Also useful on hosts whose Chrome fails: the actual owner must still close."""
    result = await native_owner.run('native-outcome', ['open', 'about:blank'])
    assert isinstance(result, str)
    record = native_owner._sessions['native-outcome'].record
    assert record.binding is not None
    await native_owner.close_thread('native-outcome')
    assert identity.session_absent(native_owner.socket_dir, record.session)
    assert native_owner.live_count() == 0
    await native_owner.shutdown()


async def test_native_visible_session_uses_the_headed_launch_option(native_owner):
    assert not (await native_owner.run(
        "native-visible", ["open", "about:blank"], show_window=True,
    )).startswith("Error:")
    runtime = native_owner._sessions["native-visible"]
    assert "--headed" in native_owner._session_argv(runtime, ["snapshot"])
    await native_owner.close_thread("native-visible")


async def test_native_browser_success_failure_close_and_reopen(native_owner, tmp_path):
    owner = native_owner
    assert not (await owner.run('native', ['open', 'about:blank'])).startswith('Error:')
    record = owner._sessions['native'].record
    children = await asyncio.to_thread(psutil.Process(record.pid).children, recursive=True)
    assert children, 'successful local browser must have an observable child'
    for child in children:
        try:
            assert '--no-sandbox' not in child.cmdline()
        except psutil.NoSuchProcess:
            continue
    await owner.run('native', ['eval', "document.body.innerHTML='<button>Native proof</button>'; 'ready'"])
    await asyncio.sleep(1.15)  # Stable startup sidecars must survive reuse.
    assert 'Native proof' in await owner.run('native', ['snapshot'])
    with pytest.raises(BrowserSessionError, match='HTTP, HTTPS or about:blank'):
        await owner.run('native', ['open', 'http://[invalid'])
    assert (await owner.run('native', ['open', 'http://127.0.0.1:1/'])).startswith('Error:')
    assert 'ready' in await owner.run('native', ['eval', "'ready'"])
    screenshot = tmp_path / 'native.png'
    assert not (await owner.run('native', ['screenshot', str(screenshot)])).startswith('Error:')
    assert screenshot.read_bytes().startswith(b'\x89PNG')
    await owner.close_thread('native')
    assert identity.session_absent(owner.socket_dir, record.session)
    assert not (await owner.run('native', ['open', 'about:blank'])).startswith('Error:')
    assert owner._sessions['native'].record.session != record.session
    await owner.close_thread('native')
    await owner.shutdown()
    await owner.shutdown()


async def test_native_browser_starts_fresh_once_a_slow_close_has_finished(native_owner, monkeypatch):
    """The real daemon acknowledges the close and exits on its own after the close stopped waiting (#5245)."""
    owner = native_owner
    assert not (await owner.run('native-slow', ['open', 'about:blank'])).startswith('Error:')
    old = owner._sessions['native-slow']
    daemon = psutil.Process(old.record.pid)

    async def out_of_time(_runtime):
        raise asyncio.TimeoutError

    with monkeypatch.context() as patched:
        patched.setattr(owner, '_wait_closed', out_of_time)
        with pytest.raises(BrowserSessionError) as slow:
            await owner.close_thread('native-slow')
    assert slow.value.recovery == 'pending' and owner._sessions['native-slow'] is old
    # Nothing here ends the daemon: it exits by itself, inside the owner's own limit for a close.
    await asyncio.to_thread(daemon.wait, owner.close_timeout)

    answer = await owner.run('native-slow', ['open', 'about:blank'])

    assert not answer.startswith('Error:') and SESSION_RESTARTED in answer
    assert owner._sessions['native-slow'].record.session != old.record.session
    assert identity.session_absent(owner.socket_dir, old.record.session)
    await owner.close_thread('native-slow')


async def test_native_launch_gives_pages_fake_capture_devices(native_owner):
    """The launched Chrome carries the switch and pages see its fake camera and microphone, with no permission asked.

    The hosted runner has no camera or microphone, so a video or audio input a page can list is Chrome's fake one.
    """
    async def serve(reader, writer):
        try:
            await reader.readuntil(b'\r\n\r\n')
        except asyncio.IncompleteReadError:
            writer.close()  # Chrome's speculative preconnect closes without sending a request.
            return
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 10\r\nConnection: close\r\n\r\nMedia test')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(serve, '127.0.0.1', 0)
    origin = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'
    thread = 'native-media'
    try:
        assert not (await native_owner.run(thread, ['open', f'{origin}/'])).startswith('Error:')
        record = native_owner._sessions[thread].record
        children = await asyncio.to_thread(psutil.Process(record.pid).children, recursive=True)
        command_lines = []
        for child in children:
            try:
                command_lines.append(child.cmdline())
            except psutil.NoSuchProcess:
                continue
        assert any('--use-fake-device-for-media-stream' in line for line in command_lines), command_lines
        # Listing devices asks for no permission; a granted getUserMedia would need a prompt or grant
        # this headless runner refuses, so the check stays on what the switch itself provides.
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread)) as cdp:
            result = await cdp.call('Runtime.evaluate', awaitPromise=True, returnByValue=True, expression="""
              navigator.mediaDevices.enumerateDevices().then(devices => devices.map(device => device.kind),
                                                             error => 'error: ' + error.name)""")
        kinds = result['result']['value']
        assert isinstance(kinds, list) and {'videoinput', 'audioinput'} <= set(kinds), kinds
    finally:
        await native_owner.close_thread(thread)
        server.close()
        await server.wait_closed()


async def test_native_headless_page_sees_a_desktop_screen(native_owner):
    """Headless Chrome reports an 800x600 screen unless told otherwise; no desktop display is that size (#3897)."""
    thread = 'native-screen'
    try:
        assert not (await native_owner.run(thread, ['open', 'about:blank'])).startswith('Error:')
        assert not native_owner._sessions[thread].record.show_window
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread)) as cdp:
            result = await cdp.call('Runtime.evaluate', returnByValue=True,
                                    expression='[screen.width, screen.height, outerWidth, outerHeight]')
        width, height, outer_width, outer_height = result['result']['value']
        assert [width, height] == [1920, 1080]
        if sys.platform == 'darwin':
            # The server launches Chrome here; its window keeps the size it had on the 800x600 screen.
            assert [outer_width, outer_height] == [756, 556]
    finally:
        await native_owner.close_thread(thread)


async def test_native_pane_fits_both_shapes_on_each_tab(native_owner, monkeypatch):
    thread, connection = 'native-fit', 'pane'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    assert not (await native_owner.run(thread, ('open', 'about:blank'))).startswith('Error:')
    previous_endpoint = None
    try:
        for tab in range(2):
            if tab:
                assert not (await native_owner.run(thread, ('tab', 'new'))).startswith('Error:')
                browser_pane.clear_page_endpoint(thread, connection)
            endpoint = await native_owner.page_endpoint(thread)
            if previous_endpoint is not None:
                assert endpoint != previous_endpoint
            previous_endpoint = endpoint
            for width, height in ((700, 1400), (1400, 500)):
                await browser_pane.match_pane(thread, browser_pane.PaneAppearance(width, height, 1, 'dark'))
                async with browser_cdp.CdpClient(endpoint) as cdp:
                    metrics = await cdp.call('Page.getLayoutMetrics')
                viewport = metrics['cssLayoutViewport']
                assert (viewport['clientWidth'], viewport['clientHeight']) == (width, height)
                frames = asyncio.Queue()
                cast = browser_screencast.PaneScreencast(endpoint, lambda message: frames.put_nowait(json.loads(message)))
                cast.capture_at(width, height)
                running = asyncio.create_task(cast.run())
                try:
                    frame = await asyncio.wait_for(frames.get(), 10)
                    assert frame['data']
                    assert (frame['metadata']['deviceWidth'], frame['metadata']['deviceHeight']) == (width, height)
                finally:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
    finally:
        browser_pane.clear_page_endpoint(thread, connection)


async def test_native_pane_open_writes_reach_targets_a_smooth_scroll_brings_into_view(native_owner, monkeypatch):
    """With the pane open at DPR 2, writes on off-screen targets wait for the smooth scroll to stop."""
    from host_access import browser_control
    thread = 'native-smooth'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', f'{base}/smooth'))).startswith('Error:')
        await browser_pane.match_pane(thread, browser_pane.PaneAppearance(700, 900, 2, 'light'))
        browser_control.pane_connected(thread, 'pane')
        try:
            async def page(expected, expression):
                # Mark the value so it is found in eval's rendered output whatever its framing.
                rendered = await native_owner.run(thread, ('eval', f"'value=' + {expression} + ';'"), session='existing')
                return f'value={expected};' in rendered

            # An in-flow link whose hit lands on its own child (#1612), then a field further down.
            assert await native_owner.run(thread, ('click', '#far'), session='existing') == 'ok'
            assert await page('far', 'document.title')
            await native_owner.run(thread, ('eval', 'scrollTo(0, 0)'), session='existing')
            assert await native_owner.run(thread, ('fill', '#search', 'appointments'), session='existing') == 'ok'
            assert await page('appointments', "document.querySelector('#search').value")
            # A target that is really covered is still refused.
            with pytest.raises(BrowserSessionError, match='another element covers it'):
                await native_owner.run(thread, ('click', '#under'), session='existing')
            assert await page('far', 'document.title')
        finally:
            browser_control.pane_disconnected(thread, 'pane')
            browser_pane.clear_page_endpoint(thread, 'pane')


@pytest.mark.parametrize('pane', ['closed', 'open'])
async def test_a_click_opens_a_link_that_wraps_around_a_blank_middle_in_chrome(native_owner, monkeypatch, pane):
    """The middle of the link's outline is on neither of its lines, on the page and in a frame.

    The page also has a frame that isn't displayed and a display: contents wrapper, neither of which has a box.
    """
    from host_access import browser_control
    thread = f'native-wrapped-link-{pane}'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    with popup_fixture() as base:
        for name, title in (('Read more', 'page link'), ('See all', 'frame link')):
            assert not (await native_owner.run(thread, ('open', f'{base}/wrapped'))).startswith('Error:')
            blank = await native_owner.run(thread, ('eval', 'blankMiddle()'), session='existing')
            assert 'true' in blank, blank
            snapshot = await native_owner.run(thread, ('snapshot', '-i'), session='existing')
            ref = re.search(rf'"{name}" \[ref=(e\d+)\]', snapshot)
            assert ref, snapshot
            if pane == 'open':
                await browser_pane.match_pane(thread, browser_pane.PaneAppearance(700, 900, 2, 'light'))
                browser_control.pane_connected(thread, 'pane')
            try:
                await native_owner.run(thread, ('click', '@' + ref.group(1)), session='existing')
                assert title in await native_owner.run(thread, ('get', 'title'), session='existing')
            finally:
                if pane == 'open':
                    browser_control.pane_disconnected(thread, 'pane')
                    browser_pane.clear_page_endpoint(thread, 'pane')


async def test_a_click_opens_a_wrapped_link_inside_a_frame_from_another_site_in_chrome(native_owner):
    from host_access.browser_dom_frames import walk_frames
    thread = 'native-wrapped-far-frame'

    async def title_becomes(expected):
        async with asyncio.timeout(10):
            while expected not in (said := await native_owner.run(thread, ('get', 'title'), session='existing')):
                assert not said.startswith('Error:'), said
                await asyncio.sleep(0.1)

    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', f'{base}/wrapped-far'))).startswith('Error:')
        await title_becomes('blank middle true')
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread)) as cdp:
            # Frames in the page's own process would prove nothing here, so each must attach as a target of its own:
            # the one that isn't displayed, and the one with the link.
            walk = await walk_frames(cdp)
            assert sorted((frame.cross_process, frame.viewport is not None) for frame in walk.frames) == [(True, False), (True, True)]
        snapshot = await native_owner.run(thread, ('snapshot', '-i'), session='existing')
        ref = re.search(r'"See all" \[ref=(e\d+)\]', snapshot)
        assert ref, snapshot
        said = await native_owner.run(thread, ('click', '@' + ref.group(1)), session='existing')
        assert not said.startswith('Error:'), said
        await title_becomes('far link')


async def test_a_click_on_a_wrapped_link_that_opens_a_confirm_box_says_so_and_returns_in_chrome(native_owner):
    thread = 'native-wrapped-confirm'
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', f'{base}/wrapped#confirm'))).startswith('Error:')
        blank = await native_owner.run(thread, ('eval', 'blankMiddle()'), session='existing')
        assert 'true' in blank, blank
        async with asyncio.timeout(15):  # the click's own limit is 30 s
            said = await native_owner.run(thread, ('click', '#ask'), session='existing')
        assert '"dialogOpened": true' in said, said


async def test_a_click_on_a_wrapped_link_with_its_own_image_at_the_middle_stays_a_real_press_in_chrome(native_owner):
    """No line of the link holds its middle, but its image does, so the click must reach the page as the browser's own input.

    That is decided by the look at the page, before the link is searched for, so it holds when the link can't be found.
    """
    from host_access import browser_dom_hit
    thread = 'native-wrapped-image'
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', f'{base}/wrapped-image'))).startswith('Error:')
        shape = await native_owner.run(thread, ('eval', 'imageMiddle()'), session='existing')
        assert 'true' in shape, shape
        async with browser_cdp.CdpClient(await native_owner.page_endpoint(thread)) as cdp:
            async def lines(style):
                box = (await cdp.call('Runtime.evaluate', returnByValue=True, expression=f"""(() => {{
                    document.querySelector('svg').style.cssText = 'background: #ccc; {style}';
                    const {{x, y, width, height}} = document.querySelector('#pic').getBoundingClientRect();
                    return {{x, y, width, height}}; }})()"""))['result']['value']
                return bool(await browser_dom_hit.blank_centre_lines(cdp, box))
            # An image that takes no press leaves the middle blank.
            assert [await lines('visibility: hidden'), await lines('pointer-events: none'), await lines('')] == [True, True, False]
        said = await native_owner.run(thread, ('click', '#pic'), session='existing')
        assert 'trusted true' in await native_owner.run(thread, ('get', 'title'), session='existing'), said


async def test_native_pane_open_writes_on_a_stale_or_off_page_ref_say_why(native_owner, monkeypatch):
    """A re-rendered ref says to take a new snapshot; a hidden element has no box; an off-page link never comes into view."""
    from host_access import browser_control
    thread = 'native-stale-ref'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)

    async def ref(name):
        snapshot = await native_owner.run(thread, ('snapshot', '-i'), session='existing')
        return '@' + re.search(rf'"{name}" \[ref=(e\d+)\]', snapshot).group(1)

    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', f'{base}/rerender'))).startswith('Error:')
        await browser_pane.match_pane(thread, browser_pane.PaneAppearance(700, 900, 2, 'light'))
        browser_control.pane_connected(thread, 'pane')
        try:
            stale = await ref('Results')
            await native_owner.run(thread, ('eval', 'rerender()'), session='existing')
            with pytest.raises(BrowserSessionError, match='the page may have changed since your snapshot, '
                               'so take a new snapshot and use its refs'):
                await native_owner.run(thread, ('click', stale), session='existing')
            with pytest.raises(BrowserSessionError, match='the element has no box on the page') as hidden:
                await native_owner.run(thread, ('click', '#gone'), session='existing')
            assert 'snapshot' not in str(hidden.value)
            assert await native_owner.run(thread, ('click', await ref('Results')), session='existing') == 'ok'
            assert 'results' in await native_owner.run(thread, ('get', 'title'), session='existing')
            with pytest.raises(BrowserSessionError, match='it never came into view'):
                await native_owner.run(thread, ('click', await ref('Menu copy')), session='existing')
        finally:
            browser_control.pane_disconnected(thread, 'pane')
            browser_pane.clear_page_endpoint(thread, 'pane')


@pytest.mark.parametrize('second_client', [False, True])
async def test_headed_still_page_sends_first_frame_on_each_start(native_owner, second_client):
    thread = 'native-still-first-frame'
    assert not (await native_owner.run(thread, ('open', 'about:blank'), show_window=True)).startswith('Error:')
    endpoint = await native_owner.page_endpoint(thread)
    async with browser_cdp.CdpClient(endpoint) as setup:
        await setup.call('Runtime.evaluate', expression="document.body.innerHTML = '<p>Still page</p>'")
    await wait_for_window_map(native_owner.socket_dir)
    async with AsyncExitStack() as stack:
        if second_client:
            preload = await stack.enter_async_context(browser_cdp.CdpClient(endpoint))
            await preload.call('Page.enable')
            await preload.call('Page.addScriptToEvaluateOnNewDocument', source=browser_screencast.PRELOAD,
                               worldName=browser_screencast.WORLD, runImmediately=True)
        # The page is still once it has painted: two animation frames after the change, it has drawn and
        # has nothing left to draw, so only the start's own draw can produce the first frame.
        async with asyncio.timeout(PHASE_SECONDS), browser_cdp.CdpClient(endpoint) as paint:
            await paint.call('Runtime.evaluate', awaitPromise=True, expression=(
                'new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))'))
        # Decision: five starts on one still page, so a start that draws only some of the time is likely
        # caught; a failing run still ends within five times the fixture's frame bound.
        for iteration in range(1, 6):
            frames = asyncio.Queue()
            cast = browser_screencast.PaneScreencast(endpoint, lambda message: frames.put_nowait(json.loads(message)))
            running = asyncio.create_task(cast.run())
            arrived = asyncio.create_task(frames.get())
            try:
                # The same bound the headed fixture gives a first frame: this test checks that a frame
                # comes, not how fast.
                done, _ = await asyncio.wait({arrived, running}, timeout=PHASE_SECONDS,
                                             return_when=asyncio.FIRST_COMPLETED)
                detail = f'iteration {iteration}; frames received {cast.received}'
                assert arrived in done, f'{detail}; screencast ended: {running.exception() if running.done() else None!r}'
                assert arrived.result()['data'], detail
            finally:
                arrived.cancel()
                running.cancel()
                await asyncio.gather(arrived, running, return_exceptions=True)


@pytest.mark.parametrize('headed', [False, True])
async def test_native_pane_clipboard_copy_cut_and_paste(native_owner, monkeypatch, headed):
    thread, connection = 'native-clipboard', 'pane'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', base), show_window=headed)).startswith('Error:')
        endpoint = await native_owner.page_endpoint(thread)
        async with browser_cdp.CdpClient(endpoint) as preload:
            await preload.call('Page.enable')
            await preload.call('Page.addScriptToEvaluateOnNewDocument', source=browser_screencast.PRELOAD,
                               worldName=browser_screencast.WORLD, runImmediately=True)
            if headed:
                await wait_for_headed_window(endpoint, native_owner.socket_dir)
            await _exercise_clipboard(thread, connection, endpoint)


@pytest.mark.parametrize('headed', [False, True])
async def test_native_copy_without_selection(native_owner, monkeypatch, headed):
    thread, connection = 'native-empty-copy', 'pane'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', base), show_window=headed)).startswith('Error:')
        endpoint = await native_owner.page_endpoint(thread)
        try:
            if headed:
                await wait_for_headed_window(endpoint, native_owner.socket_dir)
            replies = []
            await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 1}, replies.append)
            assert replies == [{'type': 'clipboard_selection', 'id': 1, 'text': ''}]
        finally:
            browser_pane.clear_page_endpoint(thread, connection)


async def _drag_selection(thread, connection, start, end):
    # BrowserPaneInput.press moves to the point before pressing, including taps.
    for kind, x, button in (('mouseMoved', start[0], 'none'),
                            ('mousePressed', start[0], 'left'),
                            ('mouseMoved', end[0], 'left'),
                            ('mouseReleased', end[0], 'left')):
        await browser_pane.mouse_event(thread, {
            'type': 'input_mouse', 'eventType': kind, 'x': x, 'y': start[1],
            'button': button, 'clickCount': 0 if kind == 'mouseMoved' else 1,
        }, connection)


async def _select_text(thread, connection, endpoint, selector, text, frame=None):
    # Fixture styling makes character boundaries measurable for both inputs and text nodes.
    expression = """(() => {
        const frame = %s ? document.querySelector(%s) : null;
        const doc = frame ? frame.contentDocument : document;
        const element = doc.querySelector(%s);
        element.style.cssText = 'font: 20px monospace; padding: 2px; border: 2px solid black;';
        const rect = element.getBoundingClientRect();
        const outer = frame ? frame.getBoundingClientRect() : {left: 0, top: 0};
        const frameBorder = frame ? frame.clientLeft : 0;
        const frameTop = frame ? frame.clientTop : 0;
        const canvas = doc.createElement('canvas');
        canvas.getContext('2d').font = getComputedStyle(element).font;
        const width = canvas.getContext('2d').measureText(%s).width;
        const x = outer.left + frameBorder + rect.left + 4;
        const y = outer.top + frameTop + rect.top + rect.height / 2;
        return {start: [x + 0.2, y], end: [x + width, y]};
    })()""" % (json.dumps(frame), json.dumps(frame), json.dumps(selector), json.dumps(text))
    async with browser_cdp.CdpClient(endpoint) as cdp:
        result = await cdp.call('Runtime.evaluate', expression=expression, returnByValue=True)
    points = result['result']['value']
    await _drag_selection(thread, connection, points['start'], points['end'])
    async with browser_cdp.CdpClient(endpoint) as cdp:
        check = """(() => { const doc = %s ? document.querySelector(%s).contentDocument : document;
          const el = doc.querySelector(%s); return el.selectionStart == null ? doc.getSelection().toString() :
          el.value.slice(el.selectionStart, el.selectionEnd); })()""" % (
              json.dumps(frame), json.dumps(frame), json.dumps(selector))
        result = await cdp.call('Runtime.evaluate', expression=check, returnByValue=True)
    assert result['result']['value'] == text


async def _reach_cross_origin_field(thread, connection, cdp, point):
    """Hover the frame's field until the child sees it; return the moves sent and the ms since 'ready'.

    'ready' says the child loaded, not that Chrome routes pointer input into the cross-origin frame:
    until it does, input at these points can reach this page instead. Only moves are sent, never a
    press or a key, so the frame's state is unchanged when the drag starts.
    """
    loop = asyncio.get_running_loop()
    deadline, moves = loop.time() + 5, 0
    while loop.time() < deadline:
        moves += 1
        # Alternate between two points in the field: a move to the pointer's current point may not be dispatched.
        await browser_pane.mouse_event(thread, {
            'type': 'input_mouse', 'eventType': 'mouseMoved', 'x': point[0] + moves % 2, 'y': point[1],
            'button': 'none', 'clickCount': 0,
        }, connection)
        result = await cdp.call('Runtime.evaluate', expression="""new Promise(resolve => {
          const poll = () => 'hover' in messageTimes ? resolve(messageTimes.hover - messageTimes.ready) : setTimeout(poll, 10);
          poll(); setTimeout(() => resolve(null), 100); })""", awaitPromise=True, returnByValue=True)
        if (ms := result['result'].get('value')) is not None:
            return moves, ms
    events = (await cdp.call('Runtime.evaluate', expression='clipboardEvents', returnByValue=True))['result']['value']
    pytest.fail(f'pane input never reached the cross-origin frame: {moves} hover moves in 5 s; frame messages {events!r}')


async def _select_cross_origin_field(thread, connection, cdp, capsys):
    # Child fixture has zero body margin and a 2px border/padding on its input.
    result = await cdp.call('Runtime.evaluate', expression="""(() => {
      const frame = document.querySelector('iframe'); const r = frame.getBoundingClientRect();
      const x = r.left + frame.clientLeft + 4; const y = r.top + frame.clientTop + 15;
      return {start: [x + 0.2, y], end: [x + 160, y]}; })()""", returnByValue=True)
    points = result['result']['value']
    moves, ms = await _reach_cross_origin_field(thread, connection, cdp, points['start'])
    reached = f'cross-origin frame saw a hover after {moves} move(s), {ms:.0f} ms after ready'
    with capsys.disabled():
        print(f'\n{reached}', flush=True)
    await _drag_selection(thread, connection, points['start'], points['end'])
    result = await cdp.call('Runtime.evaluate', expression="""new Promise(resolve => {
      const poll = () => clipboardEvents.includes('selection:Cross origin') ? resolve(true) : setTimeout(poll, 20);
      poll(); setTimeout(() => resolve(false), 5000); })""", awaitPromise=True, returnByValue=True)
    events = (await cdp.call('Runtime.evaluate', expression='clipboardEvents', returnByValue=True))['result']['value']
    # Whether the field got the drag's press and release, and when: a missing 'up' means the release went elsewhere.
    arrivals = (await cdp.call('Runtime.evaluate', expression="""['down', 'up'].map(kind => kind in messageTimes
      ? `${kind} ${Math.round(messageTimes[kind] - messageTimes.ready)} ms after ready` : `no ${kind}`).join(', ')""",
      returnByValue=True))['result']['value']
    assert result['result']['value'] is True, f'{reached}; {arrivals}; frame messages {events!r}'


async def _exercise_clipboard(thread, connection, endpoint):
    try:
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await cdp.call('Runtime.evaluate', expression=(
                "document.body.innerHTML = '<p id=source>Copied text</p><input id=destination>';"
                "window.clipboardEvents = []; for (const kind of ['copy', 'cut', 'paste']) document.addEventListener(kind, e => clipboardEvents.push(e.type));"))
        await _select_text(thread, connection, endpoint, '#source', 'Copied text')
        replies = []
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 1}, replies.append)
        assert replies == [{'type': 'clipboard_selection', 'id': 1, 'text': 'Copied text'}]
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await cdp.call('Runtime.evaluate', expression="document.querySelector('#destination').focus()")
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_paste', 'text': 'Pasted text'}, replies.append)
        assert replies[1:] == [{'type': 'pane_error', 'source': 'clipboard', 'error': None}], f'paste replies: {replies!r}'
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression="document.querySelector('#destination').value", returnByValue=True)
        assert result['result']['value'] == 'Pasted text'
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression='clipboardEvents', returnByValue=True)
        assert result['result']['value'] == ['copy']
        # A successful paste reports no error: it clears any the pane is showing.
        assert replies[1:] == [{'type': 'pane_error', 'source': 'clipboard', 'error': None}]
        await _check_page_handled_clipboard(thread, connection, endpoint)
        # Same-origin frame selection and cut operate in that frame's own document.
        async with browser_cdp.CdpClient(endpoint) as cdp:
            await cdp.call('Runtime.evaluate', expression=(
                "document.body.innerHTML = '<iframe></iframe>';"
                "const frame = document.querySelector('iframe');"
                "frame.contentDocument.body.innerHTML = '<input value=\"Cut me here\">';"
                "for (const kind of ['copy', 'cut', 'paste']) frame.contentDocument.addEventListener(kind, e => clipboardEvents.push('frame-' + e.type));"))
        await _select_text(thread, connection, endpoint, 'input', 'Cut me ', frame='iframe')
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 11}, replies.append)
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 2, 'cut': True}, replies.append)
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression="document.querySelector('iframe').contentDocument.querySelector('input').value", returnByValue=True)
        assert result['result']['value'] == 'here', f'frame cut result: {result!r}; replies: {replies!r}'
        assert replies[2:] == [{'type': 'clipboard_selection', 'id': 11, 'text': 'Cut me '},
                               {'type': 'clipboard_selection', 'id': 2, 'text': 'Cut me '}], f'frame replies: {replies!r}'
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_paste', 'text': 'frame paste'}, replies.append)
        assert replies[-1] == {'type': 'pane_error', 'source': 'clipboard', 'error': None}, f'frame paste replies: {replies!r}'
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression='clipboardEvents.filter(x => x.startsWith("frame-"))', returnByValue=True)
        assert result['result']['value'] == ['frame-copy', 'frame-cut']
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression="document.querySelector('iframe').contentDocument.querySelector('input').value", returnByValue=True)
        assert result['result']['value'] == 'frame pastehere'
        # Cross-origin copy and paste are exercised by the separate OOPIF test.
        # Cut deletes only the copied selection, in a text field and in an editable region.
        for request, setup, read, selector in (
                # Each fixture is replaced before selecting its first seven characters.
                (3, "document.body.innerHTML = '<input id=field value=\"Cut me here\">'",
                 "document.querySelector('#field').value", '#field'),
                (4, "document.body.innerHTML = '<div id=editor contenteditable>Cut me here</div>'",
                 "document.querySelector('#editor').textContent", '#editor')):
            async with browser_cdp.CdpClient(endpoint) as cdp:
                assert 'exceptionDetails' not in await cdp.call('Runtime.evaluate', expression=setup)
            await _select_text(thread, connection, endpoint, selector, 'Cut me ')
            replies.clear()
            await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': request, 'cut': True}, replies.append)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                result = await cdp.call('Runtime.evaluate', expression=read, returnByValue=True)
            assert replies == [{'type': 'clipboard_selection', 'id': request, 'text': 'Cut me '}]
            assert result['result']['value'] == 'here'
        async with browser_cdp.CdpClient(endpoint) as cdp:
            result = await cdp.call('Runtime.evaluate', expression='clipboardEvents.filter(x => x === "cut").length', returnByValue=True)
        assert result['result']['value'] == 2
    finally:
        browser_pane.clear_page_endpoint(thread, connection)


async def _check_page_handled_clipboard(thread, connection, endpoint):
    for stop in (False, True):
        async with browser_cdp.CdpClient(endpoint) as cdp:
            expression = """{ document.addEventListener('copy', e => { e.clipboardData.setData('text/plain', 'custom page text');
              e.preventDefault(); %s }, {once: true}); }""" % ('e.stopPropagation();' if stop else '')
            await cdp.call('Runtime.evaluate', expression=expression)
        await _select_text(thread, connection, endpoint, '#source', 'Copied text')
        handled = []
        await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 10}, handled.append)
        if stop:
            assert handled[0].get('error')
        else:
            assert handled == [{'type': 'clipboard_selection', 'id': 10, 'text': 'custom page text'}]


@contextmanager
def popup_fixture():
    pages = {
        '/': b'''<!doctype html><title>Opener</title><button id="open" onclick="window.open('/popup')">Sign in</button>
                  <output id="result"></output><script>window.addEventListener('message', e => {
                  document.querySelector('#result').textContent = e.data; });</script>''',
        # Close after the click returns: a synchronous close can tear the target down before
        # the click's own mouse-release is acknowledged, which the stock client reports as a timeout.
        '/clipboard-child': b'''<!doctype html><style>body { margin: 0 } input { font: 20px monospace;
            padding: 2px; border: 2px solid black; width: 220px; }</style><input id="field" value="Cross origin">
            <script>const field = document.querySelector('#field');
            window.addEventListener('message', event => {
              if (event.data === 'focus') parent.postMessage('ready', '*');
            });
            field.addEventListener('mousemove', () => parent.postMessage('hover', '*'), {once: true});
            field.addEventListener('mousedown', () => parent.postMessage('down', '*'));
            field.addEventListener('mouseup', () => parent.postMessage('up', '*'));
            field.addEventListener('mouseup', () => parent.postMessage('selection:' + field.value.slice(field.selectionStart, field.selectionEnd), '*'));
            field.addEventListener('input', () => parent.postMessage('input:' + field.value, '*'));
            </script>''',
        '/popup': b'''<!doctype html><title>Popup</title><label>Account<input id="account"></label>
                       <button id="finish" onclick="window.opener.postMessage(document.querySelector('#account').value, '*');
                       setTimeout(() => window.close())">Finish</button>''',
        # Links whose first line starts far right and whose second ends far left, so the middle of each is blank.
        '/wrapped': b'''<!doctype html><title>Wrapped</title>
            <p><span style="display: inline-block; width: 300px">Notice</span><a href="#" id="ask"
              onclick="if (location.hash) confirm('Open it?'); document.title = 'page link'; return false">Read <br>more</a></p>
            <iframe style="width: 500px; height: 120px" srcdoc="<div style='display: contents'><p><span
              style='display: inline-block; width: 200px'>List</span><a href='#'
              onclick='top.document.title = &quot;frame link&quot;; return false'>See <br>all</a></p></div>"></iframe>
            <iframe style="display: none" srcdoc="<p>Helper</p>"></iframe>
            <script>function blankMiddle() {
              return [document, document.querySelector('iframe').contentDocument].every(page => {
                const link = page.querySelector('a'), box = link.getBoundingClientRect();
                return !link.contains(page.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)); }); }</script>''',
        # The same kind of link in a frame from another site, which Chrome runs in a process of its own.
        '/wrapped-far': b'''<!doctype html><title>Far</title><script>
            addEventListener('message', event => { document.title = event.data; });
            const far = location.origin.replace('127.0.0.1', 'localhost');
            const helper = document.createElement('iframe'), frame = document.createElement('iframe');
            helper.style = 'display: none';
            helper.src = far + '/popup';
            // The link's frame comes after the helper has loaded, so its message means both are in place.
            helper.onload = () => document.documentElement.append(frame);
            frame.style = 'display: block; width: 500px; height: 120px';
            frame.src = far + '/wrapped-far-child';
            document.documentElement.append(helper);</script>''',
        '/wrapped-far-child': b'''<!doctype html><div style="display: contents"><p><span style="display: inline-block; width: 200px">List</span><a href="#"
            onclick="parent.postMessage('far link', '*'); return false">See <br>all</a></p></div>
            <script>const link = document.querySelector('a'), box = link.getBoundingClientRect();
              const middle = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
              parent.postMessage('blank middle ' + !link.contains(middle), '*');</script>''',
        # A link of text, a line break and a tall image: its middle is on the image and on none of its line boxes.
        '/wrapped-image': b'''<!doctype html><title>Image</title><p style="font: 16px/20px sans-serif"><a href="#" id="pic"
            onclick="document.title = 'trusted ' + event.isTrusted; return false">Read<br><svg width="120" height="200"
              style="background: #ccc"></svg></a></p>
            <script>function imageMiddle() {
              const link = document.querySelector('a'), box = link.getBoundingClientRect();
              const x = box.x + box.width / 2, y = box.y + box.height / 2;
              return link.contains(document.elementFromPoint(x, y)) && !Array.from(link.getClientRects()).some(line =>
                x > line.left && x < line.right && y > line.top && y < line.bottom); }</script>''',
        # A smooth-scrolling page: scrollintoview returns before its targets stop moving.
        '/smooth': b'''<!doctype html><title>Smooth</title><style>html { scroll-behavior: smooth }
            li { height: 40px } #cover { position: fixed; top: 0; right: 0; width: 160px; height: 60px;
            background: #ccc; z-index: 2 } #under { position: fixed; top: 10px; right: 10px }</style>
            <button id="under" onclick="document.title = 'under'">Under</button><div id="cover"></div>
            <ul>''' + b''.join(b'<li>Row %d</li>' % row for row in range(60)) + b'''
            <li><a id="far" href="#" onclick="document.title = 'far'; return false"><span>Far link</span></a></li>'''
            + b''.join(b'<li>Row %d</li>' % row for row in range(60, 120)) + b'''
            <li><input id="search" placeholder="Search"></li></ul>''',
        # A list the page re-renders on demand, a copy of a link parked off the page (a hidden menu),
        # and a button that is not displayed at all.
        '/rerender': b'''<!doctype html><title>Rerender</title>
            <nav style="position: absolute; left: -9999px"><a href="#">Menu copy</a></nav>
            <button id="gone" style="display: none">Gone</button>
            <ul id="list"><li><a href="#" onclick="document.title = 'results'; return false">Results</a></li></ul>
            <script>const html = document.querySelector('#list').innerHTML;
            function rerender() { document.querySelector('#list').innerHTML = html; return 'done'; }</script>''',
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = pages.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            if body:
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize('headed', [False, True])
async def test_native_cross_origin_clipboard_and_page_read_denial(native_owner, monkeypatch, capsys, headed):
    thread, connection = 'native-clipboard-oopif', 'pane'
    monkeypatch.setattr(browser_pane.PROCESS_OWNER, 'browser_sessions', lambda: native_owner)
    with popup_fixture() as base:
        assert not (await native_owner.run(thread, ('open', base), show_window=headed)).startswith('Error:')
        endpoint = await native_owner.page_endpoint(thread)
        try:
            if headed:
                await wait_for_headed_window(endpoint, native_owner.socket_dir)
            async with browser_cdp.CdpClient(endpoint) as cdp:
                await cdp.call('Page.enable')
                await cdp.call('Page.addScriptToEvaluateOnNewDocument', source=browser_screencast.PRELOAD,
                               worldName=browser_screencast.WORLD, runImmediately=True)
                # Headed Chrome holds an unanswered read behind its own permission prompt instead of
                # rejecting it; either way the page never reads the person's clipboard.
                probe = ("Promise.race([navigator.clipboard.readText().then(() => 'allowed', () => 'denied'),"
                         " new Promise(resolve => setTimeout(() => resolve('pending'), 1000))])")
                not_read = {'denied', 'pending'} if headed else {'denied'}
                async def read_probe():
                    try:
                        async with asyncio.timeout(5):
                            result = await cdp.call('Runtime.evaluate', expression=probe, awaitPromise=True, returnByValue=True)
                    except TimeoutError:
                        pytest.fail('clipboard read-denial probe did not finish')
                    return result['result']['value']
                assert await read_probe() in not_read
                child = base.replace('127.0.0.1', 'localhost') + '/clipboard-child'
                setup = """new Promise((resolve, reject) => {
                    window.clipboardEvents = []; window.messageTimes = {};
                    window.addEventListener('message', e => { if (typeof e.data !== 'string') return;
                        clipboardEvents.push(e.data); messageTimes[e.data] ??= performance.now();
                        if (e.data === 'ready') resolve(true); });
                    const frame = document.createElement('iframe'); frame.src = %s;
                    // On its own line: this page prints each message beside the button, which would move an inline frame.
                    frame.style.display = 'block';
                    frame.onload = () => frame.contentWindow.postMessage('focus', '*'); document.body.append(frame);
                    setTimeout(() => reject(Error('frame not ready')), 5000);
                })""" % json.dumps(child)
                result = await cdp.call('Runtime.evaluate', expression=setup, awaitPromise=True, returnByValue=True)
                assert result['result']['value'] is True
                # Root-target pointer coordinates include the iframe border and child body margin.
                await _select_cross_origin_field(thread, connection, cdp, capsys)
                replies = []
                await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 1}, replies.append)
                assert replies[0].get('text') == '', f'cross-origin copy replies: {replies!r}'
                await browser_clipboard.handle(thread, connection, {'type': 'clipboard_selection', 'id': 2, 'cut': True}, replies.append)
                assert replies[1].get('error'), f'cross-origin cut replies: {replies!r}'
                await browser_clipboard.handle(thread, connection, {'type': 'clipboard_undo'}, replies.append)
                assert replies[2] == {'type': 'pane_error', 'source': 'clipboard', 'error': None}
                await browser_clipboard.handle(thread, connection, {'type': 'clipboard_paste', 'text': 'cross paste'}, replies.append)
                assert replies[-1] == {'type': 'pane_error', 'source': 'clipboard', 'error': None}, f'cross-origin paste replies: {replies!r}'
                result = await cdp.call('Runtime.evaluate', expression="new Promise(resolve => { const poll = () => clipboardEvents.includes('input:cross paste') ? resolve(true) : setTimeout(poll, 20); poll(); setTimeout(() => resolve(false), 5000); })", awaitPromise=True, returnByValue=True)
                assert result['result']['value'] is True, f'cross-origin paste result: {result!r}; replies: {replies!r}'
        finally:
            browser_pane.clear_page_endpoint(thread, connection)


async def _wait_for_pane_endpoint(thread, token, expected):
    async def wait():
        while browser_pane._page_endpoints.get((thread, token)) != expected:
            await asyncio.sleep(0.05)
    await asyncio.wait_for(wait(), 5)


def _capture_target_watch(monkeypatch):
    """Expose each target watch's known pages, which it fills once Chrome has replayed the existing targets."""
    watched = []
    real = browser_pane.watch_targets

    def watch(thread_id, notify, known):
        watched.append(known)
        return real(thread_id, notify, known)
    monkeypatch.setattr(browser_pane, 'watch_targets', watch)
    return watched


async def _wait_for_target_discovery(watched):
    async def wait():
        while not watched or watched[-1][0] is None:
            await asyncio.sleep(0.05)
    await asyncio.wait_for(wait(), 5)


async def test_native_pane_follows_popup_and_returns_to_opener(native_owner, monkeypatch):
    thread, token = 'native-popup', 'native-pane'
    monkeypatch.setattr(browser_pane, 'PROCESS_OWNER', SimpleNamespace(browser_sessions=lambda: native_owner))
    monkeypatch.setattr(browser_stream, 'emit_product_event', lambda *_args, **_kwargs: None)
    watched = _capture_target_watch(monkeypatch)
    pane = None
    with popup_fixture() as origin:
        try:
            assert not (await native_owner.run(thread, ['open', origin])).startswith('Error:')
            opener = await native_owner.page_endpoint(thread)
            pane = asyncio.create_task(browser_stream._follow_page(thread, token, PaneFrames(), lambda _msg: None))
            await _wait_for_pane_endpoint(thread, token, opener)
            await _wait_for_target_discovery(watched)
            assert not (await native_owner.run(thread, ['click', '#open'])).startswith('Error:')
            assert 'Account' in await native_owner.run(thread, ['snapshot'])
            popup = await native_owner.page_endpoint(thread)
            assert popup != opener
            await _wait_for_pane_endpoint(thread, token, popup)
            assert not (await native_owner.run(thread, ['fill', '#account', 'signed in'])).startswith('Error:')
            assert not (await native_owner.run(thread, ['click', '#finish'])).startswith('Error:')
            await _wait_for_pane_endpoint(thread, token, opener)
            assert 'signed in' in await native_owner.run(thread, ['snapshot'])
        finally:
            if pane:
                pane.cancel()
                await asyncio.gather(pane, return_exceptions=True)
            browser_pane.clear_page_endpoint(thread, token)


@contextmanager
def signin_popup_fixture(variant):
    # Both origins share a tiny test-only completion store, standing in for a server-mediated sign-in.
    state = {'value': ''}
    servers = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path)
            if route.path == '/complete':
                state['value'] = parse_qs(route.query).get('value', [''])[0]
                body = b'ok'
            elif route.path == '/result':
                body = state['value'].encode()
            elif route.path == '/popup':
                body = b'''<!doctype html><title>Popup</title><label>Account<input id="account"></label>
                <button id="finish" onclick="fetch('/complete?value='+encodeURIComponent(document.querySelector('#account').value))
                  .then(() => window.close())">Finish</button>'''
            elif route.path == '/':
                port = servers[1].server_port if variant in {'cross-origin', 'coop'} else servers[0].server_port
                url = json.dumps(f'http://127.0.0.1:{port}/popup')
                opening = (f"const w=window.open('', 'g_auth', 'popup,width=500,height=600'); w.location={url};"
                           if variant == 'blank-navigation' else
                           f"window.open({url}, 'g_auth', 'popup,width=500,height=600');")
                body = f'''<!doctype html><title>Opener</title><input id="control"><button id="open">Sign in</button>
                <output id="result"></output><script>
                document.querySelector('#open').onclick = () => {{ {opening} }};
                setInterval(async () => {{ document.querySelector('#result').textContent =
                    await (await fetch('/result')).text(); }}, 100);
                </script>'''.encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            if variant == 'coop' and route.path in {'/', '/popup'}:
                self.send_header('Cross-Origin-Opener-Policy',
                                 'same-origin-allow-popups' if route.path == '/' else 'same-origin')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    servers.extend(ThreadingHTTPServer(('127.0.0.1', 0), Handler) for _ in range(2))
    threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
    for worker in threads:
        worker.start()
    try:
        yield f'http://127.0.0.1:{servers[0].server_port}'
    finally:
        for server in servers:
            server.shutdown()
        for worker in threads:
            worker.join()
        for server in servers:
            server.server_close()


def _click_expression(selector):
    return (f"(() => {{ const element = document.querySelector({json.dumps(selector)}); "
            "if (!element) return null; const r = element.getBoundingClientRect(); "
            "return [r.x + r.width / 2, r.y + r.height / 2]; })()")


async def _pane_click(thread, token, selector):
    endpoint = await browser_pane._page_endpoint(thread, token, 'pane unavailable')
    async with browser_cdp.CdpClient(endpoint) as cdp:
        async def coordinates():
            while True:
                result = await cdp.call('Runtime.evaluate', expression=_click_expression(selector), returnByValue=True)
                assert 'exceptionDetails' not in result, f"coordinate lookup failed for {selector}: {result}"
                remote = result.get('result', {})
                if remote.get('subtype') != 'null':
                    value = remote.get('value')
                    assert isinstance(value, list) and len(value) == 2, f"invalid coordinates for {selector}: {result}"
                    return value
                await asyncio.sleep(0.05)
        try:
            x, y = await asyncio.wait_for(coordinates(), 5)
        except TimeoutError as exc:
            raise AssertionError(f'element {selector} did not appear in the pane') from exc
    for event_type in ('mousePressed', 'mouseReleased'):
        await browser_pane.mouse_event(thread, {'eventType': event_type, 'x': x, 'y': y,
                                                'button': 'left', 'clickCount': 1}, token)


async def _pane_type_a(thread, token):
    # Match BrowserLeaf's keydown/keyup messages and keyText for a printable key.
    for event_type, text in (('keyDown', 'a'), ('keyUp', '')):
        await browser_pane.key_event(thread, {'eventType': event_type, 'key': 'a', 'code': 'KeyA',
                                               'keyCode': 65, 'text': text, 'modifiers': 0}, token)


@pytest.mark.parametrize('variant', ['features', 'cross-origin', 'coop', 'blank-navigation'])
async def test_native_pane_signin_popup_variants(native_owner, monkeypatch, variant):
    thread, token = 'popup-variants', 'variant-pane'
    monkeypatch.setattr(browser_pane, 'PROCESS_OWNER', SimpleNamespace(browser_sessions=lambda: native_owner))
    monkeypatch.setattr(browser_stream, 'emit_product_event', lambda *_args, **_kwargs: None)
    watched = _capture_target_watch(monkeypatch)
    pane = None
    with signin_popup_fixture(variant) as origin:
        try:
            assert not (await native_owner.run(thread, ['open', origin])).startswith('Error:')
            opener = await native_owner.page_endpoint(thread)
            pane = asyncio.create_task(browser_stream._follow_page(thread, token, PaneFrames(), lambda _msg: None))
            await _wait_for_pane_endpoint(thread, token, opener)
            await _wait_for_target_discovery(watched)
            await _pane_click(thread, token, '#control')
            await _pane_type_a(thread, token)
            async with browser_cdp.CdpClient(opener) as cdp:
                control = await cdp.call('Runtime.evaluate', expression="document.querySelector('#control').value",
                                         returnByValue=True)
            assert control.get('result', {}).get('value') == 'a', f'opener keyboard control failed: {control}'
            await _pane_click(thread, token, '#open')
            assert 'Account' in await native_owner.run(thread, ['snapshot'])
            popup = await native_owner.page_endpoint(thread)
            assert popup != opener
            await _wait_for_pane_endpoint(thread, token, popup)
            if variant == 'coop':
                async with browser_cdp.CdpClient(popup) as cdp:
                    result = await cdp.call('Runtime.evaluate', expression='window.opener === null', returnByValue=True)
                assert result['result']['value'], 'COOP variant should sever the opener reference'
            await _pane_click(thread, token, '#account')
            await _pane_type_a(thread, token)
            await _pane_click(thread, token, '#finish')
            await _wait_for_pane_endpoint(thread, token, opener)
            async def posted():
                while True:
                    async with browser_cdp.CdpClient(opener) as cdp:
                        result = await cdp.call('Runtime.evaluate', expression="document.querySelector('#result').textContent",
                                                returnByValue=True)
                    if result.get('result', {}).get('value') == 'a':
                        return
                    await asyncio.sleep(0.1)
            await asyncio.wait_for(posted(), 5)
            assert await native_owner.page_endpoint(thread) == opener
        finally:
            if pane:
                pane.cancel()
                await asyncio.gather(pane, return_exceptions=True)
            browser_pane.clear_page_endpoint(thread, token)
