"""Static network boundary shared by managed browser launch and agent profiles."""
from __future__ import annotations

import os
import socket
from pathlib import Path

# Two listeners per session: Chrome CDP and agent-browser's stream server.
# Chrome refuses page traffic (including WebSockets) to these restricted ports;
# native CDP and stream clients can connect. These >=1024 ports bind unprivileged.
# Source: Chromium net/base/port_util.cc, kRestrictedPorts (154.0.8037.58):
# https://chromium.googlesource.com/chromium/src/+/154.0.8037.58/net/base/port_util.cc
# 17 ports permit eight concurrent sessions when free; reserve_pair skips busy ports.
# The same fixed inventory protects shells that predate a browser session.
RESERVED_PORTS = (
    1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
    6665, 6666, 6667, 6668, 6669, 6697, 10080,
)
SOCKET_ROOT = Path(f"/tmp/corsia-ab-{os.getuid()}")
PORTS_UNAVAILABLE = "managed browser listener ports are unavailable; close an unused browser and retry"


def _hold(port: int, *, waiting: bool) -> socket.socket | None:
    """Hold loopback ``port``, or None if it is taken; ``waiting`` also accepts one a closed browser has just used.

    The system keeps a port waiting for a while after its server closed a connection first, as Chrome does when it
    exits, and refuses it to a plain bind. SO_REUSEADDR takes such a port, but macOS then also binds loopback over a
    program that has the port on every address, and Linux lets two sockets that both set it hold one port until one
    listens. So the port is first tried on every address, without listening there, and a held one listens.
    """
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if waiting:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as every_address:
                every_address.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                every_address.bind(("0.0.0.0", port))  # nosec B104 - closed at once, never listens
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        if waiting:
            listener.listen()
    except OSError:
        listener.close()
        return None
    return listener


def reserve_pair() -> tuple[socket.socket, socket.socket]:
    """Hold two distinct unused loopback listeners until their producers start.

    Ports that closed browsers left waiting are taken only when too few others are free.
    """
    held: list[socket.socket] = []
    try:
        for waiting in (False, True):
            for port in RESERVED_PORTS:
                listener = _hold(port, waiting=waiting)
                if listener is None:
                    continue
                held.append(listener)
                if len(held) == 2:
                    return held[0], held[1]
        raise RuntimeError(PORTS_UNAVAILABLE)
    except BaseException:
        for listener in held:
            listener.close()
        raise


def socket_roots() -> tuple[Path, ...]:
    """The shared browser's folder as written and as resolved: on a Mac ``/tmp`` is a link."""
    return tuple(dict.fromkeys((SOCKET_ROOT, SOCKET_ROOT.resolve())))


def sandbox_rules() -> str:
    """Keep browser TCP and daemon sockets closed even in leased agent profiles."""
    rules = [";; CORSIA MANAGED BROWSER BOUNDARY"]
    for port in RESERVED_PORTS:
        rules.extend((
            f'(deny network-outbound (remote tcp "*:{port}"))',
            f'(deny network-bind (local tcp "*:{port}"))',
        ))
    for root in socket_roots():
        rules.extend((
            f'(deny file-read* file-write* (subpath "{root}"))',
            f'(deny network-outbound (remote unix-socket (subpath "{root}")))',
            f'(deny network-bind (local unix-socket (subpath "{root}")))',
        ))
    return "\n".join(rules)
