"""Who hears about a settle run that settled nothing: no verdict, or one on work that has moved on.

``plans.review_settle_script`` records the outcome; this decides who can act on it and how
often they hear it. A step's own cause stays its author's, with the two ways on and no
retry CORSIA would otherwise invent - the workflow sets retries and this module sets none. A
cause one whole script shares belongs to whoever registered that script; the runner tells
them through the script's own wake, so this module only names them to the author.

Its authors are woken for a held step too: nothing restarts a held step when its cause is
fixed, so an author told nothing would wait for a restart that nothing sends.
"""

from __future__ import annotations

import json

import plans.service as service

#: The author's sentence when the work changed after its review read it: no failure, one way on.
MOVED_ON_LINE = (
    "[CORSIA plan] The review of {title} was sent back, not failed: the work changed after the reviewer "
    "read it, so its verdict does not count. When the current version is ready for review, restart the "
    "review with delegate_send(thread_id={reviewer}, plan_node_id={revision_id}, "
    "version=<commit or revision>, message=what changed since the version it read)."
)


def report_no_result(
    connection, *, node_id: str, name: str | None, attempt_id: str, cause: str | None,
    package_wide: bool,
) -> None:
    """Tell whoever can act on a settle run that brought no verdict.

    The author hears once per attempt - the wake's identity carries the attempt, so a
    repeat report cannot tell them twice.
    """
    from plans import plan_wake, review_settle_script as settle

    if name is None or cause is None:
        return
    node = service._node_row(connection, node_id)
    plan = service._plan_row(connection, node["plan_id"])
    if plan["owner_kind"] != "thread":
        return
    if not package_wide:
        line = settle.NO_RESULT_LINE.format(title=str(node["title"]), script=name, cause=cause)
    else:
        owner = _script_owner(connection, name=name, project_id=_author_project(connection, node))
        line = settle.NO_RESULT_HELD_LINE.format(
            title=str(node["title"]), script=name, cause=cause, owner=owner or "its scope's coordinator",
        )
    plan_wake.append(
        connection,
        recipient=str(plan["owner_id"]),
        kind=plan_wake.CHILD_RETURNED,
        subject_id=node_id,
        revision=int(node["revision"]),
        plan_id=str(plan["id"]),
        content=line,
        about=attempt_id,
        delegated_step_id=node_id,
        delegated_worker=_attempt_reviewer(connection, node_id=node_id, attempt_id=attempt_id),
    )


def report_moved_on(
    connection, *, node_id: str, revision_id: str, attempt_id: str, reviewer: str | None,
) -> None:
    """Tell the author their review was sent back because the work changed after it was read.

    The wake names the revision, which waits not started: nothing selects it, so this is the
    only word the author gets that the review is theirs to restart. It stays worth a Turn
    while that revision is open, and carries the attempt in its identity like a no-result.
    """
    from plans import plan_wake

    node = service._node_row(connection, node_id)
    plan = service._plan_row(connection, node["plan_id"])
    if plan["owner_kind"] != "thread":
        return
    plan_id, author = str(plan["id"]), str(plan["owner_id"])
    plan_wake.append(
        connection,
        recipient=author,
        kind=plan_wake.REVIEW_MOVED_ON,
        subject_id=node_id,
        revision=int(node["revision"]),
        plan_id=plan_id,
        content=plan_wake.with_next(
            connection, plan_id, author,
            MOVED_ON_LINE.format(
                title=str(node["title"]), reviewer=reviewer, revision_id=revision_id,
            ),
            review={"reviewer": reviewer, "revision_id": revision_id},
        ),
        about=attempt_id,
        open_node_id=revision_id,
    )


def _attempt_reviewer(connection, *, node_id: str, attempt_id: str) -> str | None:
    """The reviewer this attempt handed to the script, read from its pending settle."""
    from plans import review_settle_script as settle

    pending = settle._events(connection, node_id, attempt_id, settle.PENDING)
    if not pending:
        return None
    return json.loads(pending[-1]["payload_json"]).get("reviewer_thread_id")


def _author_project(connection, node) -> str | None:
    """The project whose coordinator owns this step's settle queue, read where it is defined."""
    from plans import review_settle_script as settle

    return settle._author_project(connection, node)


def _script_owner(connection, *, name: str, project_id: str | None) -> str | None:
    """Whose script this is: the thread that registered the settle name.

    Only a scope's coordinator may register one, because ``settle_script_row`` matches its
    row on that coordinator - registrant and coordinator are the same thread, so there is no
    second answer to "who owns this cause". The active row is read first because it is the
    registration itself; once the cause has paused or cancelled it (a script changed on disk
    does exactly that) the coordinator still answers.
    """
    from automation import public as automation_public

    row = automation_public.settle_script_row(connection, settle_name=name, project_id=project_id)
    if row is not None:
        return str(row["thread_id"])
    return automation_public.get_scope_coordinator(
        automation_public.coordinator_scope(project_id), db=connection,
    )
