"""Prove the relocated app's file and knowledge searches run its own ripgrep.

Run by smoke-macos-bundle.sh with the app's Python, its backend on PYTHONPATH, and an ``rg``
first on the PATH that records any run. ``.gitignore`` is the witness: only ripgrep honors it,
so an ignored file in the results means the Python search ran instead.
"""
import asyncio
from pathlib import Path
import sys

from memory import knowledge_base
from tools.grep import GrepTool
from tools.ripgrep_program import ripgrep_program

shipped, workspace = Path(sys.argv[1]), Path(sys.argv[2])
program = ripgrep_program()
assert program is not None and Path(program).samefile(shipped), f"the server would start {program}"

folder = workspace / "ripgrep-smoke"
(folder / ".git").mkdir(parents=True)
(folder / ".gitignore").write_text("ignored.txt\n")
for name in ("kept.txt", "ignored.txt"):
    (folder / name).write_text("needle\n")
found = asyncio.run(GrepTool(workspace=workspace).execute(pattern="needle", path=str(folder)))
assert found == "kept.txt", f"file search returned: {found}"

knowledge_base.write_entry("Smoke", "The cost (2026) is known.", "facts")
hits = knowledge_base._search_ripgrep("cost (2026)", knowledge_base._search_root(None, None), 5, None)
assert hits and [hit["title"] for hit in hits] == ["Smoke"], f"knowledge search returned: {hits}"
print(f"bundled-ripgrep={program}")
