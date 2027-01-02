"""Whether a password field only displays a secret, from what is near it, for the page check.

Chrome holds a button search (Accessibility.queryAXTree) until it next draws the document, which it may never do for a tab behind
another or a frame that is off screen or not shown. It answers a read of one accessibility node's children at once, so the nodes
under an element are read that way, a level at a time. They can carry text and field values: only what `_kept` names is held, only
for the length of the check, and none of it goes in a log or an error.
"""
from __future__ import annotations

import asyncio
import re
from typing import Protocol, cast

from host_access.browser_cdp_frames import PAGE_CHECK_FAILED, FrameSession, Session
from host_access.browser_session_state import BrowserSessionError

_ASKED_AT_ONCE = 500  # Questions sent before their answers are read; other work gets a turn after each lot.
_SIGN_IN = {"sign in", "log in", "next", "continue", "verify", "submit", "confirm"}
_BUTTON_INPUTS = {"button", "submit", "reset", "image", "file"}
_NAMED_ELSEWHERE = {"SLOT", "INPUT", "SELECT", "TEXTAREA", "IFRAME", "OBJECT"}
# Elements that show only what is in their own markup. Not a slot or a frame: what those show is written somewhere else.
_PLAIN = set("A ABBR B BR CITE CODE DEL DIV EM I IMG INS KBD MARK P S SAMP SMALL SPAN STRONG SUB SUP TIME U "
             "SVG G PATH CIRCLE RECT LINE POLYLINE POLYGON".split())
_ACCOUNT_FIELDS = ("input:is([type=email i], [autocomplete~=username i], [autocomplete~=email i], [autocomplete~=one-time-code i], "
                   "[name*=username i], [name*=email i])")
_SUBMITS = "button:not([type]), button[type=submit i], input[type=submit i], input[type=image i]"


class _Batching(Protocol):
    async def call_many(self, session_id: str | None, method: str, params: list[dict]) -> list[dict | None]: ...


def _kept(node: dict) -> dict:
    ignored = bool(node.get("ignored"))
    role = node.get("role", {}).get("value")
    # Chrome puts what is under an ignored node, or one with no element, in the same answer as the node itself.
    more = not ignored and node.get("backendDOMNodeId") is not None and node.get("childIds") and role != "StaticText"
    # How much of its markup to read first (_holds_no_button). Not for an element with many parts, which could be most of a page.
    depth = 0 if not more else 3 if role == "link" else 1 if len(node["childIds"]) == 1 else 0
    return {"id": node.get("nodeId"), "more": bool(more), "markup": {"backendNodeId": node.get("backendDOMNodeId"), "depth": depth} if depth else None,
            "button": {"name": node.get("name", {}), "properties": node.get("properties", [])} if role == "button" and not ignored else None,
            "aria_hidden": node.get("backendDOMNodeId") if any(
                str(why.get("name", "")).startswith("ariaHidden") for why in node.get("ignoredReasons", [])) else None}


def sign_in_action(button: dict) -> bool:
    label = button.get("name", {}).get("value", "")
    disabled = any(prop.get("name") == "disabled" and prop.get("value", {}).get("value") is True
                   for prop in button.get("properties", []))
    return not disabled and isinstance(label, str) and label.strip().casefold() in _SIGN_IN


def _reveals(button: dict) -> bool:
    label = button.get("name", {}).get("value", "")
    label = label.strip().casefold() if isinstance(label, str) else ""
    return label.startswith(("show", "reveal")) and "password" not in label


def _attributes(node: dict) -> dict[str, str]:
    flat = node.get("attributes") or []
    return {str(name).lower(): str(value) for name, value in zip(flat[::2], flat[1::2])}


def _holds_no_button(node: dict) -> bool:
    """Whether markup shows that no button is in an element: all of it was read, and it is text and plain elements."""
    if node.get("nodeType") in {3, 8}:
        return True
    children, added = node.get("children") or [], {part.get("pseudoType") for part in node.get("pseudoElements", [])}
    if str(node.get("nodeName", "")).upper() not in _PLAIN or _is_button(node) or node.get("childNodeCount") != len(children):
        return False
    if node.get("shadowRoots") or {"aria-owns", "usemap"} & set(_attributes(node)) or added - {"before", "after"}:
        return False  # A stylesheet can add buttons too.
    return all(map(_holds_no_button, children))


def _is_button(node: dict) -> bool:
    attributes, tag = _attributes(node), str(node.get("nodeName", "")).upper()
    return (tag == "BUTTON" or "button" in attributes.get("role", "").lower().split()
            or tag == "INPUT" and attributes.get("type", "").strip().lower() in _BUTTON_INPUTS)


def _words(button: dict) -> list[str] | None:
    """Every piece of text in a button's markup that could be part of its name; None when some of it is somewhere else."""
    if str(button.get("nodeName", "")).upper() == "INPUT":
        return _input_words(_attributes(button))
    words, waiting = [], [button]
    while waiting:
        node = waiting.pop()
        attributes = _attributes(node)
        if _named_elsewhere(node, attributes, inside=node is not button):
            return None
        words += [attributes[name] for name in ("aria-label", "alt", "title") if name in attributes]
        if node.get("nodeType") == 3:
            words.append(str(node.get("nodeValue", "")))
        waiting += reversed(node.get("children", []))
    return words


def _input_words(attributes: dict[str, str]) -> list[str] | None:
    words = [attributes[name] for name in ("aria-label", "value", "alt", "title") if attributes.get(name, "").strip()]
    unnamed = not words and attributes.get("type", "").strip().lower() in {"submit", "image"}  # Chrome names one itself.
    return None if unnamed or "aria-labelledby" in attributes else words


def _named_elsewhere(node: dict, attributes: dict[str, str], *, inside: bool) -> bool:
    return bool(node.get("pseudoElements") or node.get("shadowRoots") or "aria-labelledby" in attributes
                or inside and str(node.get("nodeName", "")).upper() in _NAMED_ELSEWHERE)


def _could_say_sign_in(words: list[str]) -> bool:
    """Whether some of these pieces, in order, make a sign-in word: which of them the page shows isn't known."""
    pieces = ["".join(word.split()).casefold() for word in words]
    for wanted in (word.replace(" ", "") for word in _SIGN_IN):
        reached = {0}
        for piece in pieces:
            reached |= {at + len(piece) for at in reached if wanted.startswith(piece, at)}
        if len(wanted) in reached:
            return True
    return False


class DisplaySecrets:
    """One check's look around the password fields of one session. An accessibility node's children are read once."""

    def __init__(self, cdp: Session) -> None:
        self.cdp = cdp
        self._client = cast(_Batching, cdp.client if isinstance(cdp, FrameSession) else cdp)
        self._below: dict[str, list[dict]] = {}
        self._hidden: dict[int, bool] = {}
        self._enabled = False

    async def _each(self, method: str, params: list[dict]) -> list[dict]:
        answers: list[dict] = []
        for start in range(0, len(params), _ASKED_AT_ONCE):
            lot = params[start:start + _ASKED_AT_ONCE]
            answers += [answer for answer in await self._client.call_many(self.cdp.session_id, method, lot) if answer is not None]
            if len(answers) != start + len(lot):
                raise BrowserSessionError(PAGE_CHECK_FAILED)
            await asyncio.sleep(0)
        return answers

    async def _describe(self, node_id: int) -> dict:
        return (await self.cdp.call("DOM.describeNode", nodeId=node_id, depth=0)).get("node", {})

    def _above(self, node_id: int) -> list[int]:
        """An element and what holds it, up to its document, or to the shadow root it is in."""
        above = [node_id]
        while isinstance(up := self.cdp.parents.get(above[-1]), int):
            above.append(up)
        return above

    async def holds(self, field: dict) -> bool:
        """Whether a field displays a secret, without using its value; uncertain context stays guarded."""
        signal = bool({"readonly", "disabled"} & set(_attributes(field)))
        above = self._above(cast(int, field.get("nodeId")))
        try:
            # The document's <html>, just under the document. Without its frame Chrome would look in the top document instead.
            frame = (await self._describe(above[-2])).get("frameId") if len(above) > 1 else None
            if not isinstance(frame, str) or not frame:
                return False
            levels = 0
            for parent in above[1:]:
                name = str((await self._describe(parent)).get("nodeName", "")).upper()
                if name == "#DOCUMENT":
                    return signal
                if name in {"FORM", "BODY"}:
                    levels = 3
                elif levels < 3:
                    sign_in, reveals = await self._buttons(frame, parent)
                    if sign_in:
                        return False
                    signal, levels = signal or reveals, levels + 1
                if levels == 3 and not signal or await self._asks_for_more(parent, name):
                    return False
        except BrowserSessionError:
            return False
        return False

    async def _asks_for_more(self, parent: int, name: str) -> bool:
        for selector in (_ACCOUNT_FIELDS, *([_SUBMITS] if name == "FORM" else [])):
            if (await self.cdp.call("DOM.querySelectorAll", nodeId=parent, selector=selector)).get("nodeIds"):
                return True
        return False

    async def _buttons(self, frame: str, node_id: int) -> tuple[bool, bool]:
        """Whether a sign-in button, and one that reveals a secret, is under an element (or is it). The second is only told
        when the first is false."""
        if not self._enabled:
            await self.cdp.call("Accessibility.enable")
            self._enabled = True
        level = [_kept(node) for node in (await self.cdp.call(
            "Accessibility.getPartialAXTree", nodeId=node_id, fetchRelatives=False)).get("nodes", [])]
        level = [{**node, "more": True} for node in level if node["id"] != "0"]  # "0": it has no accessibility node.
        reveals = False
        hidden: list[int] = []
        while level:
            buttons = [node["button"] for node in level if node["button"]]
            if any(map(sign_in_action, buttons)):
                return True, False
            reveals = reveals or any(map(_reveals, buttons))
            hidden += [node["aria_hidden"] for node in level if node["aria_hidden"] is not None]
            level = await self._under(level, frame)
        return await self._any_hidden_sign_in(hidden), reveals

    async def _under(self, level: list[dict], frame: str) -> list[dict]:
        asked = [node["id"] for node in level if node["more"]]
        await self._settle_by_markup({node["id"]: node["markup"] for node in level if node["markup"] and node["id"] not in self._below})
        new = [one for one in asked if one not in self._below]
        answers = await self._each("Accessibility.getChildAXNodes", [{"id": one, "frameId": frame} for one in new])
        for one, answer in zip(new, answers):
            self._below[one] = [_kept(node) for node in answer.get("nodes", [])]
        return [node for one in asked for node in self._below[one]]

    async def _settle_by_markup(self, small: dict[str, dict]) -> None:
        """For each link in a run of text Chrome goes over the whole run again, so one whose markup settles it isn't asked about."""
        answers = await self._each("DOM.describeNode", list(small.values()))
        self._below |= {one: [] for one, answer in zip(small, answers) if _holds_no_button(answer.get("node", {}))}

    async def _any_hidden_sign_in(self, elements: list[int]) -> bool:
        """Whether a button the page hides from assistive technology could be a sign-in one. Chrome tells neither its role nor
        its name, so its markup is read, and one whose name that can't settle counts."""
        new = [one for one in dict.fromkeys(elements) if one not in self._hidden]
        for one, answer in zip(new, await self._each("DOM.describeNode", [{"backendNodeId": one, "depth": 0} for one in new])):
            self._hidden[one] = _is_button(answer.get("node", {})) and await self._could_be_sign_in(one)
        return any(self._hidden[one] for one in elements)

    async def _could_be_sign_in(self, element: int) -> bool:
        button = (await self.cdp.call("DOM.describeNode", backendNodeId=element, depth=-1, pierce=True)).get("node", {})
        words, attributes = _words(button), _attributes(button)
        if words is None or _could_say_sign_in(words):
            return True
        if attributes.get("aria-label", "").strip() or str(button.get("nodeName", "")).upper() not in {"BUTTON", "INPUT"}:
            return False
        # A <label> would name it instead: one around it, or one for its id.
        pushed = (await self.cdp.call("DOM.pushNodesByBackendIdsToFrontend", backendNodeIds=[element])).get("nodeIds", [])
        above = self._above(pushed[0]) if pushed else []
        names = [str(answer.get("node", {}).get("nodeName", "")).upper()
                 for answer in await self._each("DOM.describeNode", [{"nodeId": one, "depth": 0} for one in above])]
        if "LABEL" in names or not names or names[-1] not in {"#DOCUMENT", "#DOCUMENT-FRAGMENT"}:
            return True
        name = re.sub(r"[^\w-]", lambda found: f"\\{ord(found[0]):x} ", attributes.get("id", ""))
        own_root = above[-1]  # Its document, or the shadow root it is in.
        return bool(name and (await self.cdp.call("DOM.querySelectorAll", nodeId=own_root, selector=f'label[for="{name}"]')).get("nodeIds"))

    async def done(self) -> None:
        if self._enabled:
            await self.cdp.call("Accessibility.disable")
