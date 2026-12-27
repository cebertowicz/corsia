"""On a person's Mac, a Chrome that a test starts stays hidden, even when the test asks for a window.

macOS puts a Chrome with a window in the Dock and brings it to the front, so a local run would take the screen and the
keyboard from whoever is using the Mac. Every start in the test process goes through ``subprocess.Popen``, asyncio's
included, so the one switch is added there. CI keeps its real windows: nobody works on those machines.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
import warnings
from pathlib import PurePath
from typing import Any

HIDDEN = "--headless=new"
KEPT_HIDDEN = "a test asked for a Chrome window; on this Mac it ran hidden, so this run says nothing about a real window"
_CHROMES = ("Google Chrome", "Chromium")


def hidden_argv(argv: Any) -> Any:
    """``argv`` with the hidden switch, when it starts a Chrome on a profile that would open a window."""
    if not isinstance(argv, (list, tuple)) or not argv:
        return argv
    words = [os.fsdecode(word) for word in argv]
    if (not PurePath(words[0]).name.startswith(_CHROMES)
            or not any(word.startswith("--user-data-dir=") for word in words)
            or any(word.startswith(("--headless", "--type=")) for word in words)):
        return argv
    return [words[0], HIDDEN, *words[1:]]


def install() -> None:
    """Keep every Chrome this process starts hidden, on a Mac outside CI."""
    if sys.platform != "darwin" or os.environ.get("CI"):
        return
    start = subprocess.Popen.__init__

    @functools.wraps(start)
    def hidden_start(self: Any, args: Any, *rest: Any, **options: Any) -> None:
        kept = hidden_argv(args)
        if kept is not args:
            warnings.warn(KEPT_HIDDEN, stacklevel=2)
        start(self, kept, *rest, **options)

    subprocess.Popen.__init__ = hidden_start  # type: ignore[method-assign]
