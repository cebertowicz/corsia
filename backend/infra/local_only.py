"""Local-only thread policy at model-admission and agent-send boundaries.

Each thread row stores its own ``local_only``. A new thread inherits it from its
parents, its creating agent, and their projects' cloud-off policies when crossing
project boundaries. Turning it on or off writes it down the family (``spawned_by`` /
``parent_thread_id``) in one statement.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import ParamSpec, TypeVar

from infra.model_switch_inputs import next_input_model
from llm.locality import locality_refusal
from llm.locality import cloud_off_project_ids, locality_cause, project_cloud_models_off
from prompts.cloud_off import local_only_text

_P = ParamSpec("_P")
_R = TypeVar("_R")

LOCAL_ONLY_REFUSAL_CODE = "local_only_requires_local_model"
_ANCESTOR_DEPTH = 64

#: The thread and every thread under it through the family links.
_FAMILY_SQL = (
    "WITH RECURSIVE family(id,user_id) AS ("
    "SELECT id,user_id FROM threads WHERE id=? UNION "
    "SELECT thread.id,thread.user_id FROM threads AS thread JOIN family "
    "ON (thread.spawned_by=family.id OR thread.parent_thread_id=family.id) "
    "AND thread.user_id=family.user_id) "
)


@dataclass(eq=False)
class LocalityRefused(Exception):
    """A model binding the thread's Local only setting refuses.

    Not a ``ValueError``: no layer's generic error handling may reinterpret it.
    Each audience renders its own text from these fields. It is raised inside a write,
    and ``names_ready_models`` adds the ready local models once that write has ended.
    """

    cause: str
    selector: str
    ready_local_selectors: tuple[str, ...] = ()
    spawn: bool = False

    code = LOCAL_ONLY_REFUSAL_CODE

    def __str__(self) -> str:
        return local_only_text(
            self.selector, list(self.ready_local_selectors), cause=self.cause, spawn=self.spawn)


def _is_cloud(selector: str, *, db: sqlite3.Connection) -> bool:
    from llm.resolution import catalog_row

    row = catalog_row(selector, db=db) or {"litellm_model": selector}
    return locality_refusal(row, thread_local_only=True, project_id=None, db=db) is not None


def _ready_local_selectors() -> tuple[str, ...]:
    from llm.model_status import catalog_base_rows

    return tuple(sorted({
        str(status["litellm_model"])
        for status in catalog_base_rows()
        if status.get("is_local") is True
        and status.get("status") == "ready"
        and status.get("litellm_model")
    }))


def names_ready_models(write: Callable[_P, _R]) -> Callable[_P, _R]:
    """Wrap the function that owns a write, so its refusal names the ready local models.

    They are read after the write has ended: building the model list inside it would hold the
    database's one write lock, and would close the pooled connection the write is running on.
    """
    @functools.wraps(write)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return write(*args, **kwargs)
        except LocalityRefused as refused:
            refused.ready_local_selectors = _ready_local_selectors()
            raise

    return run


def require_local_only_model(
    model: str | None,
    *,
    thread_local_only: bool,
    cloud_off: bool = False,
    db: sqlite3.Connection,
    spawn: bool = False,
    thread_id: str | None = None,
) -> None:
    """Raise ``LocalityRefused`` when a thread held to local models would bind a cloud model.

    ``cloud_off`` says a new thread is held by the project it was started from.
    """
    cause = locality_cause(thread_local_only=thread_local_only, cloud_off=cloud_off)
    if cause is None or not isinstance(model, str) or not model.strip():
        return
    selector = model.strip()
    if not _is_cloud(selector, db=db):
        return
    _emit("local_only.refused", thread_id, {"cause": cause, "spawn": spawn})
    raise LocalityRefused(cause, selector, spawn=spawn)


def inherited_cause(ids: tuple[str | None, ...], *, project_id: str | None, db: sqlite3.Connection) -> str | None:
    """Why a new thread in ``project_id`` started from these threads runs local models only, else None.

    It takes each thread's own setting, and the cloud-off policy of a project it leaves. The one
    answer for creating the thread and for the model check before it (``account_catalog``).
    """
    found = [thread_id for thread_id in dict.fromkeys(ids) if thread_id]
    if not found:
        return None
    row = db.execute(
        "SELECT MAX(t.local_only), MAX(t.project_id IS NOT ? AND COALESCE(p.cloud_models_off, 0)) "
        "FROM threads t LEFT JOIN project_inference_policies p ON p.project_id = t.project_id "
        f"WHERE t.id IN ({','.join('?' * len(found))})", (project_id, *found),
    ).fetchone()
    return locality_cause(thread_local_only=bool(row[0]), cloud_off=bool(row[1]))


def start_cause(
    started_by: tuple[str | None, ...], *, project_id: str | None, db: sqlite3.Connection, local_only: bool = False,
) -> str | None:
    """Why an agent can't start a cloud model in ``project_id``: a chat's Local only setting or a project's policy."""
    inherited = inherited_cause(started_by, project_id=project_id, db=db)
    return locality_cause(thread_local_only=local_only or inherited == "thread_local_only",
                          cloud_off=inherited is not None or project_cloud_models_off(project_id, db=db))


@names_ready_models
def require_startable_model(
    model: str, *, project_id: str | None, started_by: tuple[str | None, ...], spawn: bool = True,
) -> None:
    """Raise ``LocalityRefused`` when an agent can't start a chat on ``model`` in ``project_id``.

    With ``spawn`` off, the chat is ``started_by`` itself, moving to ``model`` in its own project.

    The agent route's check, with the answer the agent tools give. ``create_fresh_thread`` leaves out the
    new chat's own project: a person's chat may open on a cloud model there, and its turns are held.
    """
    from infra.database import get_db

    db = get_db()
    try:
        cause = start_cause(started_by, project_id=project_id, db=db)
        require_local_only_model(
            model, thread_local_only=cause == "thread_local_only", cloud_off=cause == "project_cloud_off",
            db=db, spawn=spawn, thread_id=next(filter(None, started_by), None))
    finally:
        db.close()


def local_only_sources(
    thread_ids: list[str], *, db: sqlite3.Connection,
) -> dict[str, tuple[str, str | None]]:
    """The nearest Local-only ancestor (id, title) holding each thread's setting.

    The one answer to "is this setting locked to a parent?" for the thread list
    and the turn-off refusal. Turning Local only on writes it down the family, so
    only a thread that is itself Local only and has a parent link can have one:
    the walk starts from those, keeps the same user's threads, never names the
    thread itself, and stops after ``_ANCESTOR_DEPTH`` links.
    """
    if not thread_ids:
        return {}
    placeholders = ",".join("?" for _ in thread_ids)
    ancestors = db.execute(
        "WITH RECURSIVE ancestors(root_id, user_id, id, depth) AS ("
        "SELECT child.id, child.user_id, parent.id, 1 FROM threads AS child "
        "JOIN threads AS parent ON parent.id IN (child.spawned_by, child.parent_thread_id) "
        f"WHERE child.id IN ({placeholders}) AND child.local_only=1 "
        "UNION "
        "SELECT ancestors.root_id, ancestors.user_id, parent.id, ancestors.depth + 1 FROM ancestors "
        "JOIN threads AS child ON child.id=ancestors.id "
        "JOIN threads AS parent ON parent.id IN (child.spawned_by, child.parent_thread_id) "
        f"WHERE ancestors.depth < {_ANCESTOR_DEPTH}"
        "), ranked AS ("
        "SELECT ancestors.root_id, ancestor.id, ancestor.title, "
        "ROW_NUMBER() OVER (PARTITION BY ancestors.root_id ORDER BY ancestors.depth ASC) AS rank "
        # CROSS JOIN keeps the walk's rows driving, so each ancestor is one primary-key read.
        "FROM ancestors CROSS JOIN threads AS ancestor ON ancestor.id=ancestors.id "
        "WHERE ancestor.local_only=1 AND ancestor.user_id=ancestors.user_id "
        "AND ancestor.id<>ancestors.root_id"
        ") SELECT root_id, id, title FROM ranked WHERE rank=1",
        thread_ids,
    ).fetchall()
    return {row["root_id"]: (row["id"], row["title"]) for row in ancestors}


def add_local_only_payload_fields(rows: list[dict], *, db: sqlite3.Connection) -> None:
    """Add effective Local-only fields to thread payload rows in one batch."""
    if not rows:
        return
    # The column says whether the thread is Local only; the source says whether
    # a parent holds it there, by the same walk that refuses turning it off.
    inherited = local_only_sources([str(row["id"]) for row in rows], db=db)


    cloud_off_projects = cloud_off_project_ids(db=db)
    for row in rows:
        source = inherited.get(row["id"])
        from_project = row.get("project_id") in cloud_off_projects
        cause = locality_cause(
            thread_local_only=bool(row.get("local_only")), cloud_off=from_project,
        )
        row["local_only_effective"] = bool(cause)
        row["local_only_cause"] = "inherited" if source else {
            "thread_local_only": "own", "project_cloud_off": "project",
        }.get(cause)
        row["local_only_inherited_from_thread_id"] = source[0] if source else None
        row["local_only_inherited_from_title"] = source[1] if source else None


def write_family_local_only(thread_id: str, local_only: bool, now: str, *, db: sqlite3.Connection) -> None:
    """Set ``local_only`` on a thread and every family descendant, in the caller's transaction."""
    db.execute(
        _FAMILY_SQL + "UPDATE threads SET local_only=?,updated_at=? "
        "WHERE id IN (SELECT id FROM family) AND local_only<>?",
        (thread_id, int(local_only), now, int(local_only)),
    )



def send_needs_hold(sender: dict, recipient: dict, *, db: sqlite3.Connection | None = None,
                    emit_hold_event: bool = True) -> bool:
    """Whether a message from this sender to this recipient waits for the person to approve it.

    True for a Local only sender (its own switch or its project's) and a recipient bound to a cloud
    model, or to none yet. Every recipient thread is read by its own bound model, so only its
    locality decides; a person's chat on a cloud model is still cloud-bound. The model that decides
    is the one the message would run on (``next_input_model``).
    """
    from infra.database import get_db

    if not sender.get("local_only") and not sender.get("project_id"):
        return False
    conn: sqlite3.Connection = get_db() if db is None else db
    try:
        if not sender.get("local_only") and not project_cloud_models_off(sender.get("project_id"), db=conn):
            return False
        recipient_model = next_input_model(recipient)
        if isinstance(recipient_model, str) and recipient_model.strip() and not _is_cloud(recipient_model.strip(), db=conn):
            return False
    finally:
        if db is None:
            conn.close()
    if emit_hold_event:
        _emit("local_only.send_held", sender.get("id"), {"recipient_thread_id": recipient.get("id")})
    return True


def reads_on_cloud(reader: dict | None, *, db: sqlite3.Connection) -> bool:
    """Whether words this thread reads now can reach a cloud model.

    A read's answer goes into the turn already running, on the current model, and then moves with
    the chat to the model a switch is moving to, so either one being a cloud model decides. No
    thread, or one with no model yet, counts as cloud.
    """
    if reader is None:
        return True
    current = reader.get("model")
    models = {str(model or "").strip() for model in (current, reader.get("pending_model") or current)}
    return any(not model or _is_cloud(model, db=db) for model in models)


def send_held_reason(name: str) -> str:
    """Why Local only stopped a send to ``name``: the one wording every surface gives."""
    return f"{name} is cloud-bound or has no model selected, and Local only applies to this chat or project"


def send_held_text(name: str, what: str, alternative: str) -> str:
    """What a surface says when Local only stopped one of its sends to ``name``.

    One reason sentence everywhere a Local only send is refused; each surface names its own
    ``what`` and the ``alternative`` that can still reach the recipient.
    """
    return f"{send_held_reason(name)}, so the {what} wasn't delivered. {alternative}"


def _emit(action: str, thread_id: str | None, properties: dict) -> None:
    from infra.product_events import emit_product_event

    emit_product_event("thread", action, thread_id=thread_id, properties=properties)
