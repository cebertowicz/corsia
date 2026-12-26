"""Which ripgrep the server runs: the copy inside the app, or a source install's own."""

from __future__ import annotations

import subprocess

from infra.platform_paths import app_bundle_root


def ripgrep_program() -> str | None:
    """The ripgrep to start, or None when the app's copy is missing.

    The app starts only the copy it ships, by full path. An ``rg`` on the PATH is another
    program, so the app never falls back to it. A source install and Linux start the ``rg``
    on the PATH, which may not be there.
    """
    bundle = app_bundle_root()
    if bundle is None:
        return "rg"
    program = bundle / "Contents" / "Resources" / "libexec" / "rg"
    return str(program) if program.is_file() else None


def has_ripgrep() -> bool:
    """Whether this install has a ripgrep to run."""
    program = ripgrep_program()
    if program != "rg":
        # The app's build runs its own copy, so a slow first start here must not turn it off.
        return program is not None
    try:
        subprocess.run(["rg", "--version"], capture_output=True, timeout=2)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def ripgrep_command() -> tuple[str, ...]:
    """How every file search starts: the ripgrep this install runs, and the flags each one needs."""
    if (program := ripgrep_program()) is None:
        raise FileNotFoundError("the app's own ripgrep is missing")
    return (program, "--no-config", "--no-follow", "--hidden")
