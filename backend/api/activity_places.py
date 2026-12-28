"""The person's own placement writes for Activity: his time zone, and moving one ask by its key.

Both accept only the signed-in person's session; agent and delegate tokens are refused
(``require_human_user``). A move commits, then the person's open pages re-read Activity; the zone
write pushes nothing.

A move reads the ask's own source once before the write transaction (``ask_place.person_move``
reads it again inside it, by id), so an ask that closed meanwhile is refused rather than placed.
"""

from __future__ import annotations

from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from infra.auth import require_human_user
from infra.database import get_db, write_transaction
from infra.db_async import run_in_db, run_read
from plans.public import PlanInputError, PlanRefusal, ask_for_node, ask_place

router = APIRouter(tags=["activity"])


class TimeZoneBody(BaseModel):
    time_zone: str = Field(min_length=1, max_length=64)


class MoveBody(BaseModel):
    key: str = Field(min_length=3, max_length=200)
    place: Literal["later", "today"] | None
    until: str | None = None


class RestoreBody(BaseModel):
    key: str = Field(min_length=3, max_length=200)
    side: dict[str, Any]


def valid_zone(name: str) -> str:
    """An IANA zone name the server can load, else 422."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=422, detail=f"'{name}' is not a time zone this server knows") from None
    return name


def _write(scope: str, work) -> Any:
    db = get_db()
    try:
        with write_transaction(db, scope=scope):
            return work(db)
    finally:
        db.close()


def _set_zone(user_id: str, time_zone: str) -> None:
    _write("person_time_zone", lambda db: db.execute(
        "INSERT INTO person_settings (user_id, time_zone, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(user_id) DO UPDATE SET time_zone=excluded.time_zone, updated_at=excluded.updated_at",
        (user_id, time_zone, ask_place._now()),
    ))


@router.put("/api/me/time-zone")
async def put_time_zone(body: TimeZoneBody, user: dict = Depends(require_human_user)):
    """The person's browser zone, sent from his own session when it differs from the stored one.

    Pushes no re-read: the sending page re-reads itself, and a push would make the person's other
    devices, in another zone, re-read and could set two zones against each other.
    """
    zone = valid_zone(body.time_zone)
    await run_in_db(lambda: _set_zone(user["id"], zone))
    return {"time_zone": zone}


def _probe_open(user_id: str, key: str) -> None:
    db = get_db()
    try:
        if not ask_place.probe(db, user_id, key).open:
            raise PlanRefusal(ask_place.NO_LONGER_WAITING)
    finally:
        db.close()


async def _person_write(user_id: str, key: str, work) -> Any:
    try:
        await run_in_db(lambda: _probe_open(user_id, key))
        result = await run_in_db(lambda: _write("activity_person_place", work))
    except PlanRefusal as exc:
        raise HTTPException(status_code=409, detail={"code": "ask_closed", "message": str(exc)}) from exc
    except PlanInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ask_place.notify(user_id)
    return result


def _node_ask(user_id: str, node_id: str) -> dict[str, Any]:
    from infra.activity_rank_scope import ranker_for

    db = get_db()
    try:
        _, ranker = ranker_for(db, user_id, None)
        return ask_for_node(db, user_id, node_id, ranker)
    finally:
        db.close()


@router.get("/api/attention/places/nodes/{node_id}")
async def read_node_ask(node_id: str, user: dict = Depends(require_human_user)):
    """The Activity ask a plan row stands for and its place, read as the row's menu opens."""
    return await run_read(lambda: _node_ask(user["id"], node_id))


@router.post("/api/attention/places")
async def post_place(body: MoveBody, user: dict = Depends(require_human_user)):
    """Later (with an optional day), Today, or null to follow the other sides again.

    Returns the side it replaced; sending that back to ``/restore`` is the Undo.
    """
    replaced = await _person_write(user["id"], body.key, lambda db: ask_place.person_move(
        db, user["id"], body.key, body.place, body.until))
    return {"key": body.key, "replaced": replaced}


@router.post("/api/attention/places/restore")
async def post_restore(body: RestoreBody, user: dict = Depends(require_human_user)):
    """Undo: write back exactly the side a move replaced, its set time included."""
    await _person_write(user["id"], body.key, lambda db: ask_place.person_restore(
        db, user["id"], body.key, body.side))
    return {"key": body.key}
