"""browser_open's own commands, and whether its navigation leaves the page a password probe saw (R9's navigate).

A page's address is kept only as a digest (document_address), never the address, which can carry page data in its
query.
"""

from __future__ import annotations

import hashlib
import json
from typing import Sequence
from urllib.parse import urlsplit

# browser_open's own commands around its navigation (tools/browser.py): they read only the address and the load state.
_OWN_READS = frozenset({("get", "url"), ("wait", "--load", "networkidle")})


def main_url(tree: dict) -> str:
    """The main frame's address in a getFrameTree result (no #fragment), or ""."""
    url = ((tree.get("frameTree") or {}).get("frame") or {}).get("url")
    return url if isinstance(url, str) else ""


def page_address(tree: dict) -> str:
    """The document_address of the main frame in a getFrameTree result, or "" when it has none."""
    return document_address(main_url(tree))


def document_address(url: str) -> str:
    """A one-way digest of the document a URL names, or "" for no URL.

    Scheme and host are case-folded and an empty path is "/", as Chrome reports them; the #fragment is left out,
    since changing only the fragment keeps the same document.
    """
    if not url:
        return ""
    parts = urlsplit(url)
    key = "\n".join((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query))
    return hashlib.sha256(key.encode()).hexdigest()


def own_open(args: Sequence[str], navigation_url: str | None) -> tuple[bool, str | None]:
    """Whether `args` is browser_open's navigation to `navigation_url`, and the address its page check uses.

    ``navigation_url`` is what browser_open passed for an agent's own command (browser_session_commands.run gives
    None for the pane and a javascript: address). The address comes back for that navigation and for the open's
    own reads; any other command gets None and is checked as any other.
    """
    if navigation_url is None:
        return False, None
    navigation = tuple(args) == ("eval", f"location.href = {json.dumps(navigation_url)}; 'navigating'")
    return navigation, navigation_url if navigation or tuple(args) in _OWN_READS else None


def checked_args(args: Sequence[str], open_url: str | None) -> tuple[str, ...]:
    """The command the page check sees: browser_open's navigation is checked as `open` is (read guard, filled field)."""
    return ("open", open_url) if open_url is not None and args[0] == "eval" else tuple(args)


def leaves_page(address: str, requested: str | None) -> bool:
    """Whether loading `requested` replaces the page whose probe reported `address` (document_address).

    No `requested` (not one of browser_open's own commands) never leaves. A fragment-only change keeps the same
    document, so it is not leaving. An unknown page address counts as the same page, so the command is checked as
    any other.
    """
    return requested is not None and bool(address) and address != document_address(requested)
