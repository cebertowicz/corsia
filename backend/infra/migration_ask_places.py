"""Move the person's set-aside review asks from ``plan_ask_deferrals`` to ``ask_places``.

Creates ``ask_places`` and ``person_settings``, seeds each person's zone from the machine's
(UTC when it can't be read, logged), then copies the old deferrals:

- Only rows whose hold is still an open ask are copied (``open_asks_sql``). They collapse to one
  row per document: ``review:<artifact>``, ``person_place='later'``, no day, ``person_set_at`` the
  newest ``deferred_at``, ``ask_instance`` the document's earliest open hold.
- ``user_id`` is the asking plan's person (its owner thread's), else the only person. When it
  can't be resolved, the document is skipped and counted: its ask shows in Today.
- Rows for asks that have closed are counted and dropped with the table.

The check is copied plus skipped against the distinct documents among open deferred holds. The
old table is dropped only when they match. On a mismatch, or if the copy raises, the step logs
both counts as an error, keeps ``plan_ask_deferrals`` in place unread, and completes: the asks it
didn't copy show in Today, and CORSIA always starts. A later step drops the kept table once the
cause is known.

The step's version lives only in ``FROM_VERSION``: if another step takes that number first,
change it here and ``SCHEMA_VERSION`` in ``infra.schema``.

Runs inside the runner's transaction; it never commits or rolls the transaction back.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Any

FROM_VERSION = 228

logger = logging.getLogger(__name__)

# A copy, not an import of the live constant: a migration keeps producing the shape it was
# written for (see ``infra.database_migrations``).
_DDL = (
    """CREATE TABLE IF NOT EXISTS ask_places (
        user_id TEXT NOT NULL,
        ask_key TEXT NOT NULL,
        person_place TEXT CHECK (person_place IN ('later','today')),
        person_until TEXT CHECK (person_until IS NULL OR person_place='later'),
        person_set_at TEXT,
        lead_place TEXT CHECK (lead_place IN ('later','today')),
        lead_until TEXT CHECK (lead_until IS NULL OR lead_place='later'),
        lead_reason TEXT,
        lead_id TEXT,
        lead_marker TEXT,
        lead_set_at TEXT,
        asker_due TEXT,
        asker_id TEXT,
        asker_set_at TEXT,
        ask_instance TEXT,
        orphan_since TEXT,
        PRIMARY KEY (user_id, ask_key)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ask_places_key ON ask_places(ask_key)",
    """CREATE TABLE IF NOT EXISTS person_settings (
        user_id TEXT PRIMARY KEY,
        time_zone TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
)


def migrate_ask_places(conn: sqlite3.Connection) -> None:
    """The step: create the tables, seed zones, move the old deferrals."""
    for statement in _DDL:
        conn.execute(statement)
    if _has_table(conn, "users"):  # every install has it; some hand-built test ladders don't
        seed_time_zones(conn)
    if _has_table(conn, "plan_ask_deferrals"):
        move_deferrals(conn)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def seed_time_zones(conn: sqlite3.Connection, machine_zone: str | None = None) -> int:
    """One zone per person who has none: the machine's, or UTC (logged) when it can't be read."""
    from infra.time import utc_now_iso
    from infra.user_profile import mac_timezone

    zone = machine_zone if machine_zone is not None else mac_timezone()
    if not zone:
        logger.warning("ask places: the machine's time zone could not be read; people start on UTC")
        zone = "UTC"
    cursor = conn.execute(
        "INSERT OR IGNORE INTO person_settings (user_id, time_zone, updated_at)"
        " SELECT id, ?, ? FROM users", (zone, utc_now_iso()),
    )
    return cursor.rowcount


def move_deferrals(conn: sqlite3.Connection) -> dict[str, int]:
    """Copy open deferrals; drop the old table only when the counts match. Never raises."""
    total = int(conn.execute("SELECT COUNT(*) FROM plan_ask_deferrals").fetchone()[0])
    counts: dict[str, int] = {"rows": total}
    conn.execute("SAVEPOINT ask_places_copy")
    try:
        counts.update(_copy(conn))
    except Exception:  # noqa: BLE001 -- the step must never stop CORSIA starting; see module doc
        conn.execute("ROLLBACK TO SAVEPOINT ask_places_copy")
        conn.execute("RELEASE SAVEPOINT ask_places_copy")
        logger.exception("ask places: copying set-aside asks failed; plan_ask_deferrals kept, unread")
        counts["failed"] = 1
        return counts
    conn.execute("RELEASE SAVEPOINT ask_places_copy")
    if counts["copied"] + counts["skipped"] != counts["expected"]:
        logger.error(
            "ask places: copied %d + skipped %d != %d open set-aside documents; plan_ask_deferrals kept, unread",
            counts["copied"], counts["skipped"], counts["expected"],
        )
        return counts
    conn.execute("DROP TABLE plan_ask_deferrals")
    counts["dropped"] = 1
    logger.info(
        "ask places: %d deferral rows; %d open documents copied, %d skipped (no person), "
        "%d rows for closed asks dropped",
        total, counts["copied"], counts["skipped"], counts["closed_rows"],
    )
    return counts


def _copy(conn: sqlite3.Connection) -> dict[str, int]:
    from plans.public import open_ask_artifacts, open_asks_sql

    rows = conn.execute(
        open_asks_sql(
            "l.artifact_id, h.id AS hold_id, p.id AS plan_id, d.deferred_at",
            joins="JOIN plan_ask_deferrals d ON d.hold_id=h.id", by="all",
        ) + " ORDER BY d.deferred_at, h.id",
    ).fetchall()
    newest: dict[str, Any] = {}
    for row in rows:
        newest[str(row["artifact_id"])] = row  # ordered oldest first, so the last one is the newest
    copied = skipped = 0
    for artifact_id, row in newest.items():
        user_id = _person_for_plan(conn, str(row["plan_id"]))
        if user_id is None:
            skipped += 1
            continue
        holds = open_ask_artifacts(conn, artifact_id)
        conn.execute(
            "INSERT INTO ask_places (user_id, ask_key, person_place, person_set_at, ask_instance)"
            " VALUES (?,?,'later',?,?) ON CONFLICT(user_id, ask_key) DO NOTHING",
            (user_id, f"review:{artifact_id}", str(row["deferred_at"]), str(holds[0]["hold_id"])),
        )
    # Counted from the table, not the loop, so a row the insert didn't land shows as a mismatch.
    copied = int(conn.execute(
        "SELECT COUNT(*) FROM ask_places WHERE ask_key LIKE 'review:%' AND person_place='later'"
    ).fetchone()[0])
    open_rows = len({str(row["hold_id"]) for row in rows})
    total = int(conn.execute("SELECT COUNT(*) FROM plan_ask_deferrals").fetchone()[0])
    return {"expected": len(newest), "copied": copied, "skipped": skipped, "closed_rows": total - open_rows}


def _person_for_plan(conn: sqlite3.Connection, plan_id: str) -> str | None:
    from plans.public import ask_place

    return ask_place.person_for_plan(conn, plan_id)


def rebuild_deferrals(conn: sqlite3.Connection) -> int:
    """The down step: rebuild ``plan_ask_deferrals`` from ``review:`` rows the person set aside.

    One row per open hold on that document. Days, lead and asker sides and every other kind are
    lost; those asks show in Today.
    """
    from plans.public import open_ask_artifacts

    conn.execute(
        """CREATE TABLE IF NOT EXISTS plan_ask_deferrals (
               hold_id TEXT PRIMARY KEY REFERENCES plan_node_holds(id),
               deferred_at TEXT NOT NULL
           )"""
    )
    written = 0
    for row in conn.execute(
        "SELECT ask_key, person_set_at FROM ask_places WHERE ask_key LIKE 'review:%' AND person_place='later'"
    ).fetchall():
        for hold in open_ask_artifacts(conn, str(row["ask_key"])[len("review:"):]):
            conn.execute(
                "INSERT OR IGNORE INTO plan_ask_deferrals (hold_id, deferred_at) VALUES (?,?)",
                (str(hold["hold_id"]), str(row["person_set_at"])),
            )
            written += 1
    return written
