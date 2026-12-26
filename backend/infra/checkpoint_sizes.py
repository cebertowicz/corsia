"""The saved sizes of an installed checkpoint: one small row beside it, numbers only.

The install adds the row with no sizes, in its own transaction.
``core.checkpoint_sizes`` works the numbers out just after that commits and fills
them in, and the ``restart_holds`` audit read looks them up. No text, entry id or
title is ever stored here. This module is the one home of the stored form, so the
lists it packs are written and read in the same order.

A row whose sizes are still NULL was not saved: CORSIA stopped before the save,
or the save failed and was logged. The report counts it and never reads it as
zero. A checkpoint with no row was installed before this table existed.
"""

from __future__ import annotations

import json
import sqlite3
from typing import NamedTuple

from infra.database import write_transaction

#: Raise it when a renderer change moves the sizes without a change in what is
#: held: sizes from two forms must never be compared.
FORM_VERSION = 1

#: Stored in place of a part's size. Never 0, which is a measured size.
NOT_CAPTURED = "not_captured"
UNREADABLE = "unreadable"


class FilesSize(NamedTuple):
    """The files list as delivered, and how many files it shows and leaves out."""

    bytes: int
    shown: int
    left_out: int


class KeptSize(NamedTuple):
    """Messages between the boundary and the install, at their stored size."""

    messages: int
    stored_bytes: int


class KindSizes(NamedTuple):
    """One kind of saved entry in one checkpoint.

    ``held`` is how many entries. ``bands`` holds a count and a size for each of ``AGE_BANDS``, in order.
    ``carried`` has one number per entry: how many of the thread's installed
    checkpoints it has been in since the first that held it, this one included.
    """

    held: int
    bytes: int
    never_reviewed: int
    bands: list[int]
    carried: list[int]


#: Time since an entry was last changed or reviewed, whichever is later. The
#: edges are the requirement this record was agreed on: upkeep of saved entries
#: aims for under 5% untouched for 14 days or more, and 30 days splits those by
#: how late they are. They only sort the numbers; nothing is stopped or dropped
#: by them. Unknown: the live entry is no longer the revision saved here.
AGE_BANDS = ("under_14d", "14_to_30d", "over_30d", "age_unknown")


def pack(sizes: dict) -> str:
    """The stored text for one checkpoint's sizes (named tuples become lists)."""
    return json.dumps({"v": FORM_VERSION, **sizes}, separators=(",", ":"))


def unpack(stored: str) -> dict:
    """One stored text with its lists named again."""
    sizes = json.loads(stored)
    if isinstance(sizes["files"], list):
        sizes["files"] = FilesSize(*sizes["files"])
    sizes["kept"] = KeptSize(*sizes["kept"])
    if isinstance(sizes["entries"], dict):
        sizes["entries"] = {kind: KindSizes(*row) for kind, row in sizes["entries"].items()}
    return sizes


def add_unsaved_row(db: sqlite3.Connection, generation_order: int, thread_id: str, installed_at: str) -> None:
    """Record, inside the install's own write, that this checkpoint's sizes are still to be saved.

    So an unsaved checkpoint is a stored fact. Finding one later from
    ``checkpoints`` would read its install time, which lies past the row's large text.
    """
    db.execute(
        "INSERT OR IGNORE INTO checkpoint_sizes (generation_order,thread_id,installed_at) VALUES (?,?,?)",
        (generation_order, thread_id, installed_at),
    )


def save_sizes(checkpoint_id: str, sizes_json: str) -> bool:
    """Fill in one checkpoint's sizes; False when its row is gone or already has them.

    A chat deleted since the sizes were worked out has no row left to fill, and a
    second announcement of the same install keeps the first sizes.
    """
    with write_transaction(None, scope="checkpoint_sizes_save") as db:
        return db.execute(
            "UPDATE checkpoint_sizes SET sizes_json=? WHERE sizes_json IS NULL "
            "AND generation_order=(SELECT generation_order FROM checkpoints WHERE id=?)",
            (sizes_json, checkpoint_id),
        ).rowcount == 1


def delete_thread_sizes(db: sqlite3.Connection, thread_id: str) -> None:
    """Drop a thread's size rows. Call it before its checkpoints are deleted."""
    db.execute(
        "DELETE FROM checkpoint_sizes WHERE generation_order IN "
        "(SELECT generation_order FROM checkpoints WHERE thread_id=?)",
        (thread_id,),
    )
