"""The headed clipboard fixture starts input only after its own window is shown."""
import asyncio
import json
import os
import re
import shutil

import psutil

from host_access import browser_cdp, browser_screencast


async def x_command(executable, *args, environment=None):
    process = await asyncio.create_subprocess_exec(executable, *args, env=environment, stdout=asyncio.subprocess.PIPE,
                                                   stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 0.3)
        return {'exit': process.returncode, 'output': output[:8192].decode(errors='replace').strip()}
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


def x_environment(socket_dir):
    # Identify Chrome by its inherited socket directory, then use its real display and profile.
    if not socket_dir:
        return None
    for process in psutil.process_iter(['cmdline']):
        try:
            args = process.info['cmdline'] or []
            profile = next((arg.partition('=')[2] for arg in args
                             if arg.startswith('--user-data-dir=') and arg.partition('=')[2]), None)
            if not profile:
                continue
            values = process.environ()
            if values.get('AGENT_BROWSER_SOCKET_DIR') != str(socket_dir) or not values.get('DISPLAY'):
                continue
            environment = dict(os.environ, DISPLAY=values['DISPLAY'])
            environment.pop('XAUTHORITY', None)
            if values.get('XAUTHORITY'):
                environment['XAUTHORITY'] = values['XAUTHORITY']
            return environment, profile
        except (psutil.Error, OSError):
            continue
    return None


# Each readiness phase keeps the 10 s that the fixture's single readiness budget had before
# the two phases were split (#3630). That way, splitting the budget made no phase's bound tighter.
PHASE_SECONDS = 10


async def wait_for_window_map(socket_dir):
    """Wait for the owned Chrome window to map, independently of frame readiness."""
    executable = shutil.which('xwininfo')
    assert executable, 'headed fixture requires xwininfo'
    owned = None
    started = asyncio.get_running_loop().time()
    try:
        async with asyncio.timeout(PHASE_SECONDS):
            while True:
                owned = await asyncio.to_thread(x_environment, socket_dir)
                if owned:
                    environment, profile = owned
                    try:
                        tree = await x_command(executable, '-root', '-tree', environment=environment)
                        windows = [re.match(r'\s*(0x[0-9a-fA-F]+)', line).group(1)
                                   for line in tree['output'].splitlines()
                                   if profile in line and re.match(r'\s*(0x[0-9a-fA-F]+)', line)]
                        if windows:
                            info = await x_command(executable, '-id', windows[0], environment=environment)
                            if info['exit'] == 0 and 'Map State: IsViewable' in info['output']:
                                return
                    except TimeoutError:
                        pass  # A single X probe timed out; the overall budget still applies.
                await asyncio.sleep(0.02)
    except TimeoutError as exc:
        detail = 'no owned X display' if owned is None else 'window never mapped'
        elapsed = asyncio.get_running_loop().time() - started
        raise AssertionError(f'headed fixture {detail}; mapping waited {elapsed:.2f}s') from exc


async def wait_for_headed_window(endpoint, socket_dir):
    # A real pane cannot be pressed until it shows a frame. Mapping can send a
    # buttonless mouse move that interrupts an already-started CDP drag.
    clock = asyncio.get_running_loop().time
    started = clock()
    await wait_for_window_map(socket_dir)
    mapped = clock()
    cast = None
    try:
        async with asyncio.timeout(PHASE_SECONDS):
            frames = asyncio.Queue()
            cast = browser_screencast.PaneScreencast(endpoint, lambda message: frames.put_nowait(json.loads(message)))
            running = asyncio.create_task(cast.run())
            arrived = asyncio.ensure_future(frames.get())
            try:
                await asyncio.wait({arrived, running}, return_when=asyncio.FIRST_COMPLETED)
                if not arrived.done():
                    error = running.exception()
                    raise AssertionError(f'headed fixture screencast ended before its first frame: {error!r}') from error
                assert arrived.result()['data']
            finally:
                arrived.cancel()
                running.cancel()
                await asyncio.gather(arrived, running, return_exceptions=True)
    except TimeoutError as exc:
        waited = clock() - mapped
        detail = (f'window mapped in {mapped - started:.2f}s; frame waited {waited:.2f}s; '
                  f'Chrome sent {getattr(cast, "received", "?")} frames; '
                  f'page measured {getattr(cast, "_page", "?")}; {await _page_state(endpoint)}')
        raise AssertionError(f'headed fixture first frame did not arrive: {detail}') from exc


async def _page_state(endpoint):
    """Whether Chrome thinks the page is shown and can draw it: tells a hidden page from a stalled capture."""
    try:
        async with asyncio.timeout(5):
            async with browser_cdp.CdpClient(endpoint) as cdp:
                state = await cdp.call('Runtime.evaluate', returnByValue=True,
                                       expression='[document.visibilityState, document.hasFocus(), innerWidth, innerHeight]')
                shot = await cdp.call('Page.captureScreenshot', format='jpeg', quality=10)
        return f'page {state["result"].get("value")}; screenshot {len(shot.get("data", ""))} chars'
    except Exception as error:  # noqa: BLE001 - a diagnostic must not hide the timeout it explains
        return f'page state unreadable: {error!r}'
