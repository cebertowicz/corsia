"""A review its check script left unsettled can be handed to the same reviewer again.

The author's notice says to hand the step over again with a version for a new attempt.
Each test does that the way an agent does - ``delegate_send`` naming the step, or
``plan_update`` ``attach_spawned_thread`` - and reads what the next return started.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from automation import script_schedules as store
from plans import delegate_attach, handover_seed, service
from plans import review_settle_script as script
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR, act, build_done, hand, harvest, run, submit, TWO
from tests.test_settle_script_run import COORDINATOR, NOW, _usage, author_notes, queued, report

__all__ = ["db", "queued"]

REVIEWER = "reviewer"


def send(db, step: str, version: str | None):
    """What ``delegate_send`` does with the task it names, up to delivering the message."""
    chosen = delegate_attach.choose_for_send(AUTHOR, REVIEWER, step, db=db)
    assert chosen is not None
    if not chosen.already_attached:
        parent = dict(db.execute("SELECT * FROM threads WHERE id=?", (AUTHOR,)).fetchone())
        delegate_attach.hand_over(chosen, REVIEWER, parent, via="delegate_send", version=version, db=db)
    return chosen


def attach(db, step: str, version: str | None):
    """The same hand-over made by hand with ``plan_update``."""
    plan_id = service._node_row(db, step)["plan_id"]
    named = {} if version is None else {"version": version}
    result = act(db, plan_id, "attach_spawned_thread", step, spawned_thread_id=REVIEWER, **named)
    assert isinstance(result, dict), result


def returned(db, step: str, verdict: str | None = "pass", evidence: str = "Read it again.") -> None:
    submitted, _leaf = submit(db, REVIEWER, verdict=verdict, evidence=evidence)
    assert isinstance(submitted, dict), submitted
    harvest(db)


def attempts(db, step: str) -> list[tuple[str, str]]:
    """Each check-script attempt this step opened, with the version it checks."""
    return [
        (payload["attempt_id"], payload["version"]) for payload in (
            json.loads(row["payload_json"]) for row in db.execute(
                "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=? ORDER BY rowid",
                (step, script.PENDING),
            )
        )
    ]


def hand_overs(db, step: str) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM plan_node_events WHERE node_id=? AND event='spawned_thread_attached'", (step,),
    ).fetchone()[0]


def runs(db) -> list[tuple[str, dict]]:
    """Every check-script run queued: its id and what the script reads, oldest first."""
    return [
        (str(row["run_id"]), json.loads(row["stdin"]))
        for row in db.execute("SELECT run_id, stdin FROM step_script_runs ORDER BY rowid")
    ]


def ended(case, *, cause=None, verdict=None, version="v1", package_wide=False) -> None:
    """The newest queued run ends with this reading, through the runner's own writer."""
    run_id, _stdin = runs(case["db"])[-1]
    report(
        {"db": case["db"], "runs": {case["step"]: (run_id, "")}}, case["step"],
        cause=cause, verdict=verdict, version=version, package_wide=package_wide,
    )


@pytest.mark.parametrize("again", [send, attach])
@pytest.mark.parametrize("package_wide", [False, True])
def test_after_a_no_result_the_same_reviewers_next_return_starts_the_script(queued, again, package_wide):
    db, step = queued["db"], queued["step"]
    ended(queued, cause="crashed", package_wide=package_wide)

    again(db, step, "v2")
    returned(db, step)

    assert attempts(db, step) == [("a1", "v1"), ("a2", "v2")]
    _run_id, stdin = runs(db)[-1]
    assert (stdin["verdict"], stdin["findings"], stdin["version"]) == ("pass", "Read it again.", "v2")
    ended(queued, verdict="pass", version="v2")
    assert service._node_row(db, step)["state"] == "accepted"


@pytest.mark.parametrize("again", [send, attach])
def test_each_further_no_result_can_be_handed_over_again(queued, again):
    db, step = queued["db"], queued["step"]
    for attempt in ("a2", "a3", "a4"):
        ended(queued, cause="crashed")
        again(db, step, "v1")
        returned(db, step)
        assert attempts(db, step)[-1] == (attempt, "v1")


def test_the_new_return_is_judged_on_its_own_verdict(queued):
    db, step = queued["db"], queued["step"]
    ended(queued, cause="crashed")
    send(db, step, "v1")
    returned(db, step, verdict="fail", evidence="Refunds are wrong.")
    ended(queued, cause="crashed")
    send(db, step, "v1")
    returned(db, step, verdict="pass", evidence="Right now.")

    _run_id, stdin = runs(db)[-1]
    assert (stdin["verdict"], stdin["findings"]) == ("pass", "Right now.")


def test_the_new_attempt_reports_only_what_its_own_turn_ran_on(queued):
    db, step = queued["db"], queued["step"]
    _usage(db, datetime.now(timezone.utc).replace(tzinfo=None), "claude-code/opus", "high")
    ended(queued, cause="crashed")
    send(db, step, "v1")
    _usage(db, datetime.now(timezone.utc).replace(tzinfo=None), "claude-code/sonnet", "low", turn="turn-2")
    db.commit()
    returned(db, step)

    _run_id, stdin = runs(db)[-1]
    assert stdin["reviewer"]["ran_on"] == [{"model": "claude-code/sonnet", "effort": "low"}]


def test_a_repeated_hand_over_before_the_return_opens_no_second_one(queued):
    db, step = queued["db"], queued["step"]
    ended(queued, cause="crashed")
    send(db, step, "v1")
    after_one = hand_overs(db, step)

    assert send(db, step, "v1").already_attached
    attach(db, step, "v1")

    assert hand_overs(db, step) == after_one


def test_a_message_while_the_script_runs_hands_nothing_over(queued):
    db, step = queued["db"], queued["step"]

    assert send(db, step, "v1").already_attached
    attach(db, step, "v1")

    assert hand_overs(db, step) == 1
    assert service._node_row(db, step)["state"] == "review_requested"
    ended(queued, verdict="pass")
    assert service._node_row(db, step)["state"] == "accepted"


def test_a_return_whose_script_was_not_registered_can_be_handed_over_again(queued, tmp_path):
    db = queued["db"]
    ended(queued, verdict="pass")
    plan, _phase, steps = run(db, [TWO[0], {**TWO[1], "settle": "later-check"}])
    build_done(db, plan.id, steps["build"])
    step = steps["review"]
    hand(db, step, REVIEWER, version="v1")
    returned(db, step)
    assert script.UNREGISTERED.format(name="later-check") in author_notes(db, step)[-1]
    store.create_script(
        COORDINATOR, "project-1", script_path=queued["path"], script_sha256=store.file_sha256(queued["path"]),
        cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name="later-check",
    )

    send(db, step, "v1")
    returned(db, step)

    assert attempts(db, step) == [("a1", "v1")]


def test_handing_it_over_again_still_needs_a_version(queued):
    db, step = queued["db"], queued["step"]
    ended(queued, cause="crashed")

    with pytest.raises(service.PlanError, match="must name that version"):
        send(db, step, None)

    assert hand_overs(db, step) == 1
    assert service._node_row(db, step)["state"] == "review_requested"


def test_the_reviewer_gets_a_new_step_and_the_old_one_says_why_it_closed(queued):
    db, step = queued["db"], queued["step"]
    ended(queued, cause="crashed")
    send(db, step, "v1")

    plan_id = service.ensure_plan("thread", REVIEWER, db=db).id
    states = [row["state"] for row in db.execute(
        "SELECT state FROM plan_nodes WHERE plan_id=? ORDER BY rowid", (plan_id,))]
    assert states == ["closed", "pending"]
    reasons = [json.loads(row["payload_json"] or "{}").get("reason") for row in db.execute(
        """SELECT e.payload_json FROM plan_node_events e JOIN plan_nodes n ON n.id=e.node_id
           WHERE n.plan_id=? AND e.new_state='closed'""", (plan_id,))]
    assert reasons == [handover_seed.HANDED_OVER_AGAIN]


def test_a_returned_task_no_script_settles_keeps_one_hand_over(db):
    _plan, _phase, steps = run(db)
    hand(db, steps["build"], "builder")
    submit(db, "builder")
    assert steps["build"] in harvest(db)

    assert delegate_attach.choose_for_send(AUTHOR, "builder", steps["build"], db=db).already_attached
    assert hand_overs(db, steps["build"]) == 1
