"""Which ripgrep the server runs: the copy inside the app, or a source install's own."""

from __future__ import annotations

import shutil
from pathlib import Path

from infra.platform_paths import app_bundle_root


def ripgrep_program() -> str | None:
    """The ripgrep to start, or None on a source install that has none.

    The app starts only the copy it ships, by full path, and never an ``rg`` on the PATH,
    which is another program. That copy is part of the app, so it is named even when it is
    missing: the search then fails and names the file, instead of quietly running slower.
    A source install and Linux start the ``rg`` on the PATH, which may not be there.
    """
    bundle = app_bundle_root()
    if bundle is None:
        return shutil.which("rg")
    return str(bundle / "Contents" / "Resources" / "libexec" / "rg")


def ripgrep_command() -> tuple[str, ...]:
    """How every search starts ripgrep: the program, and the flags each one needs.

    ``--no-config`` leaves out the user's own ripgrep settings, which can change results.
    """
    if (program := ripgrep_program()) is None:
        raise FileNotFoundError("ripgrep is no longer on the PATH")
    if not Path(program).is_file():  # in words: a bare "No such file" reads as a wrong search path
        raise FileNotFoundError(f"the app's own ripgrep is missing: {program}")
    return (program, "--no-config", "--no-follow", "--hidden")
