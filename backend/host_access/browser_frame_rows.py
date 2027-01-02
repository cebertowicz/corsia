"""What the frame watch (browser_frame_watch) keeps about each session, frame and unanswered question."""
from __future__ import annotations

from typing import NamedTuple

from host_access.browser_domain import url_domain


class Frame(NamedTuple):
    session: str
    parent: str | None  # None for a page's own frame; "" when the frame around it isn't known
    origin: str  # "" for an address without one
    changed: bool  # Chrome has changed it over to this address, so what it answers from now on is about this one

    @property
    def site(self) -> tuple[str, str | None]:
        return site_of(self.origin)


class Asked(NamedTuple):
    """A storage key asked for and not answered yet, or answered for another address."""

    session: str
    frame: str
    domain: str
    origin: str
    by_address: bool  # every page and frame around it is on its site, so its address finds its data
    changed: bool  # asked once Chrome had changed the frame over to the address
    twice: bool = False  # asked again after Chrome said the frame has no storage key
    moved: bool = False  # an ended session was asked first: "no storage key" from this one doesn't speak for that document


class Step(NamedTuple):
    """Page events or a frame tree asked for and not answered yet."""

    session: str
    domain: str | None  # the site the session showed, when known


class Attached(NamedTuple):
    """A session of this connection, on a page or on a frame."""

    frame: str | None = None  # None for a page
    around: str | None = None  # the session it attached under; None for a page
    inside: str | None = None  # that session's frame; None for a page's
    removed: bool = False  # the frame has left its page; its session is about to end
    tab: str | None = None  # the page it is, or is in


class Away(NamedTuple):
    """A frame whose session ended while its page is open: Chrome can attach it again, and is not watching it until then."""

    around: str  # the session of the page or frame it can be attached under again
    inside: str | None  # the frame it is in, when it is not the page's own
    domain: str | None  # the site it showed, when known
    shown: bool  # no page events or frame tree were still asked for; a key still unread is among the questions


def site_of(origin: str) -> tuple[str, str | None]:
    """Scheme and registrable domain: a frame counts as inside its own site only when both match."""
    return origin.partition(":")[0], url_domain(origin)
