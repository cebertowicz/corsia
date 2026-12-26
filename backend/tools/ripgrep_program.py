"""Which ripgrep the server runs: the copy inside the app, or a source install's own."""

from __future__ import annotations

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
