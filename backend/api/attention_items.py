"""Read one task or decision by its Activity key, open or closed."""

from fastapi import APIRouter, Depends, HTTPException

from infra.auth import owns_thread, require_user_header_only
from infra.database import get_db
from infra.db_async import run_read
from plans import public

router = APIRouter()


def _read_item(key: str, user_id: str) -> dict:
    db = get_db()
    try:
        item = public.read_activity_item(key, db=db)
        # One answer for an item that is gone, never shown to them, or another person's.
        if item is None or not owns_thread(item["source"]["thread_id"], user_id, db=db):
            raise HTTPException(status_code=404, detail="item not found")
        return item
    finally:
        db.close()


@router.get("/items/{key}")
async def get_item(key: str, user: dict = Depends(require_user_header_only)):
    """The item as its row showed it and how it ended, with no revision or action to change it by."""
    return await run_read(lambda: _read_item(key, user["id"]))
