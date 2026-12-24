#!/usr/bin/env python3
"""Rewrite backend/llm/omlx_requirements.lock for the oMLX release that omlx_release.py pins.

Run it in the change that moves OMLX_VERSION, on an Apple silicon Mac, with Python 3.11
(the wheel installs on no other version):

    python3.11 scripts/update_omlx_lock.py
"""

from __future__ import annotations

import json
import re
import runpy
import subprocess
import sys
from pathlib import Path

LLM = Path(__file__).resolve().parents[1] / "backend" / "llm"
LOCK = LLM / "omlx_requirements.lock"
HEADER = """\
# Exact versions of the packages oMLX needs, for the app build and the source install.
# Written by scripts/update_omlx_lock.py. The omlx line makes pip refuse this list for any
# other oMLX release. Packages that oMLX itself fixes to a Git commit are left out.
# If you change a version by hand, also add every new package it needs: pip installs a package
# missing from this list at its newest version, without an error.
"""


def lock_text(version: str, report: dict) -> str:
    """Pin everything pip resolved from the package index, plus the oMLX release itself."""
    pins = {f"omlx=={version}"}
    for item in report["install"]:
        if not item["is_direct"]:
            name = re.sub(r"[-_.]+", "-", item["metadata"]["name"]).lower()
            pins.add(f"{name}=={item['metadata']['version']}")
    return HEADER + "\n".join(sorted(pins)) + "\n"


def main() -> None:
    release = runpy.run_path(str(LLM / "omlx_release.py"))
    version = release["OMLX_VERSION"]
    wheel = (f"https://github.com/jundot/omlx/releases/download/v{version}/"
             f"omlx-{version}-cp311-cp311-macosx_15_0_universal2.whl#sha256={release['OMLX_SHA256']}")
    resolved = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet", "--report", "-", wheel],
        check=True, stdout=subprocess.PIPE, text=True,
    )
    LOCK.write_text(lock_text(version, json.loads(resolved.stdout)))


if __name__ == "__main__":
    main()
