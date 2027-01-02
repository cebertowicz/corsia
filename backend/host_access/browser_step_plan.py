"""Plan reads, writes and interruption delivery for browser steps."""
from __future__ import annotations

import importlib
import uuid

from infra.database import get_db


def step_row_state(node_id: str | None) -> str | None:
    """The row's ended state, or None while it is still open."""
    if node_id is None:
        raise RuntimeError("browser step has no plan row")
    public = importlib.import_module("plans.public")
    db = get_db()
    try:
        node = public.node_row(db, node_id)
    finally:
        db.close()
    if node["state"] in public.TERMINAL_STATES:
        return str(node["state"])
    return "archived" if node["archived_at"] is not None else None


def write_interruption_wake(thread_id: str, node_id: str, session: str | None, *, shutdown: bool) -> None:
    from events.delivery import enqueue_event_wake, start_idle_after_commit
    from infra.database import write_transaction
    from plans.public import node_row

    with write_transaction(None, scope="browser_step_interrupted") as db:
        title = node_row(db, node_id)["title"]
        summary = (f'The shared browser closed or restarted, without you closing it, before the person finished a step you raised ("{title}"). '
                   'The step is still in their Needs you. Open the same page in the browser again and raise '
                   'the step again; it keeps the same step.')
        message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"browser.person_step_interrupted:{node_id}:{session}"))
        enqueue_event_wake(thread_id, "browser.person_step_interrupted", summary, message_id=message_id, db=db)
        if not shutdown:
            start_idle_after_commit(db, thread_id)


def plan_write(operation: str, *args: object, **kwargs: object) -> str | None:
    """Use plans.public in a dedicated off-loop connection."""
    public = importlib.import_module("plans.public")
    db = get_db()
    try:
        return getattr(public, operation)(db, *args, **kwargs)
    finally:
        db.close()
