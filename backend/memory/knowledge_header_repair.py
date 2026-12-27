"""The one-time repair of knowledge entries whose tags made their header unreadable.

A save once joined the header's lines by hand, so a tag such as ``#decision`` left YAML unable to
read any of it, and ``re: launch`` came back as a mapping. The lines still hold the ID, tags and
dates as they were saved. This writes such a header again the way a save does now, and leaves the
rest of the file as it is, byte for byte.

It runs at startup, before anything can save an entry, until one pass has dealt with every damaged
entry; the setting below records that, and later starts skip it. An entry that can't be read or
written is logged and left as it is, and the next start tries again. So is a link that leads out of
the knowledge folder, and the folder itself when it is behind one: the pass runs for no agent, and
only an agent's own access opens a link.

Remove this module once the oldest version an upgrade can start from contains it
(owner: Context, Memory & Learning).
"""
from __future__ import annotations

import os
import re
import stat
from contextlib import closing
from pathlib import Path

from loguru import logger

from infra.time import utc_now_iso
from memory import knowledge_base

_MARKER = "knowledge_base:hand_joined_headers_repaired"
_VALUE = r"([^\s#][^#'\"\n]*?)[ \t]*"  # no save put quotes or a comment here
# Only a hand-joined header has its last date without quotes, so one saved since never matches.
_HAND_JOINED = re.compile(
    rf"---\nid: {_VALUE}\ncategory: {_VALUE}\ntags: \[((?:.|\n(?!created_at: ))*)\]\n"
    rf"created_at: {_VALUE}\nupdated_at: {_VALUE}\n---\n"
)
# A tag that starts with a quote, a line break or a comment: how a person may lay out a list that reads.
_LAID_OUT = re.compile(r"(?:^|,)[ \t]*['\"]|[\r\n]|[ \t]#")


def repaired_text(text: str) -> str | None:
    """``text`` with its header written again, or None when it reads as it was saved or as someone laid it out."""
    header = _HAND_JOINED.match(text)
    if header is None:
        return None
    entry_id, category, line, created_at, updated_at = header.groups()
    tags = [tag for part in line.split(",") if (tag := part.strip(" \t\r\n"))]
    read, _ = knowledge_base._parse_frontmatter(text)
    if read and (read["tags"] == tags or _LAID_OUT.search(line)):
        return None
    return knowledge_base.entry_header(entry_id, category, tags, created_at, updated_at) + text[header.end():]


def _repair(path: Path, target: Path) -> bool:
    """Repair the entry at ``path``, read where it was judged to lead; False when it needs nothing."""
    from doceditor.comment_snapshots import adopt_before_write
    from infra.fs_durability import write_atomic

    before = target.read_bytes()
    try:
        text = repaired_text(before.decode("utf-8"))
    except UnicodeDecodeError:  # no save wrote this
        return False
    if text is None:
        return False
    target = knowledge_base.save_target(path, None)
    adopt_before_write(target, before=before)
    write_atomic(target, text.encode("utf-8"), mode=stat.S_IMODE(target.stat().st_mode))
    return True


def _links_out(target: Path) -> list[Path]:
    """The linked folders and entries under ``target`` that lead out of it."""
    return [
        path for path in sorted(target.rglob("*"))
        if path.is_symlink() and not Path(os.path.realpath(path)).is_relative_to(target)
        and (os.path.isdir(path) or (path.suffix == ".md" and path.name != "README.md" and os.path.isfile(path)))
    ]


def run_startup_repair() -> None:
    """Repair every damaged entry, unless the setting says a pass already has."""
    from infra.database import get_db
    from infra.settings import get_setting, set_setting

    with closing(get_db()) as db:
        if get_setting(_MARKER, db=db):
            return
        try:
            root = knowledge_base._search_root(None, None)
        except ValueError:
            logger.warning("knowledge header repair read no entry: the knowledge folder is behind a link")
            return
        links = _links_out(root[1]) if root else []
        for path in links:
            logger.warning("knowledge header repair did not follow {}: it leads out of the knowledge folder", path)
        repaired, left = 0, len(links)
        for path, target in (knowledge_base._entry_files(root, None) if root else {}).items():
            try:
                repaired += _repair(path, target)
            except (OSError, ValueError) as error:
                left += 1
                logger.warning("knowledge header repair left {} as it is: {}", path, type(error).__name__)
        logger.info("knowledge header repair: {} repaired, {} left for the next start", repaired, left)
        if not left:
            set_setting(_MARKER, {"completed_at": utc_now_iso(), "repaired": repaired}, db=db)
