"""Agent keys, dropdown choice, scrolling, hover and history on a browser session with a saved sign-in.

Each verb is admitted as one fixed command shape (``admitted``), and its result carries no page content
(``ACKNOWLEDGED``).
"""
from __future__ import annotations

import re
from typing import Sequence

VERBS = frozenset({"press", "select", "scroll", "scrollintoview", "hover", "back", "forward"})
# agent-browser's own names for the fixed key list; anything else, modifiers and text included, is refused.
KEYS = ("Enter", "Tab", "Shift+Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
        "Home", "End", "PageUp", "PageDown", "Space", "Backspace", "Delete")
DIRECTIONS = ("up", "down", "left", "right")
# The widest viewport width the pane accepts (browser_pane.Appearance: 7680 px wide, 4320 high), applied in
# every direction: one scroll moves at most that many pixels; further takes more scrolls.
MAX_SCROLL = 7680
KEY_REFUSAL = ("press takes one of these keys only: Enter, Tab, Shift+Tab, Escape, ArrowUp, ArrowDown, "
               "ArrowLeft, ArrowRight, Home, End, PageUp, PageDown, Space, Backspace, Delete. "
               "Type text with browser_fill.")
# For a script a saved sign-in refuses with no review (browser_session_commands._reviewed_script). It names the tools
# that read the page instead, so an agent doesn't stall.
EVAL_REFUSAL = ("This script didn't run. In a browser session with a saved sign-in, browser_eval runs a script only after a "
                "check, and never once a saved login or saved item was filled in the session or when the script starts with '-'. "
                "To read the page, use browser_snapshot (its text, controls and their refs; its list_tabs option "
                "gives each tab's title and URL) or browser_screenshot (what the page shows, a canvas or chart included). "
                "To act on it, use browser_click, browser_fill or browser_input.")
# With launch scripts set up, every command in a session with a saved sign-in or saved login is refused, so this names
# that cause and says to stop: pointing at other browser tools would only send the agent to the next refusal. Only an
# agent's command gets it; the pane shows its own refusal to the person, who keeps the text it had.
LAUNCH_SCRIPTS_REFUSAL = (
    "No browser command can run in this session. The browser is set up to load scripts, extensions, plugins or extra "
    "launch arguments when it starts (in an agent-browser config file or AGENT_BROWSER_ settings on the CORSIA server), "
    "and a session with a saved sign-in or saved login refuses every command while they are set up. Nothing was done. "
    "Don't try other browser tools: they are refused the same way. Stop the website step and tell the person that "
    "the browser's launch scripts, extensions or plugins must be removed before agents can use this sign-in.")
ACKNOWLEDGED = "Done."
# What agent-browser 0.31.2 says for a target that isn't there: it names nothing from the page.
NOT_FOUND = ("Error: agent-browser command failed: Element not found. "
             "Verify the selector is correct and the element exists in the DOM.")
# Its cover message names the covering element (a tag), so a fixed text stands in for it.
COVERED = ("Error: agent-browser command failed: that element is covered by another element at its click point. "
           "Dismiss or interact with the covering element first (it is often a dialog, banner, or sticky header).")
UNUSABLE = "Error: agent-browser command failed: that element couldn't be used."
TARGETED = frozenset({"select", "hover", "scrollintoview"})
# Verbs agent-browser sends as real keyboard, pointer or wheel input. While the person has the pane open they
# would land in the person's focus or move their pointer, so they are refused (AR1: a write runs inside the
# page or not at all). select runs as a page-context write and scrollintoview moves no input, so both stay.
PERSON_INPUT = frozenset({"press", "hover", "scroll"})
PANE_INPUT_REFUSAL = (
    "The person has this browser open, so keys, hover and scrolling by direction would act as their own input, "
    "and nothing was sent. Click the control instead (for Enter, the form's submit button), scroll with a "
    "selector to bring an element into view, or ask the person in chat.")

_REF = re.compile(r"(?:@|ref=)?e\d+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def plain_target(selector: str) -> bool:
    """A snapshot ref or a plain CSS selector; never an engine prefix, XPath, chain or script.

    Plain CSS has '=' only inside an attribute bracket, so any other '=' is refused: whatever characters the
    selector parser allows in an engine name, an engine prefix (text=, xpath=, js=, *name=) needs one.
    """
    if _REF.fullmatch(selector):
        return True
    lowered = selector.lower()
    # The selector parser trims each part, so a check on the untrimmed text could miss a prefix.
    return not (not selector or selector != selector.strip() or selector.startswith(("-", "/", "(", "..", '"', "'")) or
                _equals_outside_brackets(selector) or ">>" in selector or _CONTROL.search(selector) or
                "javascript:" in lowered or "eval(" in lowered)


def _equals_outside_brackets(selector: str) -> bool:
    """Whether an '=' stands outside an attribute bracket; an unclosed bracket or quote counts as one."""
    depth, quote, escaped = 0, "", False
    for char in selector:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif depth and char in "\"'":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == "=" and not depth:
            return True
    return bool(depth or quote)


def admitted(args: Sequence[str]) -> bool:
    """Whether the arguments are exactly one of the fixed shapes of these verbs."""
    command, rest = args[0], args[1:]
    if command == "press":
        return len(rest) == 1 and rest[0] in KEYS
    if command in {"back", "forward"}:
        return not rest
    if command in {"hover", "scrollintoview"}:
        return len(rest) == 1 and plain_target(rest[0])
    if command == "select":
        return len(rest) == 2 and plain_target(rest[0]) and not rest[1].startswith("-")
    if command == "scroll":
        return (1 <= len(rest) <= 2 and rest[0] in DIRECTIONS and
                (len(rest) == 1 or rest[1].isascii() and rest[1].isdigit() and 0 < int(rest[1]) <= MAX_SCROLL))
    return False


def refusal(args: Sequence[str], *, read_tools: bool = False, launch_scripts: bool = False) -> str | None:
    """Why a press outside the key list is refused, so the agent learns the list; with read_tools (a saved sign-in
    with no launch scripts, where other commands still run), why eval is, naming the tools that read the page;
    with launch_scripts, that no command runs at all."""
    if launch_scripts:
        return LAUNCH_SCRIPTS_REFUSAL
    if args[0] == "eval" and read_tools:
        return EVAL_REFUSAL
    return KEY_REFUSAL if args[0] == "press" and not admitted(args) else None


def model_error(args: Sequence[str], text: str) -> str:
    """A target verb's error with nothing from the page in it; only the known not-found text passes through."""
    if args[0] not in TARGETED or not text.startswith("Error:") or text == NOT_FOUND:
        return text
    return COVERED if " is covered by " in text else UNUSABLE


def saved_result(args: Sequence[str], text: str, unfinished: object) -> str:
    """What an agent's command on a saved sign-in returns: a verb that worked says only ACKNOWLEDGED."""
    text = model_error(args, text)
    if args[0] in VERBS and not unfinished and not text.startswith("Error:"):
        # A page that was held by a person or the password guard never reaches the agent through a verb's result.
        return ACKNOWLEDGED
    return text
