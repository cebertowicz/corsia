"""Schema 235 -> 236: where a lead's review of the person's Activity stands.

``activity_rank_nudges`` holds one row per (person, scope). These columns keep the scope's review
and its lead's read of new asks (``plans.ask_review``): when the next review is due, whose review is
open, who read the last one, when it started, what it covered and where its pages begin. Every existing row reads
as never reviewed.

Adds nullable columns only; a second run does nothing. Runs inside the runner's transaction; it
never commits or rolls back.
"""

from __future__ import annotations

import sqlite3

#: Frozen here as literal text: a step keeps writing what it wrote the day it landed.
COLUMNS = (
    ("today_empty", "INTEGER"),
    ("review_at", "TEXT"),
    ("review_lead", "TEXT"),
    ("review_seq", "INTEGER"),
    ("review_started_at", "TEXT"),
    ("review_basis", "TEXT"),
    ("review_pages", "TEXT"),
    ("reviewed_by", "TEXT"),
    ("arrivals_upto", "INTEGER"),
    ("arrivals_pages", "TEXT"),
)


def migrate_235_to_236(conn: sqlite3.Connection) -> None:
    """Add the review columns where the scope row lacks them."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "activity_rank_nudges" not in tables:
        return
    present = {row[1] for row in conn.execute("PRAGMA table_info(activity_rank_nudges)")}
    for name, kind in COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE activity_rank_nudges ADD COLUMN {name} {kind}")
