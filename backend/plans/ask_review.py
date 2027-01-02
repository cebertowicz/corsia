"""A lead's review of the person's Activity: when one is due, open, started and over.

The state is one row per (person, scope) in ``activity_rank_nudges``, and this module is the one
writer of its review columns. The runner's Activity sweep calls ``sweep`` with the list it has
already read; ``attention_rank`` starts a review at its lead's first read and ends it at the last
page. A review is one wake, never a plan task, so it holds no slot in the lead's plan.

One is due when the scope's present lead didn't read its last one, a week after that one ended, when
a priorities file was saved after it started, and when Today empties while Later holds an ask the
lead can move and something it judges by has changed since. A review that is open blocks every other
reason; what changed meanwhile is compared with its start, so the first sweep after its end finds
it. One nobody read is sent again after a week, with its pages kept.

Nothing opens for a lead that is stopped, has no priorities file to judge by, or places no ask here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Collection

from infra import config
from infra.activity_rank_scope import ranker_for
from infra.conductor import WORKSPACE_SCOPE
from infra.database import write_transaction
from plans import plan_wake, service, withheld_projection
from plans.ask_place_rules import LATER, TODAY
from plans.ask_place_sources import read_asks
from plans.withheld_projection import DocumentWords
from prompts import ask_review as text

#: The gap between reviews of one list, as for a plan's own Later (``plans.later_review``).
REVIEW_DAYS = 7

_COLUMNS = ("today_empty", "review_at", "review_lead", "review_seq", "review_started_at", "review_basis",
            "review_pages", "reviewed_by")


@dataclass(frozen=True)
class Review:
    """One scope's stored review; every field None before the first."""

    today_empty: int | None = None
    review_at: str | None = None
    review_lead: str | None = None  # whom the open review was sent to
    review_seq: int | None = None
    review_started_at: str | None = None
    review_basis: str | None = None
    review_pages: str | None = None  # set while a started review is open
    reviewed_by: str | None = None  # who read the last one that ended


def stored(db, user_id: str, scope: str) -> Review:
    """The scope's review as stored now."""
    row = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM activity_rank_nudges WHERE user_id=? AND scope=?", (user_id, scope),
    ).fetchone()
    return Review(*row) if row else Review()


def basis(db, user_id: str, keys: Collection[str]) -> list[str]:
    """The asks a review covers, each as ``key@version``: what it was when the lead judged it."""
    return sorted(f"{key}@{ask.version}" for key, ask in read_asks(db, user_id, keys).items())


def lead_places(key: str) -> bool:
    """Whether a lead places this kind of ask. An email draft is moved only by the person or its own agent."""
    return not key.startswith("draft:")


def placed_by(db, user_id: str, lead_id: str, rows: list[dict[str, Any]], *,
              documents: DocumentWords) -> list[dict[str, Any]]:
    """The rows this lead places, as it may read them: their own project's lead is this one, and
    neither the chat that asked nor the document asked about is withheld from it.
    """
    rows = [row for row in rows if lead_places(row["key"])]
    leads: dict[str | None, bool] = {}
    for project_id in {row["source"].get("project_id") for row in rows}:
        ranker = ranker_for(db, user_id, project_id)[1]
        leads[project_id] = ranker is not None and ranker["thread_id"] == lead_id
    shown = withheld_projection.for_activity(rows, recipient=lead_id, db=db, documents=documents)
    return [read for row, read in zip(rows, shown, strict=True)
            if leads[row["source"].get("project_id")] and read["title"] == row["title"]]


def sweep(read_db, db, *, user_id: str, scope: str, lead_id: str, rows: list[dict[str, Any]],
          documents: DocumentWords, now: str) -> str | None:
    """Open the scope's review if one is due; the lead's id when it was woken.

    This runs every minute for every list, so what costs least is asked first: whose asks they are is
    worked out only for a lead that could take a review now, and their versions are read only when
    Today has just emptied. ``rows`` is the lead's own list, each ask with its place.
    """
    review = stored(read_db, user_id, scope)
    if review.review_lead == lead_id and not _past(review.review_at, now):
        return None
    if not _judges(read_db, lead_id):
        return None
    mine = placed_by(read_db, user_id, lead_id, rows, documents=documents)
    today_empty = int(not any(row["place"] == TODAY for row in rows))
    why = _why(read_db, review, user_id=user_id, lead_id=lead_id, mine=mine,
               emptied=bool(today_empty and review.today_empty == 0), now=now)
    weekly_with_none = not mine and review.review_lead is None and _past(review.review_at, now)
    if why is None and not weekly_with_none and today_empty == review.today_empty:
        return None
    with write_transaction(db, scope="activity_review") as tx:
        if stored(tx, user_id, scope) != review:
            return None  # another sweep, or the lead's own read, moved it since
        if why is not None:
            return _open(tx, review, user_id=user_id, scope=scope, lead_id=lead_id, why=why,
                         today_empty=today_empty, now=now)
        _write(tx, user_id, scope, now, today_empty=today_empty,
               **({"review_at": _week_out(now)} if weekly_with_none else {}))
    return None


def start(tx, user_id: str, scope: str, *, lead_id: str, covers: list[str], pages: str, now: str) -> bool:
    """Record the lead's first read of its open review; False when none is open for it."""
    review = stored(tx, user_id, scope)
    if review.review_lead != lead_id or review.review_pages is not None:
        return False
    _write(tx, user_id, scope, now, review_started_at=now, review_basis=json.dumps(covers), review_pages=pages)
    return True


def turn_page(tx, user_id: str, scope: str, *, lead_id: str, pages: str | None, now: str) -> bool:
    """Record what a started review has served; None for ``pages`` when that was its last page, which ends it."""
    review = stored(tx, user_id, scope)
    if review.review_lead != lead_id or review.review_pages is None:
        return False
    ended = {"review_lead": None, "reviewed_by": lead_id, "review_at": _week_out(now)} if pages is None else {}
    _write(tx, user_id, scope, now, review_pages=pages, **ended)
    return True


def _why(db, review: Review, *, user_id: str, lead_id: str, mine: list[dict[str, Any]], emptied: bool,
         now: str) -> str | None:
    """Why a review goes out now, in the wake's own words, or None."""
    if not mine:
        return None
    started = _instant(review.review_started_at)
    # An open review sent to someone else, or a last one someone else read, means the list has a
    # new lead, who has read none of it.
    if started is None or (review.review_lead or review.reviewed_by) != lead_id:
        return text.ASK_REVIEW_FIRST
    if _past(review.review_at, now):
        return text.ASK_REVIEW_WEEKLY
    from registry.priorities_ownership import priorities_written_after

    if saved := priorities_written_after(lead_id, started, workspace=Path(config.WORKSPACE), db=db):
        return text.ASK_REVIEW_PRIORITIES.format(files=", ".join(named(path) for path in saved))
    if emptied and any(_movable(row) for row in mine) and _changed(db, review, user_id, mine):
        return text.ASK_REVIEW_TODAY_EMPTY
    return None


def _movable(row: dict[str, Any]) -> bool:
    """Whether the lead can bring this Later ask to Today: its own placement, or its asker's date."""
    return row["place"] == LATER and (row["place_reason"] or {}).get("by") in ("lead", "asker")


def _changed(db, review: Review, user_id: str, mine: list[dict[str, Any]]) -> bool:
    """Whether an ask is new or different, or was dated, since the last review started."""
    keys = [row["key"] for row in mine]
    if set(basis(db, user_id, keys)) - set(json.loads(review.review_basis or "[]")):
        return True
    return db.execute(
        "SELECT 1 FROM ask_places WHERE user_id=? AND asker_set_at>? AND ask_key IN (SELECT value FROM json_each(?))"
        " LIMIT 1", (user_id, review.review_started_at, json.dumps(keys)),
    ).fetchone() is not None


def _open(tx, review: Review, *, user_id: str, scope: str, lead_id: str, why: str, today_empty: int,
          now: str) -> str | None:
    """Send the wake and record it as open; a lead that can't take it leaves the review due."""
    seq = (review.review_seq or 0) + 1
    sent = plan_wake.append(
        tx, recipient=lead_id, kind=plan_wake.ACTIVITY_REVIEW, subject_id=scope, revision=seq,
        plan_id=service.ensure_plan("thread", lead_id, db=tx).id,
        content=text.ASK_REVIEW_WAKE.format(scope=_scope_name(tx, scope), why=why),
    )
    if sent is None:
        return None
    _write(tx, user_id, scope, now, today_empty=today_empty, review_at=_week_out(now), review_lead=lead_id,
           review_seq=seq, review_pages=review.review_pages if review.review_lead == lead_id else None)
    return lead_id


def _write(tx, user_id: str, scope: str, now: str, **values: Any) -> None:
    """Set the scope row's review columns, making the row if no note has yet."""
    names = list(values)
    tx.execute(
        f"INSERT INTO activity_rank_nudges(user_id,scope,last_enqueued_at,{','.join(names)})"
        f" VALUES(?,?,?{',?' * len(names)}) ON CONFLICT(user_id,scope) DO UPDATE SET "
        + ", ".join(f"{name}=excluded.{name}" for name in names),
        (user_id, scope, now, *values.values()),
    )


def _judges(db, lead_id: str) -> bool:
    """Whether this lead can take a review: its plan isn't stopped, and a priorities file ranks its work."""
    plan = db.execute("SELECT state FROM plans WHERE owner_kind='thread' AND owner_id=?", (lead_id,)).fetchone()
    return (plan is None or plan["state"] == "active") and has_priorities(db, lead_id)


def has_priorities(db, lead_id: str) -> bool:
    """Whether a priorities file ranks this lead's work: without one it has nothing to judge an ask against.

    Every one of them is opened: ``OSError`` when any can't be, since the lead can't judge by the rest alone.
    """
    from registry.priorities_ownership import read_priorities_files

    try:
        return bool(read_priorities_files(lead_id, workspace=Path(config.WORKSPACE), db=db))
    except UnicodeError as error:
        raise OSError("a priorities file is not text") from error


def named(path: Path) -> str:
    """A priorities file as the wake names it: both are called PRIORITIES.md, so the lead's own says so."""
    return f"your own {path.name}" if ".threads" in path.parts else path.name


def _scope_name(db, scope: str) -> str:
    if scope == WORKSPACE_SCOPE:
        return text.ASK_REVIEW_WORKSPACE
    row = db.execute("SELECT name FROM projects WHERE id=?", (scope,)).fetchone()
    return text.ASK_REVIEW_PROJECT.format(name=row["name"])


def _instant(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _past(value: str | None, now: str) -> bool:
    moment, current = _instant(value), _instant(now)
    return moment is not None and current is not None and moment <= current


def _week_out(now: str) -> str:
    return (datetime.fromisoformat(now.replace("Z", "+00:00")) + timedelta(days=REVIEW_DAYS)).isoformat()
