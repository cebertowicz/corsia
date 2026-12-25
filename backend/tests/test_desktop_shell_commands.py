"""The desktop shell's four hand-kept command lists name the same commands.

The shell's own tests check who may call each command in their `SHELL_COMMANDS` list, so that list
must match the commands the shell builds, grants and handles.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

SRC_TAURI = Path(__file__).resolve().parents[2] / "desktop" / "src-tauri"


def _block(source: str, start: str) -> str:
    """The text between ``start``, which must appear once, and the next closing bracket."""
    assert source.count(start) == 1, start
    return source.split(start)[1].split("]")[0]


def _command_lists() -> dict[str, list[str]]:
    lib = (SRC_TAURI / "src" / "lib.rs").read_text(encoding="utf-8")
    build = (SRC_TAURI / "build.rs").read_text(encoding="utf-8")
    capabilities = json.loads((SRC_TAURI / "capabilities" / "default.json").read_text(encoding="utf-8"))
    # The tests below the app code build small handlers of their own.
    handler = _block(lib.split("\nmod tests {")[0], "tauri::generate_handler![")
    return {
        "build.rs": re.findall(r'"(\w+)"', _block(build, ".commands(&[")),
        "capabilities": [
            item.removeprefix("allow-").replace("-", "_")
            for item in capabilities["permissions"]
            if isinstance(item, str) and item.startswith("allow-")
        ],
        "handler": [name.strip().split("::")[-1] for name in handler.split(",") if name.strip()],
        "SHELL_COMMANDS": re.findall(r'"(\w+)"', _block(lib, "const SHELL_COMMANDS: &[&str] = &[")),
    }


def test_every_command_list_names_the_same_commands() -> None:
    lists = _command_lists()
    expected = sorted(lists["build.rs"])
    assert expected
    for name, commands in lists.items():
        assert sorted(commands) == expected, name
