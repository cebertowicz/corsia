"""The workspace history's one ignore gate: a path the person's Git ignore rules keep out is never recorded.

Git answers which rule decides each path (``check-ignore -v``). A registered thread-folder file is the
one exception, and a narrow one: when that rule ignores whole thread trays (``/.threads/*/*``,
``projects/*/.threads/``), in whichever ignore file it is written, it is recorded anyway, since registering
the file is the mark that it is kept. Any other deciding rule keeps it out.

Git names one rule, so a tray line can hide another rule that also keeps the file out. The gate therefore
asks about the same path with the ``.threads`` folder under another name, which a tray line doesn't match.
That answer is wrong for three things: a rule that spells out ``.threads`` and the rules of an ignore file
inside a tray stay hidden, and where a rule ignores the folder and a later one takes ``.threads`` back in by
name, the file is kept out though only the tray line ignores it. The question isn't asked under the lines in
the top ``.gitignore`` that counted before any other did (``_FIRST_LINES``), so nothing they record is lost:
there, a file in a tray's sub-folder is recorded even where another rule also ignores it.

A credential-shaped file name is never recorded, whatever the ignore rules say: history keeps every
commit, so a key saved once could never be taken back out, and a workspace made before the scaffold
carried these lines has no rule for them.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

# The spellings that counted first, only in the .gitignore at the top; and any line that ignores whole trays.
_FIRST_LINES = re.compile(r"/?(projects/\*/)?\.threads(/\*){0,2}/?")
_TRAY_LINE = re.compile(r"(.*/)?\.threads(/\*\*?){0,2}/?")
# The workspace scaffold writes these same names into a new workspace's .gitignore.
CREDENTIAL_NAMES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "id_rsa*", "id_ed25519*")


def _credential(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return any(fnmatchcase(name, pattern) for pattern in CREDENTIAL_NAMES)


def _outside_tray(rel: str) -> str:
    """``rel`` with its thread-tray folder renamed, so only rules that don't spell out ``.threads`` match it."""
    return f"/{rel}".replace("/.threads/", "/.threads-kept/", 1)[1:]


def ignored(repo: Path, rels: list[str], *, tray: bool = False) -> set[str]:
    """The ``rels`` history must not record; ``tray`` judges registered thread-folder files."""
    from infra.guidance_git import _git_bytes

    found = {rel for rel in rels if _credential(rel)}
    rels = [rel for rel in rels if rel not in found]
    if not rels:
        return found
    paths = b"".join(rel.encode(errors="surrogateescape") + b"\0" for rel in rels)
    out = _git_bytes(repo, "check-ignore", "-v", "-z", "--stdin", data=paths, ok=(0, 1))
    fields = out.decode(errors="surrogateescape").split("\0")
    asked_again = []
    for source, _line, pattern, path in zip(*[iter(fields[:-1])] * 4):
        if pattern.startswith("!"):
            continue  # a negated rule decided it: not ignored
        if tray and _TRAY_LINE.fullmatch(pattern):
            if source != ".gitignore" or not _FIRST_LINES.fullmatch(pattern):
                asked_again.append(path)
            continue
        found.add(path)
    if asked_again:
        others = ignored(repo, [_outside_tray(path) for path in asked_again])
        found.update(path for path in asked_again if _outside_tray(path) in others)
    return found
