"""Who hears about a settle run that brought no verdict.

``plans.review_settle_script`` records the outcome; this decides who can act on it and how
often they hear it. A step's own cause stays its author's, with the two ways on and no
retry CORSIA would otherwise invent - the workflow sets retries and this module sets none. A
cause one whole script shares belongs to whoever registered that script, and is told once
per script and cause while the cause is open: the cause is its own bound, because a time
window or a step count would need a measured basis, and there is none yet.

Its authors are woken for a held step too: nothing restarts a held step when its cause is
fixed, so an author told nothing would wait for a restart that nothing sends.
"""

from __future__ import annotations

import json
import uuid

import plans.service as service


def report_no_result(
    connection, *, node_id: str, name: str | None, attempt_id: str, cause: str | None,
    package_wide: bool,
) -> None:
    """Tell whoever can act on a settle run that brought no verdict.

    The author hears once per attempt - the wake's identity carries the attempt, so a
    repeat report cannot tell them twice - and a package-wide cause also reaches its
    script's owner, once while the cause is open, naming how many steps it holds.
    """
    from plans import plan_wake, review_settle_script as settle

    if name is None or cause is None:
        return
    node = service._node_row(connection, node_id)
    plan = service._plan_row(connection, node["plan_id"])
    if plan["owner_kind"] != "thread":
        return
    project_id = _author_project(connection, node)
    if not package_wide:
        line = settle.NO_RESULT_LINE.format(title=str(node["title"]), script=name, cause=cause)
    else:
        owner = _script_owner(connection, name=name, project_id=project_id)
        held, open_marker, told = _cause_state(
            connection, name=name, project_id=project_id, cause=cause,
        )
        if owner is not None and not told:
            _tell_script_owner(
                connection, owner=owner, name=name, cause=cause, held=held,
                open_marker=open_marker, node_id=node_id,
            )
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


def _tell_script_owner(
    connection, *, owner: str, name: str, cause: str, held: int, open_marker: int, node_id: str,
) -> None:
    """Send the one notice about a cause that holds a whole script's steps.

    ``automation.public.wake_owner`` is the one place a script's trouble reaches
    its owner, so the person's chip and a gone owner's dead-letter are already there. The
    message id names the cause and the point it opened at, which is what makes a repeat
    report of the same open cause the same notice rather than a second one.
    """
    from automation.public import wake_owner
    from events.delivery import start_idle_after_commit
    from plans import review_settle_script as settle

    sent = wake_owner(
        connection, owner, "script.steps_held",
        settle.CAUSE_HELD.format(script=name, cause=cause, steps=held),
        {"script": name, "cause": cause, "steps_held": held, "node_id": node_id,
         "next": "Fix the script; each held step is tried again when its author hands the review over."},
        message_id=_held_notice_id(name, open_marker, cause),
        chip=f"Script holding review steps: {name}",
        park_key=f"settle-held:{name}",
    )
    if sent:
        # A settle run reports with its owner's wake suppressed, so nothing else drives them:
        # without this the notice would sit in their inbox until their next unrelated wake.
        start_idle_after_commit(connection, owner)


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
    does exactly that) the coordinator still answers, which is the only way the notice can
    reach the owner of the break that has to be fixed.
    """
    from automation import public as automation_public

    row = automation_public.settle_script_row(connection, settle_name=name, project_id=project_id)
    if row is not None:
        return str(row["thread_id"])
    return automation_public.get_scope_coordinator(
        automation_public.coordinator_scope(project_id), db=connection,
    )


def _held_notice_id(name: str, open_marker: int, cause: str) -> str:
    """One notice per (script, the point its cause opened, cause): the message's own id.

    Both the send and the read that asks "has this cause been told" use this, so the rule
    for what makes the same notice twice lives in one place.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"corsia-settle-held:{name}:{open_marker}:{cause}"))


def _cause_state(
    connection, *, name: str, project_id: str | None, cause: str,
) -> tuple[int, int, bool]:
    """Steps this script's ``cause`` holds, the point it opened at, and whether it was told.

    The cause is open from a no-result report until a later run of that script settles any
    step of its own - accepted, sent back or stale - so the cause itself is the bound. A
    report recorded as superseded is no fact about the script: that run arrived after the
    step had moved past its attempt, so it neither closes the cause nor changes what it holds.

    ``held`` counts the steps whose latest outcome is this no result, which includes steps
    their author has since abandoned by no other means; the owner notice keeps the count it
    sent at its first report, so steps that join the same open cause afterwards are not
    announced again.

    ``told`` asks whether the notice itself exists: a report that found no owner sent no
    notice and told nobody, so a script registered later is still told while the cause is open.
    """
    from plans import review_settle_script as settle

    rows = _script_outcomes(connection, name=name, project_id=project_id)
    rows = [
        row for row in rows
        if not (row["event"] == settle.SETTLED and row["outcome"] == settle.SUPERSEDED)
    ]
    open_marker = max([row["rowid"] for row in rows if row["event"] == settle.SETTLED], default=0)
    latest = {str(row["node_id"]): row for row in rows}      # rows are oldest first
    held = sum(
        1 for row in latest.values()
        if row["event"] == settle.NO_RESULT and row["cause"] == cause and row["package_wide"]
    )
    told = connection.execute(
        "SELECT 1 FROM messages WHERE id=? LIMIT 1", (_held_notice_id(name, open_marker, cause),),
    ).fetchone() is not None
    return held, open_marker, told


def _script_outcomes(connection, *, name: str, project_id: str | None) -> list:
    """Every settle outcome this scope's steps reported for one script, oldest first.

    A broken script is one fact about the package, not one per review it stopped, so the
    notice reads across steps. The script name rides each outcome payload for exactly this
    read, which is why no node has to be walked to find its settle name. A workspace thread
    has no ``project_id``, so the scope is compared with ``IS`` and its NULL reaches nothing
    else's rows.
    """
    from plans import review_settle_script as settle

    return connection.execute(
        """SELECT e.rowid,e.node_id,e.event,
                  json_extract(e.payload_json,'$.cause') AS cause,
                  json_extract(e.payload_json,'$.outcome') AS outcome,
                  json_extract(e.payload_json,'$.package_wide') AS package_wide
           FROM plan_node_events e
           JOIN plan_nodes n ON n.id=e.node_id
           JOIN plans p ON p.id=n.plan_id
           JOIN threads t ON t.id=p.owner_id
           WHERE p.owner_kind='thread' AND t.project_id IS ? AND e.event IN (?,?)
             AND json_valid(e.payload_json) AND json_extract(e.payload_json,'$.script')=?
           ORDER BY e.rowid""",
        (project_id, settle.NO_RESULT, settle.SETTLED, name),
    ).fetchall()
