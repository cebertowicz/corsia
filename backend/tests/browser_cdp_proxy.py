"""A recording pass-through proxy on the agent-browser daemon's own CDP connection, for real-Chrome tests that chase
a stall (#3776).

The daemon's next command after a site clear has stalled with nothing in its debug log. Where the daemon launches
Chrome itself (Linux), the test hands it `wrapper_script` as Chrome's executable. The daemon finds Chrome's port in
the DevToolsActivePort file Chrome writes into the profile directory the daemon names, so the wrapper starts the real
Chrome on a profile directory of its own and writes the daemon's file itself, naming this proxy's port; the daemon
then connects through the proxy. Per message the proxy writes only its connection, direction, id, method, session and
whether it is an error, never params or results. So a stall shows whether Chrome never answered the daemon's last
request or answered one the daemon then never acted on.

Temporary: delete with the #3776 diagnostics in the site-clear tests that use it.
"""
import asyncio
import itertools
import json
import os
import shutil
import signal
import sys
import tempfile
import time
import urllib.request
from http import HTTPStatus
from pathlib import Path

import websockets
from websockets.asyncio.server import Server, serve

_PROFILE_FLAG = "--user-data-dir="
_PORT_FILE = "DevToolsActivePort"


def mark(rows: Path | str, text: str) -> None:
    """Append one row; the wrapper's proxy and the test write the same file, so both use wall-clock seconds."""
    with open(rows, "a") as handle:
        handle.write(f"{time.time():.3f} {text}\n")


def wrapper_script(directory: Path, chrome: str, rows: Path) -> str:
    """An executable that stands in for `chrome` and records the daemon's CDP exchange into `rows`."""
    path = directory / "chrome-through-proxy"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{os.path.abspath(__file__)}" "{chrome}" "{rows}" "$@"\n')
    path.chmod(0o755)
    return str(path)


class CdpProxy:
    """Forwards every connection made to it to the Chrome endpoint learned by `route`, recording each message's shape."""

    def __init__(self, rows: str) -> None:
        self.rows = rows
        self.port = 0
        self._upstream: str | None = None
        self._server: Server | None = None
        self._ids = itertools.count(1)

    async def listen(self) -> None:
        server = await serve(self._handle, "127.0.0.1", 0, max_size=None, compression=None,
                             process_request=self._plain_request)
        self._server = server
        self.port = next(iter(server.sockets)).getsockname()[1]

    def route(self, upstream: str) -> None:
        self._upstream = upstream

    def mark(self, text: str) -> None:
        mark(self.rows, text)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _plain_request(self, connection, request):
        """Pass a plain HTTP read (the version or page list) through to Chrome."""
        if request.headers.get("Upgrade", "").lower() == "websocket" or self._upstream is None:
            return None
        url = self._upstream.replace("ws://", "http://", 1) + request.path
        body = await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=10).read().decode())
        return connection.respond(HTTPStatus.OK, body)

    async def _handle(self, client) -> None:
        number = next(self._ids)
        path = client.request.path
        if self._upstream is None:
            self.mark(f"c{number} refused: no Chrome endpoint routed yet ({path[:40]})")
            return
        self.mark(f"c{number} open {path[:60]}")
        try:
            async with websockets.connect(self._upstream + path, max_size=None, compression=None) as chrome:
                pumps = [asyncio.create_task(self._pump(number, ">", client, chrome)),
                         asyncio.create_task(self._pump(number, "<", chrome, client))]
                done, pending = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    if task.exception() is not None:
                        self.mark(f"c{number} pump stopped: {type(task.exception()).__name__}")
        except Exception as exc:  # diagnostics only: the daemon sees its own connection fail
            self.mark(f"c{number} upstream failed: {type(exc).__name__}: {exc}")
        self.mark(f"c{number} closed")

    async def _pump(self, number: int, arrow: str, source, sink) -> None:
        async for raw in source:
            self._note(number, arrow, raw)
            await sink.send(raw)

    def _note(self, number: int, arrow: str, raw) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            self.mark(f"c{number} {arrow} (not JSON, {len(raw)} bytes)")
            return
        if not isinstance(message, dict):
            return
        parts = [f"c{number}", arrow]
        if "id" in message:
            parts.append(f"#{message['id']}")
        if "method" in message:
            parts.append(str(message["method"]))
        if isinstance(message.get("sessionId"), str):
            parts.append(f"s={message['sessionId'][:8]}")
        if "error" in message:
            parts.append(f"error={str((message['error'] or {}).get('message', ''))[:60]}")
        self.mark(" ".join(parts))


def _die_with_parent() -> None:
    """Chrome ends with the wrapper on Linux, so a killed wrapper leaves no browser behind."""
    if sys.platform == "linux":
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG


async def _publish_port(proxy: CdpProxy, chrome_profile: str, daemon_profile: str, child) -> None:
    """Once Chrome writes its DevToolsActivePort, write the daemon's naming the proxy's port instead."""
    source = Path(chrome_profile, _PORT_FILE)
    while child.returncode is None:
        lines = source.read_text().splitlines() if source.exists() else []
        if len(lines) >= 2:
            proxy.route(f"ws://127.0.0.1:{lines[0]}")
            staged = Path(daemon_profile, f".{_PORT_FILE}.proxy")
            staged.write_text(f"{proxy.port}\n{lines[1]}\n")
            staged.replace(Path(daemon_profile, _PORT_FILE))
            proxy.mark(f"wrapper: Chrome pid {child.pid} on port {lines[0]}, proxy on port {proxy.port}")
            return
        await asyncio.sleep(0.02)


async def _run(chrome: str, rows: str, args: list[str]) -> int:
    proxy = CdpProxy(rows)
    await proxy.listen()
    daemon_profile = next(arg[len(_PROFILE_FLAG):] for arg in args if arg.startswith(_PROFILE_FLAG))
    chrome_profile = tempfile.mkdtemp(prefix="cdp-proxy-chrome-")
    args = [f"{_PROFILE_FLAG}{chrome_profile}" if arg.startswith(_PROFILE_FLAG) else arg for arg in args]
    child = await asyncio.create_subprocess_exec(chrome, *args, preexec_fn=_die_with_parent)
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(number, child.send_signal, number)
    publish = asyncio.create_task(_publish_port(proxy, chrome_profile, daemon_profile, child))
    code = await child.wait()
    shutil.rmtree(chrome_profile, ignore_errors=True)  # first: the daemon may end this wrapper once Chrome is gone
    publish.cancel()
    proxy.mark(f"wrapper: Chrome exited {code}")
    await proxy.close()
    return code


if __name__ == "__main__":
    real_chrome, rows_file, *chrome_args = sys.argv[1:]
    if not any(arg.startswith("--remote-debugging") for arg in chrome_args):
        os.execv(real_chrome, [real_chrome, *chrome_args])  # --version and other plain runs
    sys.exit(asyncio.run(_run(real_chrome, rows_file, chrome_args)))
