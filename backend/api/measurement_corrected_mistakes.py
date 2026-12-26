"""Measurement's reads of the corrections agents were asked to sort: the counts, and one list at a time."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import Depends, Query

from api.measurement_scope import validate_scope
from core.correction_points import correction_counts, correction_list
from infra.auth import require_human_user
from infra.database import get_db
from infra.db_async import run_bulk

# Sizes one reply, never what can be read: ``next_offset`` reaches every row. Each read finds every noted
# correction first, so a page of 200 takes about as long as one of 6 (37 and 32 ms over 5,000 corrections)
# and smaller pages would only add requests.
PAGE_MAX = 200


async def _scoped(read, project: str, agent: str, user: dict, *args: Any, **page: Any) -> dict[str, Any]:
    def query() -> dict[str, Any]:
        db = get_db()
        try:
            return read(db, user["id"], validate_scope(db, user["id"], project, agent), *args, **page)
        finally:
            db.close()

    return await run_bulk(query)


def register_corrected_mistakes_routes(router, *, require_user) -> None:
    """Attach both reads to the shared Measurement router without growing its module."""
    @router.get("/corrected-mistakes")
    async def corrected_mistakes(
        project: str = Query(...), agent: str = Query(...), user: dict = Depends(require_user),
    ):
        """Return how many corrections wait to be sorted and how many points were sorted or set aside."""
        return await _scoped(correction_counts, project, agent, user)

    # The rows carry text agents wrote, so a machine credential is refused.
    @router.get("/corrected-mistakes/list")
    async def corrected_mistakes_list(
        name: Literal["waiting", "sorted", "set_aside"] = Query(..., alias="list"),
        project: str = Query(...), agent: str = Query(...),
        limit: int = Query(PAGE_MAX, ge=1, le=PAGE_MAX), offset: int = Query(0, ge=0),
        user: dict = Depends(require_human_user),
    ):
        """Return one page of one list, newest first; ``next_offset`` is null on the last page."""
        return await _scoped(correction_list, project, agent, user, name, limit=limit, offset=offset)
