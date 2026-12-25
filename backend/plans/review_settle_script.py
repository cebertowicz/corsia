"""A settle script's report settles its review step.

A review step with a settle name (creation payload ``workflow_settle``) is
settled only by the script started for it, never by its reviewer's own
verdict. The runner records a pending settle for one attempt before it starts
the script (``record_pending_settle``), binds the script's run to it
(``bind_settle_run``), and reports the run's verdict (``settle_step_from_script``).
Each is a step event, so the step's own record says what is pending and how it
ended. Retries, stuck and package-wide holds are not here.
"""

from __future__ import annotations

import json

import plans.service as service
from plans import review_settle, settle_notices

PENDING = "review_settle_pending"
BOUND = "review_settle_bound"
SETTLED = "review_settle_outcome"
NO_RESULT = "review_no_result"
#: The close reason of a review step whose work changed after its review read it.
STALE = "Sent back: the work changed after the review read it"
#: Refusal of a hand-over that would start a script-settled review without naming what to check.
SETTLE_VERSION_REQUIRED = (
    "This step's review is settled by a script that checks the work's version, so "
    "sending it to a reviewer must name that version: pass version=<commit or revision>."
)
#: Told in the author's own wake: only their scope's coordinator can register the script.
UNREGISTERED = (
    "This step's settle script '{name}' isn't registered, so nothing settles the step "
    "until the scope's coordinator registers it."
)
#: Told in the author's own wake: the hand-over named no version for a script that checks one.
NO_VERSION = (
    "This step's settle script checks the work against a version and the hand-over named none, "
    "so nothing settled the step: hand it over again with version=<commit or revision>."
)
#: Told in the author's own wake: the return brought no verdict for the script to start from.
NO_VERDICT = (
    "The reviewer returned this step without a verdict, so its settle script had nothing to "
    "start from: have the review returned with verdict 'pass' or 'fail'."
)
#: The author's sentence when their own step's run said nothing, with the two ways on.
#: Named apart from ``NO_RESULT``, which is the stored event name and must stay one.
NO_RESULT_LINE = (
    "[CORSIA plan] {title}'s check script {script} produced no result ({cause}), so the step is "
    "still in review: hand it over again with version=<commit or revision> for a new attempt, or "
    "ask the person to settle the step themselves."
)
#: The same while a package-wide cause holds the step: it names who owns the fix, so the
#: author knows what they are waiting on.
NO_RESULT_HELD_LINE = (
    "[CORSIA plan] {title} is held by its check script {script} ({cause}); that script is {owner}'s "
    "to fix. Hand the review over again once it is, or ask the person to settle the step themselves."
)
#: The author's sentence when the work changed after its review read it: no failure, one way on.
MOVED_ON_LINE = (
    "[CORSIA plan] The review of {title} was sent back, not failed: the work changed after the reviewer "
    "read it, so its verdict does not count. When the current version is ready for review, restart the "
    "review with delegate_send(thread_id={reviewer}, plan_node_id={revision_id}, "
    "version=<commit or revision>, message=what changed since the version it read)."
)
#: Refusal when an agent tries to accept a step whose ``settle:`` script settles it.
SCRIPT_SETTLES = (
    "This step is settled by its check script's report, not by accepting the reviewer's return: "
    "wait for the script's outcome, or ask the person to settle it."
)
#: A report for an attempt the step has moved past: recorded, and nothing else moves.
SUPERSEDED = "superseded"
#: Outcomes that end an attempt: any other run for it is then ``already``. A superseded
#: attempt settles nothing, so a late report from it is as finished as a verdict was.
_FINAL = frozenset({"accepted", "sent_back", "stale", SUPERSEDED})


def step_settle_script(connection, node_id: str) -> str | None:
    """The step's settle name, or None for a step its reviewer's verdict settles."""
    from plans.workflow_fields import creation_payload

    name = creation_payload(connection, node_id).get("workflow_settle")
    return name if isinstance(name, str) and name else None


def named_version(version) -> str | None:
    """The version a call names, cleaned; None when it names none (absent or blank).

    A tool passes a model's field as it came, so a blank one is no version, not a bad one.
    """
    return (version.strip() or None) if isinstance(version, str) else None


def _missing_version(connection, node_id: str, version) -> bool:
    """True when this step's settle script needs a version and the call names none.

    The one statement of the rule both readers below apply: a step its settle script
    settles is never put in front of a reviewer without the version the script is to
    check; a step its reviewer's verdict settles needs none.
    """
    return named_version(version) is None and step_settle_script(connection, node_id) is not None


def review_version_refusal(node_id: str, version, connection=None) -> str | None:
    """Why handing ``node_id`` over must not start without a review version, or None.

    A delegate tool asks this before it spawns anything; a call that names a version
    opens no connection to be told so.
    """
    if named_version(version) is not None:
        return None
    with service._connection(connection) as opened:
        return SETTLE_VERSION_REQUIRED if _missing_version(opened, node_id, version) else None


def require_step_version(connection, node_id: str, version) -> str | None:
    """The review version cleaned for sending ``node_id``'s review to a reviewer.

    ``_missing_version`` is the rule, held here with the script's other rules: a call
    that breaks it is refused (``SETTLE_VERSION_REQUIRED``). Every other step ignores
    the field.

    Every agent operation that sends such a review to a reviewer reaches it - the
    boundary's ``attach_spawned_thread`` (which is what the delegate tools' hand-over
    is), ``replace_spawned_thread`` and ``reject`` (which is what restarts the reviewer
    it just sent back). What re-attaches a worker inside its own write, with no
    review starting - a script's ``send_back``, whose revision stays unattached -
    does not, and is never refused for want of a version.
    """
    if _missing_version(connection, node_id, version):
        raise service.PlanInputError(SETTLE_VERSION_REQUIRED)
    return named_version(version)


def next_attempt_id(connection, node_id: str) -> str:
    """The id for a new settle attempt on this step: ``a`` plus settles already recorded.

    Read on this connection inside the write that records the attempt, so the
    retry a sent-back review opens takes ``a2`` and no two attempts share an id.
    """
    count = connection.execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND event=?", (node_id, PENDING),
    ).fetchone()[0]
    return f"a{int(count) + 1}"


def _events(connection, node_id: str, attempt_id: str, *names: str) -> list:
    return connection.execute(
        f"""SELECT rowid,event,payload_json FROM plan_node_events
            WHERE node_id=? AND event IN ({",".join("?" * len(names))})
              AND json_valid(payload_json) AND json_extract(payload_json,'$.attempt_id')=?
            ORDER BY rowid""",
        (node_id, *names, attempt_id),
    ).fetchall()


def _pending(connection, node_id: str, attempt_id: str) -> dict | None:
    """The attempt's pending settle, unless a no-result report has since cleared it."""
    rows = _events(connection, node_id, attempt_id, PENDING, NO_RESULT)
    if not rows or rows[-1]["event"] != PENDING:
        return None
    return json.loads(rows[-1]["payload_json"])


def _latest_pending_attempt(connection, node_id: str) -> str | None:
    """The attempt the node's newest pending settle belongs to, or None with none pending.

    Read across the node rather than for one attempt: whether an attempt is still the
    step's current one is a question about every attempt that step has been handed over for.
    """
    row = connection.execute(
        """SELECT json_extract(payload_json,'$.attempt_id') AS attempt_id FROM plan_node_events
           WHERE node_id=? AND event=? AND json_valid(payload_json)
           ORDER BY rowid DESC LIMIT 1""", (node_id, PENDING),
    ).fetchone()
    return None if row is None else str(row["attempt_id"])


def _attempt_live(connection, node, attempt_id: str, pending: dict) -> bool:
    """Whether this attempt is still the step's live one, and so may settle the step.

    Three things say it is: it is the newest attempt the step was handed over for, the step
    is still waiting on that review, and the reviewer whose verdict the script was handed
    is still the thread attached to the step. An author who hands the step to a fresh
    reviewer, or settles it themselves, while a run is queued makes that run stale news:
    it settles nothing, moves no state and tells nobody, because the author is now waiting
    on the newer attempt and was told so when they handed the step over again.
    """
    if str(node["state"]) != "review_requested":
        return False
    if _latest_pending_attempt(connection, str(node["id"])) != attempt_id:
        return False
    return pending.get("reviewer_thread_id") == node["spawned_thread_id"]


def awaits_new_hand_over(connection, node) -> bool:
    """Whether this script-settled step sits in review with nothing left that will settle it.

    Its reviewer returned and no run is on that return: the script gave no result, or
    never started. What the author is told then - hand the step over again - has to open
    a new hand-over, to the same reviewer too, or no return starts the script again.
    """
    node_id = str(node["id"])
    if node["state"] != "review_requested" or step_settle_script(connection, node_id) is None:
        return False
    attempt_id = _latest_pending_attempt(connection, node_id)
    if attempt_id is None:
        return True
    pending = _pending(connection, node_id, attempt_id)
    return pending is None or not _attempt_live(connection, node, attempt_id, pending)


def record_pending_settle(
    connection, *, node_id: str, attempt_id: str, reviewer_thread_id: str, version: str,
) -> None:
    """Record that a settle script starts for this attempt, reviewing work at ``version``.

    The reviewer is held to the same rule as a reviewing worker: one that has
    seen the work can't settle the step (``fresh_reviewer.NOT_FRESH``).
    """
    from plans import fresh_reviewer

    with service._write(connection):
        step = service._live_node_row(connection, node_id)
        if fresh_reviewer.has_seen_the_work(connection, step, reviewer_thread_id):
            raise service.PlanError(fresh_reviewer.NOT_FRESH.format(worker=reviewer_thread_id))
        service._event(
            connection, node_id, PENDING, actor_id=None, provenance=review_settle.PROVENANCE,
            payload={"attempt_id": attempt_id, "reviewer_thread_id": reviewer_thread_id, "version": version},
        )


def bind_settle_run(connection, *, node_id: str, attempt_id: str, run_id: str) -> None:
    """Bind the started script's run to the attempt's pending settle."""
    with service._write(connection):
        if _pending(connection, node_id, attempt_id) is None:
            raise service.PlanError(f"no pending settle for attempt {attempt_id} on {node_id}")
        service._event(
            connection, node_id, BOUND, actor_id=None, provenance=review_settle.PROVENANCE,
            payload={"attempt_id": attempt_id, "run_id": run_id},
        )


def _author_project(connection, node) -> str | None:
    """The project whose coordinator owns this step's settle queue, or None with no author."""
    author = connection.execute(
        """SELECT t.project_id AS project_id FROM plans p JOIN threads t ON t.id=p.owner_id
           WHERE p.id=? AND p.owner_kind='thread'""", (node["plan_id"],),
    ).fetchone()
    return None if author is None else author["project_id"]


def start_settle_script(connection, node, worker: str, version) -> tuple[str | None, str | None]:
    """Hand a returned review to its settle script: its run id, or the one sentence for its author.

    The harvest's other half for a step whose settle is a script: a fresh reviewer's return carries a verdict, the hand-over carried the
    version under review, and the script decides what the two settle. The
    pending settle, the script's run and the binding land in the harvest's own
    write, so a return is never recorded with no run to settle it.

    When nothing starts, this is the one place that says why, and the harvest puts
    that sentence in the return's own wake - a step left in review with a reason
    its author can act on, instead of one waiting quietly for a sweep that will
    never move it. ``(None, None)`` is a step no settle script settles: that return
    goes to its task owner exactly as it did before scripts existed.
    """
    name = step_settle_script(connection, node["id"])
    if name is None:
        return None, None
    from automation import public as automation_public
    from plans import fresh_reviewer, review_ran_on

    project_id = _author_project(connection, node)
    # What only someone else can fix comes first: a script nobody registered leaves
    # the step stuck whoever else the return is short of.
    if automation_public.settle_script_row(
        connection, settle_name=name, project_id=project_id,
    ) is None:
        return None, UNREGISTERED.format(name=name)
    verdict, findings = review_settle._returned_verdict(connection, node)
    if verdict is None:
        return None, NO_VERDICT
    if not isinstance(version, str) or not version.strip():
        return None, NO_VERSION
    if fresh_reviewer.has_seen_the_work(connection, node, worker):
        return None, fresh_reviewer.NOT_FRESH.format(worker=worker)
    attempt_id = next_attempt_id(connection, node["id"])
    record_pending_settle(
        connection, node_id=node["id"], attempt_id=attempt_id,
        reviewer_thread_id=worker, version=version.strip(),
    )
    run_id = automation_public.start_step_script(
        connection, settle_name=name, project_id=project_id,
        node_id=node["id"], attempt_id=attempt_id,
        stdin=json.dumps({
            "verdict": verdict, "findings": findings, "version": version.strip(),
            "reviewer": review_ran_on.reviewer_identity(connection, node["id"], worker),
        }).encode(),
    )
    bind_settle_run(connection, node_id=node["id"], attempt_id=attempt_id, run_id=run_id)
    return run_id, None


def start_or_tell_author(connection, node, payload: dict, reply: str) -> str | None:
    """Take a return no reviewer's verdict settled: its settle script's run id, or its author's wake id.

    Inside the harvest's savepoint. A script that starts is itself the notice,
    so the author is not woken to judge what they cannot settle. With no script
    the return goes to its author as it always did, and when the step's script
    did not start the wake carries the one reason why, because nothing else
    will ever say it. None when the author cannot take the wake.
    """
    from plans import plan_wake

    started, why = start_settle_script(
        connection, node, payload["spawned_thread_id"], payload.get("version"),
    )
    if started is not None:
        return started
    return plan_wake.notify_returned(
        connection, node_id=node["id"], child_plan_id=payload["child_plan_id"],
        worker_thread_id=payload["spawned_thread_id"], reply=reply, note=why,
    )


def _outcomes(connection, node_id: str, attempt_id: str) -> list[tuple[str, str]]:
    """Each reported run of this attempt and its outcome, oldest first."""
    found = []
    for row in _events(connection, node_id, attempt_id, SETTLED, NO_RESULT):
        payload = json.loads(row["payload_json"])
        outcome = "no_result" if row["event"] == NO_RESULT else str(payload.get("outcome"))
        found.append((str(payload.get("run_id")), outcome))
    return found


def settle_step_from_script(
    connection, *, node_id: str, attempt_id: str, run_id: str, verdict: str | None,
    findings: str | None, version: str, cause: str | None = None, package_wide: bool = False,
) -> str:
    """Settle the step from one script run's report; ``accepted``, ``sent_back``, ``stale``,
    ``no_result``, ``superseded`` or ``already``.

    A repeat of a reported run returns its first outcome and writes nothing; a
    different run for an attempt already settled is ``already``. An attempt the step
    has moved past - a newer hand-over, a step no longer waiting on its review, or a
    reviewer no longer attached - is recorded as ``superseded`` and otherwise left
    alone: no state moves and nobody is woken, because that author is waiting on the
    newer attempt. Work whose version moved since the pending settle was recorded goes
    back to its author not started (``stale``), the attempt superseded. No verdict is
    ``no_result``: its cause is recorded, the pending settle cleared, the step stays in
    review. ``plans.settle_notices`` tells whoever can act on either.
    """
    if verdict is not None and verdict not in review_settle.VERDICTS:
        raise service.PlanInputError("verdict must be 'pass', 'fail' or None")
    with service._write(connection):
        reported = _outcomes(connection, node_id, attempt_id)
        for reported_run, outcome in reported:
            if reported_run == run_id:
                return outcome
        if any(outcome in _FINAL for _run, outcome in reported):
            return "already"
        pending = _pending(connection, node_id, attempt_id)
        if pending is None:
            raise service.PlanError(f"no pending settle for attempt {attempt_id} on {node_id}")
        name = step_settle_script(connection, node_id)
        event: dict[str, object] = {"attempt_id": attempt_id, "run_id": run_id}
        node = service._node_row(connection, node_id)
        if not _attempt_live(connection, node, attempt_id, pending):
            service._event(
                connection, node_id, SETTLED, actor_id=None, provenance=review_settle.PROVENANCE,
                payload={**event, "outcome": SUPERSEDED},
            )
            return SUPERSEDED
        if verdict is None:
            service._event(
                connection, node_id, NO_RESULT, actor_id=None, provenance=review_settle.PROVENANCE,
                payload={**event, "cause": cause, "package_wide": bool(package_wide)},
            )
            settle_notices.report_no_result(
                connection, node_id=node_id, name=name, attempt_id=attempt_id,
                cause=cause, package_wide=bool(package_wide),
            )
            return "no_result"
        verified_by = f"settle-script:{run_id}"
        if version != pending.get("version"):
            revision = review_settle.send_back(
                connection, node_id, findings=STALE, reason=STALE, verified_by=verified_by,
                correction=False,
            )
            settle_notices.report_moved_on(
                connection, node_id=node_id, revision_id=revision.id, attempt_id=attempt_id,
                reviewer=pending.get("reviewer_thread_id"),
            )
            outcome = "stale"
            event["superseded"] = True
        else:
            outcome, _wake = review_settle.settle(
                connection, node_id, verdict=verdict, findings=findings or "", verified_by=verified_by,
                reviewer=pending.get("reviewer_thread_id"),
            )
        service._event(
            connection, node_id, SETTLED, actor_id=None, provenance=review_settle.PROVENANCE,
            payload={**event, "outcome": outcome},
        )
        return outcome
