"""A script-settled review that cannot settle: who is told, and what they can still do.

Every reason the step's own script does not start reaches the author in the return's
own wake, because a step left in review quietly waits for a sweep that will never move
it. The author's escape routes - reject and replace - stay
open on such a step, and name the version its script checks, because both restart a
review; its reviewer still owes a verdict like any other reviewer's, even though the
script is what settles.
"""

import json
from datetime import datetime, timezone

import pytest
import plans.service as service
from automation import script_schedules as store
from plans import review_settle, review_settle_script as script
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import (
    AUTHOR, TWO, act, build_done, hand, harvest, revision_of, run, submit, thread, wakes, work,
)

__all__ = ["db"]

COORDINATOR = "coordinator"
SETTLE = "check-totals"
NOW = datetime.now(timezone.utc).isoformat(timespec="seconds")
#: Build, then a review its own script settles.
STEPS = [TWO[0], {**TWO[1], "settle": SETTLE}]


def settle_run(db, tmp_path, monkeypatch, *, registered=True) -> tuple[str, str, dict]:
    """A run whose review step names a settle script, with its build step accepted.

    The author's plan id, the run's phase and its steps by title. ``registered`` is
    whether the scope's coordinator has registered that name yet: a workflow can name
    a script nobody wrote, which is one of the reasons nothing starts. Only that
    coordinator may register one, so this speaks for it.
    """
    plan, phase, steps = run(db, STEPS)
    build_done(db, plan.id, steps["build"])
    if registered:
        # Registering is the coordinator's act, and the harvest asks it who that is -
        # once through the module (the registration check) and once bound at import
        # (the lookup that decides whether the script will run), so both are answered.
        monkeypatch.setattr(
            "infra.conductor.get_scope_coordinator", lambda scope, db=None: COORDINATOR,
        )
        monkeypatch.setattr(
            "automation.public.get_scope_coordinator", lambda scope, db=None: COORDINATOR,
        )
        thread(db, COORDINATOR, spawned_by=None)
        path = tmp_path / "check_totals.py"
        path.write_text("print('the totals are right')")
        store.create_script(
            COORDINATOR, "project-1", script_path=path, script_sha256=store.file_sha256(path),
            cadence_seconds=None, series=[], timeout_seconds=5, now=NOW, db=db, settle_name=SETTLE,
        )
    return plan.id, phase, steps


def returned(db, review: str, worker: str = "reviewer", version: str | None = "v1") -> None:
    """Hand the step to a fresh reviewer, which returns a pass, and take the return.

    ``version`` is what the hand-over named for the script to check. None reaches a
    step only through a write that attaches a worker without starting a review - here
    the raw attach below - since every agent operation that puts a script-settled step
    in front of a reviewer is refused without one.
    """
    hand(db, review, worker, version=version)
    submitted, _leaf = submit(db, worker, verdict="pass")
    assert isinstance(submitted, dict), submitted
    assert review in harvest(db)


def told(db, sentence: str) -> int:
    """How many of the author's return wakes carry this sentence."""
    return len([wake for wake in wakes(db, "child_returned") if sentence in wake])


def epochs(db, node: str) -> list[dict]:
    """The node's attachment epochs, oldest first: what each hand-over named to check."""
    return [json.loads(row["payload_json"]) for row in db.execute(
        "SELECT payload_json FROM plan_node_events WHERE node_id=? AND event=? ORDER BY rowid",
        (node, "spawned_thread_attached"),
    )]


@pytest.mark.parametrize("registered,version,worked_elsewhere,says", [
    (False, "v1", False, "isn't registered"),                # nothing will ever run it
    (True, None, False, "hand it over again with version="),  # the hand-over named none
    (True, "v1", True, "already worked on this task"),       # this reviewer can't settle
])
def test_a_return_the_script_cannot_take_tells_the_author_why(
    db, tmp_path, monkeypatch, registered, version, worked_elsewhere, says,
):
    """Each reason the script does not start lands in the author's wake, and no run queues."""
    plan_id, phase, steps = settle_run(db, tmp_path, monkeypatch, registered=registered)
    review = steps["review"]
    if worked_elsewhere:
        # A reviewer that worked another node of the same run cannot settle the step.
        # Worked means executed, and one thread holds one open attachment - so this
        # binds it as the executor of a sibling task, the way a turn that ran it does.
        other = service.add_node(
            plan_id, kind="task", title="Fix the totals", acceptance_criteria="Totals add up",
            parent_id=phase, db=db,
        )
        thread(db, "reviewer")   # the executor column refers to threads
        db.execute(
            "UPDATE plan_nodes SET executor_thread_id=? WHERE id=?", ("reviewer", other.id),
        )
        db.commit()
    returned(db, review, version=version)

    assert service._node_row(db, review)["state"] == "review_requested"
    assert not db.execute("SELECT 1 FROM step_script_runs").fetchone()
    assert not wakes(db, "review_passed")
    assert told(db, says) == 1, wakes(db, "child_returned")


def test_the_author_restarts_a_return_the_script_did_not_settle(db, tmp_path, monkeypatch):
    """Rejecting restarts the review, so on a script-settled step it names the version.

    The reject is the author's escape from a script that will not run, and nothing else
    about the step refuses it; but the reviewer it re-attaches reviews the same work, so
    the version that script checks is named on the reject and rides the revision's epoch.
    """
    plan_id, _phase, steps = settle_run(db, tmp_path, monkeypatch, registered=False)
    review = steps["review"]
    returned(db, review)
    feedback = "Totals still off; check refunds."

    refused = act(db, plan_id, "reject", review, feedback=feedback)

    assert script.SETTLE_VERSION_REQUIRED in refused, refused
    assert refused.endswith("version=<commit or revision>."), refused
    assert revision_of(db, review) == [], "a refused reject created a revision"

    named = act(db, plan_id, "reject", review, feedback=feedback, version="v2")
    assert isinstance(named, dict), named
    assert named["node"]["state"] == "closed", named
    (revision,) = revision_of(db, review)
    assert revision["spawned_thread_id"] == "reviewer", dict(revision)
    assert [epoch.get("version") for epoch in epochs(db, revision["id"])] == ["v2"], \
        epochs(db, revision["id"])


def test_the_hand_over_itself_refuses_a_script_settled_step_that_names_no_version(
    db, tmp_path, monkeypatch,
):
    """The delegate tools' hand-over is refused on such a step, and attaches nobody.

    The boundary's check (``plans.boundary_delegation``) is what refuses it, so the
    hand-over needs no check of its own before it gets there.
    """
    from plans import public as plan_public
    from plans.delegate_attach import Step

    plan_id, _phase, steps = settle_run(db, tmp_path, monkeypatch)
    review = steps["review"]
    thread(db, AUTHOR, spawned_by=None)
    service.transition_node(review, "active", db=db)
    thread(db, "late-reviewer")

    with pytest.raises(service.PlanInputError, match="must name that version"):
        plan_public.hand_over_delegated_step(
            Step(plan_id, review, "Review"), "late-reviewer",
            {"id": AUTHOR, "user_id": "user-1", "project_id": "project-1"}, db=db,
        )

    assert service._node_row(db, review)["spawned_thread_id"] is None
    assert not epochs(db, review), epochs(db, review)


def test_a_blank_version_hands_over_a_step_no_script_settles(db):
    """The delegate tools pass a model's ``version`` as it came; a blank one names none.

    The worker is already running when its task is handed over, so a blank field on a
    step that needs no version must attach it, not refuse and leave it unattached.
    """
    from plans import public as plan_public
    from plans.delegate_attach import Step

    plan, _phase, steps = run(db)
    build_done(db, plan.id, steps["build"])
    thread(db, AUTHOR, spawned_by=None)
    service.transition_node(steps["review"], "active", db=db)
    thread(db, "late-reviewer")

    plan_public.hand_over_delegated_step(
        Step(plan.id, steps["review"], "Review"), "late-reviewer",
        {"id": AUTHOR, "user_id": "user-1", "project_id": "project-1"}, db=db, version="  ",
    )

    assert service._node_row(db, steps["review"])["spawned_thread_id"] == "late-reviewer"
    assert [epoch.get("version") for epoch in epochs(db, steps["review"])] == [None]


def test_replacing_a_script_settled_reviewer_names_the_version_to_check(
    db, tmp_path, monkeypatch,
):
    """A new reviewer reviews the same work, so a replacement without a version is refused.

    This is the change from the first cut of this file, which allowed a version-less
    replacement: it left the stand-in to review, return, and only then be told the script
    had nothing to check - a whole review wasted on a refusal the boundary could have made.
    """
    plan_id, _phase, steps = settle_run(db, tmp_path, monkeypatch, registered=False)
    review = steps["review"]
    hand(db, review, "reviewer", version="v1")
    thread(db, "stand-in")

    refused = act(db, plan_id, "replace_spawned_thread", review, spawned_thread_id="stand-in")
    named = act(
        db, plan_id, "replace_spawned_thread", review, spawned_thread_id="stand-in", version="v9",
    )

    assert script.SETTLE_VERSION_REQUIRED in refused, refused
    assert isinstance(named, dict), named
    assert named["node"]["spawned_thread_id"] == "stand-in", named
    assert [epoch.get("version") for epoch in epochs(db, review)] == ["v1", "v9"], epochs(db, review)


def test_the_reviewer_of_a_script_settled_step_still_owes_a_verdict(db, tmp_path, monkeypatch):
    """Its verdict settles nothing itself, and is still what returns the step.

    A reviewer that could come back with no verdict would leave the step sitting in
    review with nothing to hand its script - so request_review needs the verdict and
    mark_done is refused, exactly as on a review its verdict settles.
    """
    _plan_id, _phase, steps = settle_run(db, tmp_path, monkeypatch, registered=False)
    review = steps["review"]
    hand(db, review, "reviewer", version="v1")

    silent, node_id = submit(db, "reviewer")          # no verdict on it
    done = act(
        db, service.ensure_plan("thread", "reviewer", db=db).id, "mark_done", node_id,
        as_thread="reviewer", evidence="Looked at the totals",
    )

    assert review_settle.VERDICT_REQUIRED in silent, silent
    assert review_settle.VERDICT_NOT_DONE in done, done
    assert service._node_row(db, review)["state"] == "active"


def test_a_reviewer_that_closes_its_step_instead_of_deciding_says_so(db, tmp_path, monkeypatch):
    """The no-verdict return is reachable after all: the reviewer closes its own step.

    request_review needs a verdict and mark_done is refused, but closing the step is not a
    verdict either, and the harvest still brings that return back to the step. Its author
    hears that the script had nothing to start from, which is the one thing they can hand
    to someone else - so the sentence is a route here, not a backstop.
    """
    _plan_id, _phase, steps = settle_run(db, tmp_path, monkeypatch)
    review = steps["review"]
    hand(db, review, "reviewer", version="v1")
    child_plan, node = work(db, "reviewer")

    closed = act(db, child_plan, "close_node", node, as_thread="reviewer", reason="Nothing to check")
    assert isinstance(closed, dict), closed
    assert review in harvest(db)

    assert told(db, script.NO_VERDICT) == 1, wakes(db, "child_returned")
    assert not db.execute("SELECT 1 FROM step_script_runs").fetchone()
