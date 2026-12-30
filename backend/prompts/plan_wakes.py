"""Words a thread reads when a plan result it did not cause reaches it.

Text constants and text formatting functions only (package rule). Every plan
wake line and its transcript chip live here; the pause lines and the account-hold
copy are re-exported from ``prompts.plan_pause_wakes`` and ``prompts.plan_account_wakes``;
``prompts.plan_tools`` keeps the words of a tool's own reply and ``next`` block.
"""

from __future__ import annotations

from prompts.plan_account_wakes import (  # noqa: F401 - re-exported: readers import them from here
    ACCOUNT_HELD_CHIP, ACCOUNT_HELD_WAKE_TEMPLATE, ACCOUNT_HOLD_COPY, ACCOUNT_PENDING_DETAIL,
    ACCOUNT_PENDING_RESUME_CHIP, ACCOUNT_PENDING_RESUME_WAKE_TEMPLATE, ACCOUNT_READINESS_UNREAD,
    AccountActor, account_readiness_detail, account_wake_fields,
)
from prompts.plan_pause_wakes import (  # noqa: F401 - re-exported: readers import them from here
    PAUSED_LINE, PAUSED_WITH_PARENT, WAKE_PAUSED, paused_line,
)


#: What a thread is told when a plan result it did not cause reaches it. Each
#: line is followed by the same `next` block a close returns.
WAKE_TASK_CLOSED = "[CORSIA plan] {title} was closed by another actor."
#: The person settled the task themselves, through their own Mark done or Won't do: "another actor"
#: reads as a stranger taking the work, and hides which of the person's two outcomes it was. These are
#: the same plan.task_closed wake worded by whose word it was, not wakes of their own.
TASK_CLOSED_MARKED_DONE = '[CORSIA plan] The person marked "{title}" done.'
TASK_CLOSED_WONT_DO = '[CORSIA plan] The person chose Won\'t do on "{title}".'
WAKE_WORK_SELECTED = "[CORSIA plan] {title} is now your current task."
WAKE_ASK_RELEASED = "[CORSIA plan] {summary}"
#: The ask-answer sentence the wake and its plan receipt share. A verdict or
#: note the user did not give is left out rather than named as missing.
ASK_ANSWERED = 'The user {done} "{ask}"'
ASK_UNAVAILABLE = 'Your ask "{ask}" became unavailable'
ASK_RELEASE_SUMMARY = '{event} for {kind} "{title}" (node {node_id}).{verdict}{note} Other holds remain: {other}.'
ASK_RELEASE_VERDICT = " Verdict: {verdict}."
ASK_RELEASE_NOTE = " User answer: {note}."
WAKE_CHILD_RETURNED = (
    "[CORSIA plan] The work delegated for {title} has returned and awaits your verdict."
)
#: The same line when the wake carries what was asked.
CHILD_RETURNED_AGAINST_ASKED = (
    "[CORSIA plan] The work delegated for {title} has returned and awaits your verdict against what was asked."
)
WAKE_CHILD_NEEDS_INPUT = (
    "[CORSIA plan] The worker on {title} is blocked on you: {reason} Answer with "
    "delegate_send(thread_id={worker}, plan_node_id={step})."
)
WAKE_REVISION_REQUESTED = (
    "[CORSIA plan] Your returned work on {title} was rejected; the revision is now yours."
)
WAKE_REVIEW_PASSED = "[CORSIA plan] The review of {title} passed."
WAKE_REVIEW_FAILED = ("[CORSIA plan] The review of {title} failed; the findings are on revision {revision_id}, "
    "now yours. Weigh them with skill apply-feedback, then restart the review with delegate_send(thread_id="
    "{reviewer}, plan_node_id={revision_id}, message=what changed and which findings you rejected, and why).")
WAKE_INTENT_REVISED = (
    "[CORSIA plan] Intent on {title} is now revision {requirements_revision}. "
    "Re-check your work against this revision before continuing."
)
WAKE_INTENT_INPUT = ("[CORSIA plan] New words from the person may bear on {title} (revision {requirements_revision}). "
                     "If they change the task, revise its intent and add these words; if not, carry on.")
#: The same news, naming the task that holds the goal. That task rides beside it as ``asked`` (``plans.person_input``).
INTENT_INPUT_ON_PIECE = (
    "[CORSIA plan] The person said something new about {title} (revision {requirements_revision}). Their words are in "
    "`intent_input`; the task's intent and acceptance criteria are in `asked`. If their words set anything the finished "
    "result must now meet or leave out (a condition, a limit, a decided change), add it to the acceptance criteria in "
    "your own words, or change the line it replaces, and keep every other line as it is (edit node {node_id}). Do this "
    "even when the intent stays the same, and as well as changing the work: helpers and reviewers are given that list, "
    "not this comment. Change the intent only if what they want has changed. If they are asking, wondering or have not "
    "decided, leave the task as it is and carry on.")
#: The same wake's line for another agent's items on the page: evidence to weigh, never intent.
WAKE_PAGE_INPUT = ("[CORSIA plan] New on {title} (revision {requirements_revision}) from {author}: "
                   "weigh it against the page and what the page was written from as your next step, then carry on.")
#: Added to ``WAKE_INTENT_INPUT`` once per reply that joined a task its owner is working (``plans.feedback_join``).
INTENT_INPUT_ANSWER_REPLY = "Answer comment {comment_id} in its thread before you finish this task."
#: The revision_requested text for a delegated worker, which works a step seeded in its own plan.
REVISION_WORKER_STEP = (
    "[CORSIA plan] Your returned work on {title} was rejected. Work step {worker_step_id} "
    "and return it with request_review; revision {revision_id} is the parent's reference."
)
#: A task in another thread's plan that one of yours depends on settled (#1552).
WAKE_PREREQUISITE_SETTLED = "[CORSIA plan] {prerequisite} in {owner}'s plan {outcome}"
#: A conductor-added task reached a terminal outcome in the receiving agent's plan.
WAKE_CONDUCTOR_TASK_SETTLED = (
    "[CORSIA plan] The task you added, {title}, in {receiver}'s plan {outcome}: {detail}."
    " Check that the outcome is what you needed; add a new task if it is not."
)
#: How a conductor-added task settled, keyed by its terminal state or archive.
CONDUCTOR_TASK_OUTCOMES = {
    "accepted": "is done",
    "accepted_with_followup": "is done, with a follow-up",
    "failed": "failed",
    "closed": "was closed",
    "archived": "was archived",
}
#: What each way of settling means for the dependent, keyed by outcome.
PREREQUISITE_OUTCOMES = {
    "done": "is done; {dependent} can go.",
    "failed": "failed; {dependent} cannot go until you remove that dependency or close it.",
    "removed": (
        "was {how} before it was done; {dependent} no longer waits on it."
        " Check whether it still needs that work."
    ),
}
#: A task in your own plan that one of yours depends on failed or was closed by
#: someone else: what ended, how, and the three ways on. Keyed by outcome.
PREREQUISITE_OWN_PLAN_LINES = {
    "failed": (
        "[CORSIA plan] {prerequisite} failed, and {dependent} depends on it."
        " {dependent} cannot go until you remove that dependency, depend on its"
        " replacement instead, or close it."
    ),
    "closed": (
        "[CORSIA plan] {prerequisite} was closed: {reason}. {dependent} depended"
        " on it; that dependency is gone, so {dependent} is ready. Go ahead with it,"
        " depend on its replacement instead, or close it."
    ),
}
#: A close whose reason cannot be read, said plainly rather than left blank.
CLOSE_REASON_MISSING = "no reason recorded"
#: A delegated worker stopped without leaving work behind. Both name what
#: happened, what it means for the parent, and the one thing to do about it.
WAKE_CHILD_RETURNED_NOTHING = (
    "[CORSIA plan] The child delegated for {title} ended its turn with an empty"
    " plan: it returned nothing, so the work is not underway. Re-brief the child"
    " with what it is to do, or stop it."
)
#: A returned worker the parent sent back by message has finished that round
#: (D4); the harvest reports each attachment once, so this is its return.
WAKE_CHILD_ROUND_RETURNED = (
    "[CORSIA plan] The child delegated for {title} worked again after it"
    " returned and has now stopped with nothing left open, so it is waiting"
    " on you. Its step still awaits your verdict: read its reply with"
    " delegate_status, then accept it or reject it with feedback."
)
#: A step failed during the worker's Turn and the worker stopped with other
#: work still open, so no return is coming yet (decided at Turn end, #2216).
WAKE_CHILD_STEP_FAILED = (
    "[CORSIA plan] A step of the work delegated for {title} failed, and the"
    " child stopped with other work still open, so no return is coming yet."
    " Decide whether to retry it, re-scope it, stop the child, or fail the"
    " delegated step. If the child only replaced that step, nothing failed:"
    " have the child archive the failed step, and close_node, not fail, any"
    " step a new brief replaces."
)
WAKE_CHILD_PAUSED_ITSELF = (
    "[CORSIA plan] The child delegated for {title} is paused, so no return is"
    " coming until the person or their conductor resumes it. Tell them if needed now."
)
def ask_release_summary(
    *, ask: str, done: str, retired: bool, kind: str, title: str, node_id: str,
    verdict, note, other_holds: bool,
) -> str:
    """Return the one-line answer to an ask, naming only the fields the user gave."""
    note = " ".join(str(note).split()) if note else ""
    return ASK_RELEASE_SUMMARY.format(
        event=(ASK_UNAVAILABLE if retired else ASK_ANSWERED).format(done=done, ask=ask),
        kind=kind, title=title, node_id=node_id,
        verdict=ASK_RELEASE_VERDICT.format(verdict=str(verdict).replace("_", " ")) if verdict else "",
        note=ASK_RELEASE_NOTE.format(note=note) if note else "",
        other="yes" if other_holds else "no",
    )


#: One step's own friction crossed the threshold: named once, at the step
#: that hit it, however many further attempts follow.
WAKE_CHILD_FRICTION_THRESHOLD = (
    "[CORSIA plan] {title} has reached attempt {attempts} without succeeding."
    " Check whether the brief, scope or model fits, then re-brief, split, or"
    " stop it."
)
#: A child's Turn itself failed (no A-row event says so) for a reason other
#: than a provider limit, and work is still open. It does not retry on its own
#: and a model switch would not help, so the parent decides with no such hint.
WAKE_CHILD_TURN_ERRORED = (
    "[CORSIA plan] The child delegated for {title} ended its Turn in error:"
    " {error} It has stopped and will not retry on its own; its work is"
    " still open. Read what it last did with delegate_status, then re-run it"
    " with delegate_send, re-brief it, or stop it."
)
#: The same event when another message was already waiting: only the parent's
#: own message was lost, and the child is running the next one.
CHILD_ASK_NOT_RUN = (
    "[CORSIA plan] Your message to the child delegated for {title} did not run:"
    " its Turn failed to start: {error} The child is now running the next"
    " message in its queue. If what you sent is still needed, send it again"
    " with delegate_send."
)
#: The child cannot run on its model: the provider refused it (usage, session,
#: quota or credit limit, #2148) or the model is unavailable and its input is
#: held (#3317). Its work and history are intact, so the recovery is the same
#: thread on a model that does not share the limit.
WAKE_CHILD_PROVIDER_REFUSED = (
    "[CORSIA plan] The child delegated for {title} cannot run on"
    " {model}: {error} Its plan and history are intact. To continue now,"
    " switch that same thread with delegate_set_model to an eligible model"
    " that does not share this limit, then tell it to resume with"
    " delegate_send. {resume_note}"
)
REFUSED_RESUMES_AT = "Otherwise it resumes on its own at {at:%Y-%m-%d %H:%M} UTC."
REFUSED_NO_RESET = (
    "No reset time is known, so on this model it may be refused again."
)
REFUSED_HELD = "Otherwise it resumes on its own once that model is ready again."
#: The child ended a Turn with work it could still move and no other wake
#: told the parent why -- often a question for the parent (#2539). It may
#: have moved its plan in that Turn; nobody is working the rest now. A child
#: with an armed watch or a block on open work is waiting on that, not on the
#: parent, and is never told this (#2637).
WAKE_CHILD_STOPPED_OPEN = (
    "[CORSIA plan] The child delegated for {title} stopped with its work"
    " still open and may be waiting on you. Read its last message"
    " (final_message below; if empty, delegate_status), then answer it with"
    " delegate_send, re-brief it, or stop it."
)
#: W5: the child's open work is held only by the user, so nothing wakes it.
WAKE_CHILD_STOPPED_ON_USER = (
    "[CORSIA plan] The child delegated for {title} stopped: its open work"
    " is held only by the user (\"{task}\": {reason}), so nothing will wake it."
    " Raise it to the user as a decision, clear it yourself if you can, or stop the child."
)
#: The child's Turn is still running but has made no model call and written
#: no message for a long time -- possibly hung, possibly just slow.
WAKE_CHILD_SILENT = (
    "[CORSIA plan] The child delegated for {title} has been silent for"
    " {minutes} minutes (no model call or message since {since} UTC) while its"
    " Turn is still running. Check it with delegate_status. If it is stuck,"
    " steer it with delegate_send or hand the step to a new worker with"
    " replace_spawned_thread; if it is just slow, leave it."
)
#: The child returned and its parent has not judged it: a returned worker is
#: idle until the parent accepts or rejects the step.
WAKE_VERDICT_OWED = (
    "[CORSIA plan] {title} ({step}) came back from {worker} {minutes} minutes ago"
    " and is still waiting for your verdict. If the work is verified, accept it"
    " (accept_with_follow_up for what is left, e.g. a merge, with any wait on the"
    " follow-up); otherwise reject it with feedback."
)
#: The child thread itself is gone (purged or deleted) while work was
#: still open, so the delegation has ended without a return.
WAKE_CHILD_THREAD_ENDED = (
    "[CORSIA plan] The child delegated for {title} was {reason} with work"
    " still open, so no return is coming. The delegation has ended;"
    " re-delegate the work if it still needs doing.{stranded_note}"
)
#: Appended when the gone child had itself delegated to workers, one clause
#: each saying what became of that worker (#2647: delete means delete).
WAKE_STRANDED_GRANDCHILDREN = " It had delegated to other workers: {workers}."
STRANDED_TOP_LEVEL = "{thread} is now a top-level agent and keeps its own work"
STRANDED_ORPHANED = "{thread} still exists with no parent; stop it with delegate_stop if it is running (the CORSIA agent can if you cannot)"
#: Replacing a worker closed steps it had delegated; those workers still run.
REPLACE_OLD_WORKER = (
    "{thread} was replaced: its open steps were closed as replaced and it can no"
    " longer report on this step, but it may still be running. Stop it with"
    " delegate_stop if it is."
)
REPLACE_STRANDED = (
    " It had delegated to {threads}, whose steps were closed the same way. To"
    " take one over, adopt it onto your own step: replace_spawned_thread (or"
    " attach_spawned_thread on an empty step) naming its thread id. Otherwise"
    " close the work and stop it."
)
#: Told once to a live worker when its step is handed to another worker.
WORKER_REPLACED = (
    "You were replaced on {step}: it now belongs to {replacement}. Stop working"
    " on it, and do not report on it."
)
#: The transcript chip lines for the two notices a worker reads about itself
#: (#2071); the agent's text above stays its own input.
WORKER_REPLACED_CHIP = "Step handed to another worker"
DECISION_DRAFTED_CHIP = "Drafted decision passed to the parent"
#: A user archived the child; reversible, so nothing was closed.
WAKE_CHILD_THREAD_ARCHIVED = (
    "[CORSIA plan] The child delegated for {title} was archived with work"
    " still open, so no return is coming while it stays archived. Its work"
    " is untouched: unarchive it to resume, or close or re-delegate the step."
)
#: A worker's own accountable blocker (B4): named by its reason, and the
#: parent is the only one who can clear it or hand it to the user.
WAKE_CHILD_BLOCKER_RAISED = (
    "[CORSIA plan] {title} raised a blocker on itself it cannot clear:"
    " {reason} Resolve it yourself, or raise it to the user as a decision."
)
#: A worker's plan decision, ready for exactly the parent-tier gate that
#: already exists (E1): the wake carries the draft so nothing need be fetched.
WAKE_CHILD_DECISION_DRAFTED = (
    "[CORSIA plan] The child delegated for {title} drafted a decision"
    " ({decision_title}) that only you can act on: parent_review then raise"
    " it to the user, or update/invalidate it and steer the child yourself."
    " The full draft follows."
)
#: A question this thread asked left the user's queue because the task it was
#: about closed (#3504). Nothing else says so: the close that withdrew it reports
#: the task, and the person can no longer see the question.
WAKE_DECISION_WITHDRAWN = (
    "[CORSIA plan] Your decision \"{decision_title}\" was withdrawn because"
    " {source_title} was closed; the person no longer sees it. If you still need"
    " its answer, raise it again from an open task."
)
#: What the transcript chip says for each plan input above, keyed by its
#: ``event_type``. The lines above are written for the agent and stay its own
#: input; the chip is one short line for the person reading the transcript.
WAKE_CHIPS = {
    "plan.task_closed": "Task closed",
    "plan.work_selected": "New current task",
    "plan.ask_released": "Artifact ask released work",
    "plan.child_returned": "Delegated work returned for your review",
    "plan.revision_requested": "Returned work was rejected",
    "plan.review_passed": "A review passed",
    "plan.review_failed": "A review failed; its revision is yours",
    "plan.review_moved_on": "Delegated worker stopped and is waiting on you",
    "plan.intent_revised": "A task’s goal changed",
    "plan.intent_input": "You commented on or changed a page being worked on",
    "plan.page_input": "Another agent commented on or changed a page being worked on",
    "plan.page_news": "A side run ended, or a page changed, during other work",
    "plan.side_run_progress": "A side run commented on or changed a page related to current work",
    "plan.prerequisite_settled": "A task you depend on settled",
    "plan.later_review": "Your Later tasks are due for review",
    "plan.conductor_task_settled": "A task you added settled",
    "plan.child_returned_nothing": "Delegated worker returned nothing",
    "plan.child_round_returned": "Delegated worker stopped and is waiting on you",
    "plan.child_step_failed": "A delegated step failed",
    "plan.child_paused_itself": "Delegated worker paused its plan",
    "plan.child_friction_threshold": "Delegated step keeps failing",
    "plan.child_turn_errored": "Delegated worker's turn ended in error",
    "plan.child_provider_refused": "Delegated worker hit a provider limit",
    "plan.child_held_local_only": "Delegated worker is held: local models only",
    "plan.child_stopped_open": "Delegated worker stopped with work open",
    "plan.child_stopped_on_user": "Delegated worker is held by the user",
    "plan.child_silent": "Delegated worker has gone silent",
    "plan.verdict_owed": "Delegated step awaits your verdict",
    "plan.child_thread_ended": "Delegated worker ended with work open",
    "plan.child_thread_archived": "Delegated worker was archived",
    "plan.child_blocker_raised": "Delegated step raised a blocker",
    "plan.child_needs_input": "Delegated worker needs input",
    "plan.child_decision_drafted": "Delegated worker drafted a decision",
    "plan.decision_answered": "Decision answered",
    "plan.decision_withdrawn": "Decision withdrawn: its task closed",
    "plan.paused": "Plan paused: stop at a safe point",
}

#: Verdict first, question last: a line cut short at its end keeps the verdict.
DECISION_WITHDRAWN_CHIP = 'Decision withdrawn: “{title}”'


def validate_account_hold_state(event_type, state) -> None:
    """Only a refused-child notice carries an account hold state, and only a known one."""
    if state is not None and (event_type != 'plan.child_provider_refused'
                              or state not in ('unready', 'pending_resume')):
        raise ValueError('invalid account hold notice state')


def account_wake_chip(event_type, state) -> str:
    """The transcript chip for a wake, naming the account state when it has one."""
    validate_account_hold_state(event_type, state)
    if state is None:
        return WAKE_CHIPS[event_type]
    return ACCOUNT_HELD_CHIP if state == 'unready' else ACCOUNT_PENDING_RESUME_CHIP
