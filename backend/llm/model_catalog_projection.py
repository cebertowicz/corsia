"""Shared read projection for the API and agent model catalog tool."""

from __future__ import annotations


def _local_server_load(rows: list[dict]) -> dict:
    """Each distinct oMLX server these rows name: how busy its seat was, or ``unreadable``.

    Agents read the catalog before starting a worker and hold no key of their own, so this is the
    only surface where they can see a seat's active and waiting requests. Every server listed is
    one the health sweep reads with CORSIA's own key (:mod:`llm.server_observation`), whether the
    seat runs on this Mac or on the person's LAN: an agent cannot read either one itself, and a
    row's own ``is_local`` still says where it may run.

    The reading is the last sweep pass's, which is why every entry says when it was read. A seat
    that is listed but whose status carries one count and not the other reports ``unreadable``,
    never a count nobody read, and a seat no sweep has read yet carries no ``read_at``. A seat
    that refuses CORSIA's key or answers nothing is not here at all: going offline withdraws its
    models from the catalog, so no row names it and no reading is attached to one.
    """
    from llm.locality import row_server_id
    from llm.server_observation import server_load

    load: dict[str, dict] = {}
    for row in rows:
        if str(row.get("provider") or "").lower() != "omlx":
            continue
        server_id = row_server_id(row)
        if server_id is None or server_id in load:
            continue
        reading = server_load(server_id)
        load[server_id] = {
            "server_name": str(row.get("server_name") or ""),
            **(reading if reading else {"state": "unreadable"}),
        }
    return load


def _thread_model(thread_id: str | None) -> str | None:
    """The model a chat is set to, which its own list keeps after a newer release replaces it."""
    if thread_id is None:
        return None
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT model FROM threads WHERE id=?", (thread_id,)).fetchone()
    finally:
        db.close()
    return row["model"] if row else None


def running_local_threads() -> int:
    """How many chats have a reply running on an oMLX model, whatever started it.

    A chat names its model by selector or by row id. A selector counts by its own name, so it still
    counts after its server is added again under a new id or stops listing the model. A row id says
    nothing by itself: it counts while its row is there.
    """
    from infra.database import get_db

    db = get_db()
    try:
        return db.execute(
            "SELECT COUNT(DISTINCT t.thread_id) FROM active_turns t LEFT JOIN models m ON m.id=t.model "
            "WHERE t.status='running' AND (t.model LIKE 'omlx@%' OR m.litellm_model LIKE 'omlx@%')"
        ).fetchone()[0]
    finally:
        db.close()


def model_catalog_projection(*, thread_id: str | None = None,
                             project_id: str | None = None, account_id: str | None = None,
                             started_by: tuple[str | None, ...] = ()) -> dict:
    """Return the exact live model catalog payload exposed by ``GET /api/models``.

    Rows carry what each model is; a harness row's ``runs_on`` says what each
    permitted account can do with it, whole: status, reason, reset, usage and
    usage check. Its ``runnable`` says whether the model is available: a ready
    permitted sibling covers the selected account's ``usage_limited`` status.
    The selected ``runs_on`` entry still says which account the next turn uses;
    with rollover off, that turn stays held on its selected limited account.
    Without a thread, project or account the scope is the workspace. ``started_by`` reads it for a
    worker those threads would start.
    ``local_server_load`` says how busy each oMLX server behind these rows was, per server
    rather than per row.
    """
    from llm.model_status import get_model_status_rows, scoped_status_rows

    scoped = bool(started_by) or thread_id is not None or project_id is not None or account_id is not None
    rows = (scoped_status_rows(thread_id=thread_id, project_id=project_id, account_id=account_id,
                               started_by=started_by, named=_thread_model(thread_id))
            if scoped else get_model_status_rows())
    return {
        "models": rows,
        "local_server_load": _local_server_load(rows),
    }
