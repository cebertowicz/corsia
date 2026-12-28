"""Cleanup's durable removal record and the Files lists that saw it."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from infra.database import write_transaction
from registry import models
from registry.holding import holding_name
from registry.keep_facts import invalidate
from registry.path_spelling import Respelling
from registry.view import _pane_visible_where


def _names_nothing(path: str) -> bool:
    """Whether the volume says no file has this path, in any spelling."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def active_identities(db) -> list[tuple[str, str]]:
    """The id and path, as registered, of every active identity that names a file."""
    return [(row[0], row[1]) for row in db.execute(
        "SELECT id, path FROM artifact_identities WHERE state='active' AND path IS NOT NULL "
        "AND path != '' AND instr(path, '://')=0 ORDER BY id")]


def taken_with(path: Path, identities: Iterable[tuple[str, str]], *, is_folder: bool,
               held: Path) -> list[tuple[str, str, bool]]:
    """Which ``identities`` name an entry moved from ``path`` into the folder ``held``, or something in it.

    Each is ``(id, path as registered, names the entry itself)``. The move is what
    makes this readable from the volume: names are compared where the entry sits now.
    """
    respell = Respelling([path], held={path: held})
    taken = []
    for artifact_id, text in identities:
        named = respell(Path(text))
        if named == path or (is_folder and path in named.parents):
            taken.append((artifact_id, text, named == path))
    return taken


_IDENTITY_EVIDENCE_SQL = """SELECT i.id,i.state,i.path,i.updated_at,r.id,r.updated_at
    FROM artifact_identities i LEFT JOIN artifact_registrations r ON r.artifact_id=i.id
    WHERE i.id IN (SELECT value FROM json_each(?)) ORDER BY i.id,r.id"""


def identity_evidence(db, ids: Iterable[str]) -> dict[str, list[tuple]]:
    """Identity and registration versions, using only the indexed candidates' rows."""
    ids = list(ids)
    if not ids:
        return {}
    evidence: dict[str, list[tuple]] = {}
    for row in db.execute(_IDENTITY_EVIDENCE_SQL, (json.dumps(ids),)):
        evidence.setdefault(row[0], []).append(tuple(row[1:]))
    return evidence


def retirement_candidates(db, taken: list[tuple[str, str, bool]]) -> dict[str, list[tuple]]:
    """Read registration evidence before checking whether the old names were reused."""
    evidence = identity_evidence(db, (artifact_id for artifact_id, _, _ in taken))
    return {artifact_id: rows for artifact_id, path, _ in taken
            if (rows := evidence.get(artifact_id)) and rows[0][:2] == ('active', path) and _names_nothing(path)}


@dataclass(frozen=True)
class TakenIdentities:
    pane_ids: list[str]
    retire: list[tuple[str, str | None]]


def _identities(connection, canonical: str, *, is_folder: bool,
                taken: TakenIdentities | None) -> tuple[list, str, tuple[str, ...]]:
    """The identities this removal retires, and the SQL and values matching every one it showed."""
    if taken is not None:
        return taken.retire, "i.id IN (SELECT value FROM json_each(?))", (json.dumps(taken.pane_ids),)
    # A removed folder takes every identity at or under its canonical path:
    # its own row plus anything below it. The range's upper bound is the
    # separator's next character, so a sibling that merely shares the
    # folder's prefix text ('a' vs 'ab') never matches; the same idiom
    # keep_facts.invalidate uses for a changed path.
    if is_folder:
        match = "(i.path=? OR (i.path>=? AND i.path<?))"
        parameters: tuple[str, ...] = (canonical, canonical + "/", canonical + "0")
    else:
        match = "i.path=?"
        parameters = (canonical,)
    rows = connection.execute(
        f"SELECT i.id, i.path FROM artifact_identities i WHERE i.state='active' AND {match} ORDER BY i.id",
        parameters,
    ).fetchall()
    return rows, match, parameters


def is_recorded(db, path: Path, at: datetime) -> bool:
    """Whether the removal of ``path`` at exactly ``at`` has its Deleted record."""
    return db.execute("SELECT 1 FROM file_removals WHERE path=? AND removed_at=?",
                      (str(path), at.isoformat())).fetchone() is not None


def record_removal(path: str | Path, *, owner_thread_id: str | None, is_folder: bool,
                   db, now: datetime | None = None,
                   taken: TakenIdentities | None = None) -> int:
    """Record one removed entry and retire its identities in the same transaction.

    For an entry moved aside, ``taken`` carries the pane identities and the subset
    still eligible for retirement. Its canonical ``path`` is used as given.
    """
    now = now or datetime.now(timezone.utc)
    canonical = str(path) if taken is not None else str(Path(path).expanduser().resolve(strict=False))
    with write_transaction(db, scope="record_cleanup_removal") as connection:
        invalidate(connection, canonical)
        identities, pane_match, match_parameters = _identities(
            connection, canonical, is_folder=is_folder, taken=taken)
        ids = [row[0] for row in identities]
        where, parameters = _pane_visible_where()
        # Bind the thread slot to each registration's own thread to apply the
        # exact live-pane predicate to every thread in one query.
        every_thread = where.replace("r.parent_thread_id=?", "r.parent_thread_id=r.parent_thread_id", 1)
        visible = connection.execute(
            f"""SELECT DISTINCT r.parent_thread_id FROM artifact_identities i
                JOIN artifact_registrations r ON r.artifact_id=i.id
                WHERE {every_thread} AND {pane_match}""", (*parameters, *match_parameters),
        ).fetchall()
        if is_folder:
            # The folder's row names an identity at the folder's own path, if any;
            # a child file's id would mislabel the folder row.
            removal_artifact_id = next((row[0] for row in identities if row[1] == canonical), None)
        else:
            removal_artifact_id = ids[0] if ids else None
        removal_id = connection.execute(
            "INSERT INTO file_removals(path,removed_at,owner_thread_id,is_folder,artifact_id) VALUES (?,?,?,?,?)",
            (canonical, now.isoformat(), owner_thread_id, int(is_folder), removal_artifact_id),
        ).lastrowid
        connection.executemany(
            "INSERT INTO file_removal_panes(removal_id,thread_id) VALUES (?,?)",
            [(removal_id, row[0]) for row in visible],
        )
        for artifact_id in ids:
            models.retire(artifact_id, tombstone=True, cause="cleanup", db=connection)
        return removal_id


def expire_removals(db, now: datetime) -> None:
    """Expire Deleted records and their pane entries, except one whose bytes are still held.

    Without its record a held entry reads as never removed, and settling would put
    back whatever is left of it. The list stops showing a record at 30 days either way.
    """
    # FK7: approved file keep and cleanup design, project owner's decision 2026-12-01.
    cutoff = (now - timedelta(days=30)).isoformat()
    old = db.execute("SELECT id,path,removed_at FROM file_removals WHERE julianday(removed_at)<julianday(?)",
                     (cutoff,)).fetchall()
    gone = json.dumps([row[0] for row in old if _names_nothing(
        os.path.join(os.path.dirname(row[1]), holding_name(datetime.fromisoformat(row[2]))))])
    with write_transaction(db, scope="file_cleanup_expire_receipts") as connection:
        connection.execute("DELETE FROM file_removal_panes WHERE removal_id IN (SELECT value FROM json_each(?))",
                           (gone,))
        connection.execute("DELETE FROM file_removals WHERE id IN (SELECT value FROM json_each(?))", (gone,))


def removed_for_thread(db, thread_id: str, now: datetime) -> list[dict]:
    """List only entries present on this thread's pane when cleanup removed them."""
    # FK7: approved file keep and cleanup design, project owner's decision 2026-12-01.
    cutoff = (now - timedelta(days=30)).isoformat()
    rows = db.execute(
        """SELECT d.path,d.removed_at,d.is_folder,d.artifact_id FROM file_removal_panes p
           JOIN file_removals d ON d.id=p.removal_id
           WHERE p.thread_id=? AND julianday(d.removed_at)>=julianday(?)
           ORDER BY d.removed_at DESC,d.id DESC""", (thread_id, cutoff),
    ).fetchall()
    return [dict(row) for row in rows]
