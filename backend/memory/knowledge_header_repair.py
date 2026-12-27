"""The one-time repair of knowledge entries whose tags made their header unreadable.

A save once joined the header's lines by hand, so a tag such as ``#decision`` left YAML unable to
read any of it, and ``re: launch`` came back as a mapping. The lines still hold the ID, tags and
dates as they were saved. This writes such a header again the way a save does now, and leaves the
rest of the file as it is, byte for byte.

It runs at startup, before anything can save an entry, until one pass has dealt with every damaged
entry; the setting below records that, and later starts skip it. An entry that can't be read or
written, or that a link takes elsewhere, is logged and left as it is, and the next start tries again.

Remove this module once the oldest version an upgrade can start from contains it
(owner: Context, Memory & Learning).
"""
from __future__ import annotations

import re
import stat
from contextlib import closing
from pathlib import Path

from loguru import logger

from infra.time import utc_now_iso
from memory import knowledge_base

_MARKER = "knowledge_base:hand_joined_headers_repaired"
# Only a hand-joined header has its last date without quotes, so one saved since never matches.
_HAND_JOINED = re.compile(
    r"---\nid: (.+)\ncategory: (.+)\ntags: \[((?:.|\n(?!created_at: ))*)\]\ncreated_at: (.+)\nupdated_at: (\d.*)\n---\n"
)


def repaired_text(text: str) -> str | None:
    """``text`` with its header written again, or None when its tags already read as they were saved."""
    header = _HAND_JOINED.match(text)
    if header is None:
        return None
    entry_id, category, line, created_at, updated_at = header.groups()
    tags = [tag.strip(" ") for tag in line.split(",") if tag.strip(" ")]
    read, _ = knowledge_base._parse_frontmatter(text)
    # A tag in quotes that reads was quoted by whoever edited the file, so the quotes are not part of it.
    if read and (read["tags"] == tags or any(tag[0] in "\"'" for tag in tags)):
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


def run_startup_repair() -> None:
    """Repair every damaged entry, unless the setting says a pass already has."""
    from infra.database import get_db
    from infra.settings import get_setting, set_setting

    with closing(get_db()) as db:
        if get_setting(_MARKER, db=db):
            return
        root = knowledge_base._search_root(None, None)
        repaired = left = 0
        for path, target in (knowledge_base._entry_files(root, None) if root else {}).items():
            try:
                repaired += _repair(path, target)
            except (OSError, ValueError) as error:
                left += 1
                logger.warning("knowledge header repair left {} as it is: {}", path, type(error).__name__)
        logger.info("knowledge header repair: {} repaired, {} left for the next start", repaired, left)
        if not left:
            set_setting(_MARKER, {"completed_at": utc_now_iso(), "repaired": repaired}, db=db)
