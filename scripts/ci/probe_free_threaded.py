"""Inventory native imports that turn the GIL on in a free-threaded environment."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig

root = Path(sysconfig.get_paths()["platlib"])
env = os.environ.copy()
env.pop("PYTHON_GIL", None)
probe = (
    "import importlib,json,sys; "
    "before=sys._is_gil_enabled(); importlib.import_module(sys.argv[1]); "
    "print('GIL_PROBE='+json.dumps([before,sys._is_gil_enabled()]))"
)
for path in sorted(root.rglob("*.so")):
    relative = path.relative_to(root)
    parts = (*relative.parts[:-1], relative.name.split(".")[0])
    if not all(part.isidentifier() for part in parts[:-1]):
        print(json.dumps({"path": str(relative), "result": "unresolved module name"}), flush=True)
        continue
    name = ".".join(parts)
    result = subprocess.run([sys.executable, "-c", probe, name], env=env,
                            capture_output=True, text=True)
    marker = next((line.removeprefix("GIL_PROBE=") for line in result.stdout.splitlines()
                   if line.startswith("GIL_PROBE=")), None)
    # Eight retained inventories had 1,557 stderr rows, longest 1,854 chars;
    # keep that observed diagnostic with headroom while bounding each JSON row.
    row = {"path": str(relative), "module": name, "returncode": result.returncode,
           "gil": json.loads(marker) if marker else None, "stderr": result.stderr[-2000:]}
    print(json.dumps(row), flush=True)
