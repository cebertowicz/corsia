"""The folders of scripts still registered to run, which cleanup leaves alone."""

from __future__ import annotations

from pathlib import Path

from automation.public import registered_scripts
from infra.path_resolve import resolve_with_memo

#: The source of a script's marks. They alone reach every work area below their folder.
SCRIPT = "script"

__all__ = ["SCRIPT", "registered_scripts", "script_marks"]


def script_marks(scripts: list[tuple[str, str | None]], memo: dict[Path, Path]) -> list[tuple[Path, str | None, str]]:
    """One Keep record per folder a registered script runs from.

    The whole folder, because an approval covers and a run loads all of it
    (``automation.script_tree``). An active script's record is undated: it holds for as
    long as the script is registered. A paused one counts as a Keep made the day it was
    paused. A folder reached through a link counts as written and where it leads.
    """
    marks: dict[tuple[Path, str | None, str], None] = {}
    for path, paused_at in scripts:
        folder = Path(path).parent
        for place in (folder, resolve_with_memo(folder, memo)):
            marks[place, paused_at, SCRIPT] = None
    return list(marks)
