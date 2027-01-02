"""The serving CORSIA's own addresses, which the agents' browser never opens.

Anyone who signs in to CORSIA in the shared browser hands that sign-in to every agent driving it, so
the browser refuses the instance this backend belongs to. The serving instance is known by its ports,
not by its names: a name can be anything that reaches this machine (``localhost``, an address, a
host name, ``anything.localhost``, a public name that resolves to 127.0.0.1). So Chrome is launched with
``--host-resolver-rules`` that make every host at a serving port unresolvable, plus this machine's
Tailscale addresses at any port, and the saved outside address (any name the person reaches CORSIA by from
another device, such as a Tailscale name or their own domain) at its port only, 443 unless it names one.
Chrome applies these rules to every name it looks up itself, whatever asks: navigation, redirect, frame, popup,
fetch, XHR, WebSocket, worker. They are read once, when Chrome starts: an outside address saved later, or a frontend
dev server started later, is refused when typed but not behind a link until that browser starts again.

CORSIA keeps its sign-in in the page origin's ``localStorage``, never in a cookie, so launch also clears
the stored data of each origin that serves its pages; origins are scheme, name and port, so no other port
is touched.

``infra.own_sites`` answers a wider question, whether a login may be saved or filled for a site: there any CORSIA
on this computer counts. Here only the instance this backend belongs to does, so that an agent can still open a
test instance it started. The names and addresses of this computer come from that module, so both know the same ones.

``serving_ports`` scans every process on the machine, so async callers run these checks in a thread.
"""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import re
import socket
from typing import Any
from urllib.parse import urlsplit

import psutil

logger = logging.getLogger(__name__)
# Read by the person in the browser pane and by the agent whose command is refused.
REFUSAL = (
    "This address could lead to CORSIA itself. Agents share this browser, so it doesn’t open here. "
    "Open it in a browser agents don’t use."
)
_WELL_KNOWN = frozenset({80, 443})  # a wildcard here would close the whole web; match machine names instead
_SCHEME_PORT = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_LOOPBACK_NAMES = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]")
_TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
_STORED_DATA = "local_storage,indexeddb,service_workers,cache_storage,file_systems"  # never cookies: per host


def _listening(process: psutil.Process) -> set[int]:
    try:
        return {item.laddr.port for item in process.net_connections(kind="tcp") if item.status == psutil.CONN_LISTEN}
    except (psutil.Error, OSError):
        return set()


def _page_port() -> int:
    """The port this backend serves its pages and API on, from the same source that binds it."""
    from infra.default_port import DEFAULT_BACKEND_PORT
    configured = os.environ.get("BACKEND_PORT", "")
    return int(configured) if configured.isdigit() else DEFAULT_BACKEND_PORT


def _backend_ports() -> set[int]:
    """This backend's own port and its measure receiver's candidates, from the same sources that bind them.

    Not every socket the process holds: a page server a test or tool starts in-process is someone else's site.
    """
    from infra.otlp_listener import _ports as receiver_ports
    return {_page_port(), *receiver_ports()}


def _frontend_ports(backend_ports: set[int]) -> frozenset[int]:
    """Ports of a separate frontend dev server in front of this backend (its environment names the backend)."""
    ports: set[int] = set()
    for process in psutil.process_iter():
        try:
            if urlsplit(process.environ().get("CORSIA_BACKEND_URL", "")).port in backend_ports:
                ports |= _listening(process)
        except (psutil.Error, OSError, ValueError):
            continue
    return frozenset(ports)


def serving_ports() -> frozenset[int]:
    """The ports of the serving instance: backend listeners, the approved devices range, a frontend dev server."""
    from infra.devices_listener import DEFAULT_PORT, FALLBACK_PORTS
    backend = _backend_ports()
    return frozenset(backend | {DEFAULT_PORT, *FALLBACK_PORTS} | _frontend_ports(backend))


def tailnet_addresses() -> set[str]:
    """This machine's Tailscale addresses, matched at any port; IPv6 without brackets, as a rule with no port takes it."""
    found = {ipaddress.ip_address(item.address.partition("%")[0]) for entries in psutil.net_if_addrs().values()
             for item in entries if item.family in (socket.AF_INET, socket.AF_INET6)}
    return {str(address) for address in found if any(address in network for network in _TAILSCALE)}


def _in_url(host: str) -> str:
    """A host as a web address spells it: an IPv6 address goes in brackets."""
    return f"[{host}]" if ":" in host else host


def outside_endpoint() -> tuple[str, int] | None:
    """The saved outside address as a name and port (443 unless it names one), or None when none is saved."""
    from core.devices_runtime import runtime
    address = re.sub(r"^https?://", "", runtime.outside_address or "", flags=re.IGNORECASE).removesuffix("/")
    host, _, port = address.partition(":")
    host = host.rstrip(".").lower()
    if not host:
        return None
    return host, int(port) if port.isdigit() else 443


def _machine_hosts() -> set[str]:
    """Names for this machine as a web address spells them, matched only at ports a wildcard would over-block.

    Link-local IPv6 addresses are left out: one works only with its interface's name, which a web address can't hold.
    """
    from infra.own_sites import this_computer_hosts
    return {*_LOOPBACK_NAMES, *(_in_url(host) for host in this_computer_hosts() if not host.startswith("fe80:"))}


def resolver_rules() -> str:
    """The Chrome ``--host-resolver-rules`` value that makes the serving instance unresolvable."""
    ports = serving_ports()
    rules = [f"MAP *:{port} ~NOTFOUND" for port in sorted(ports - _WELL_KNOWN)]
    rules += [f"MAP {host}:{port} ~NOTFOUND" for port in sorted(ports & _WELL_KNOWN)
              for host in [*sorted(_machine_hosts()), "*.localhost"]]
    rules += [f"MAP {host} ~NOTFOUND" for host in sorted(tailnet_addresses())]
    if (outside := outside_endpoint()) is not None:
        rules.append(f"MAP {outside[0]}:{outside[1]} ~NOTFOUND")
    return ", ".join(rules)


def is_own_address(url: str) -> bool:
    """Whether a web address is the serving instance, by the same rule the browser enforces."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".").lower()
        port = parts.port or _SCHEME_PORT.get(parts.scheme.lower())
    except ValueError:
        return False
    if ":" in host:  # an IPv6 literal can be written several ways; Chrome matches the short one
        with contextlib.suppress(ValueError):
            host = str(ipaddress.ip_address(host))
    if host in tailnet_addresses() or (host, port) == outside_endpoint():
        return True
    ports = serving_ports()
    if port in ports - _WELL_KNOWN:
        return True
    return port in ports and (_in_url(host) in _machine_hosts() or host.endswith(".localhost"))


def _serving_origins() -> list[str]:
    """Every scheme, name and port the serving instance's pages could have stored data under.

    Only ports that serve pages: the measure receiver's candidates take logs and never hold a sign-in. The devices
    listener serves the same pages, over https only, on the first free port of its range.
    """
    from infra.devices_listener import DEFAULT_PORT, FALLBACK_PORTS
    ports = {_page_port()} | _frontend_ports(_backend_ports())
    pages = {(scheme, port) for scheme in ("http", "https") for port in ports}
    pages |= {("https", port) for port in (DEFAULT_PORT, *FALLBACK_PORTS)}
    tailnet = {_in_url(host) for host in tailnet_addresses()}
    origins = [f"{scheme}://{host}:{port}" for host in _machine_hosts() | tailnet for scheme, port in pages]
    origins += [f"https://{host}" for host in tailnet]
    if (outside := outside_endpoint()) is not None:
        host, port = outside
        origins.append(f"https://{host}" if port == 443 else f"https://{host}:{port}")
    return origins


async def _first_page(cdp: Any) -> str:
    """A session on the launch's first page, which Chrome may open a moment after it starts answering.

    Chrome takes the storage command on a page, not on the browser itself.
    """
    from host_access import browser_cdp, browser_site_clear as site_clear
    async with asyncio.timeout(browser_cdp.BROWSER_CALL_TIMEOUT):
        while not (pages := await site_clear._targets(cdp, ("page",))):
            await asyncio.sleep(0.1)
    return await site_clear._attach(cdp, next(iter(pages)))


async def clear_serving_storage(endpoint: str) -> None:
    """At launch, drop whatever the saved profile holds for each serving origin, notably the CORSIA sign-in.

    Each call has the limit every browser-wide call has. The first one Chrome leaves unanswered ends the clearing, so
    a browser that stopped answering holds the launch up once, not once for each origin. The address rules above
    still keep this browser from opening what was left.
    """
    from host_access import browser_cdp, browser_site_clear as site_clear
    try:
        async with browser_cdp.CdpClient(endpoint, max_size=site_clear.SITE_CLEAR_MAX_MESSAGE) as cdp:
            session = await _first_page(cdp)
            for origin in await asyncio.to_thread(_serving_origins):
                try:
                    await site_clear._call(cdp, "Storage.clearDataForOrigin", session=session, origin=origin,
                                           storageTypes=_STORED_DATA)
                except browser_cdp.CdpCallError:
                    logger.warning("stored data of %s could not be cleared from the browser profile", origin,
                                   exc_info=True)
    except Exception:
        logger.warning("stored data of the serving CORSIA could not all be cleared from the browser profile",
                       exc_info=True)
