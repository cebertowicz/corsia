"""The shared pane URL policy at the native command boundary."""
from __future__ import annotations

from collections.abc import Sequence

from host_access.browser_own_address import REFUSAL as OWN_ADDRESS_REFUSAL, is_own_address
from host_access.browser_session_state import BrowserSessionError
from host_access.browser_url import normalize_browser_url
from infra.product_events import emit_product_event

URL_REFUSAL = ("Browser navigation requires HTTP, HTTPS or about:blank; open a web page, "
               "then read it with snapshot or get text")


def normalize_url(value: str, *, thread_id: str | None = None, pane: bool = False) -> str:
    normalized = normalize_browser_url(value)
    if normalized is None:
        raise BrowserSessionError(URL_REFUSAL)
    if is_own_address(normalized):
        # Who asked, never the address: it can name the person's computer or network.
        emit_product_event("browser_pane", "own_address_refused", thread_id=thread_id,
                           properties={"asked_by": "person" if pane else "agent"})
        raise BrowserSessionError(OWN_ADDRESS_REFUSAL)
    return normalized


def _positions(args: Sequence[str]) -> list[int]:
    # agent-browser 0.31.2 --help and commands.rs: navigation, read, tabs, diff,
    # recording, vitals and SPA navigation. Non-navigation URL patterns stay data.
    command = args[0]
    if command in {"open", "goto", "navigate", "pushstate"}:
        return [1] if len(args) > 1 else []
    if command == "diff" and args[1:2] == ("url",):
        return list(range(2, min(len(args), 4)))
    if command == "record" and len(args) > 3 and args[1] in {"start", "restart"}:
        return [3]
    if command == "tab" and args[1:2] == ("new",):
        position = 2
        while position < len(args):
            if args[position] == "--label":
                position += 2
            else:
                return [position]
        return []
    if command in {"read", "vitals", "web-vitals"}:
        position = 1
        while position < len(args):
            item = args[position]
            if command == "read" and item in {"--llms", "--filter", "--timeout"}:
                position += 2
            elif item.startswith("--"):
                position += 1
            else:
                return [position]
    return []


def normalize_command(args: Sequence[str], *, thread_id: str | None = None, pane: bool = False) -> tuple[str, ...]:
    """Normalize every URL operand."""
    result = list(args)
    if args[0].startswith("-"):
        raise BrowserSessionError("Browser commands must start with their command name; " + URL_REFUSAL)
    for position in _positions(tuple(args)):
        result[position] = normalize_url(args[position], thread_id=thread_id, pane=pane)
    return tuple(result)
