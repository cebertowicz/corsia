"""What a comment side run reads, and the notes its end leaves for the agent's main run.

The side run is the same agent, copied from exactly where it was, working one page while its main run
carries on with what it was doing. Every can and can't in ``INSTRUCTION`` is enforced by the
``comment_side_run`` fork kind: its executor refuses write tools outside the page and its comments, and
every plan write but adding a follow-up to the page's task. One line is the instruction's alone: the shell
runs under the normal protected guard, which doesn't stop it changing files, so only finding things out
with it is asked, not enforced.
"""

from __future__ import annotations

# The one plan write a side run can make, said exactly, in its instruction and as the answer to an add_follow_up
# whose params isn't an object. The keys are plans.boundary_fields.OPERATION_FIELDS["add_follow_up"] and the
# length limit is plans.intent_creation.MAX_INTENT_CHARS (a test holds both to their source).
FOLLOW_UP_CALL = (
    'Add a follow-up with plan_update: plan_id "{plan_id}", operation "add_follow_up", and params holding exactly '
    'node_id "{node_id}", expected_revision {revision}, title, size, intent and acceptance_criteria, with no other '
    "keys. Keep intent to at most {max_intent_chars} characters. If the call is refused as stale, read the task with "
    "plan_read and use its revision."
)

# How doc_comment_create takes a reply and a new comment, said the same way in the instruction and in the refusal
# of a create that names no page. A reply that also names the page is refused (doceditor.comment_validation).
COMMENT_CREATE_CALL = (
    'To reply, send parent_id (the comment ID) and body. Omit doc_path and artifact_id. '
    'For a new comment, name the page with {key} "{value}".'
)

INSTRUCTION = """You are a side run of yourself: the same agent, copied from where you were, to work only on {page}. Your main run carries on with what it was doing; don't continue that work here. You can use your tools to find an answer: look things up, run shell commands, ask other agents. You can change only this page and its comments. doc_comments_list names it as {key} "{value}". """ + COMMENT_CREATE_CALL + """ The one plan change you can make is adding a follow-up to this page's task; any other is refused.

Your task for this page is "{task}" (task {node_id} in plan {plan_id}). Here is what it holds, as it arrived:
{description}

Still open:
{open_lines}

Work the page the way you would in your main run: look things up, answer, rewrite the text, accept or reject suggestions, and make the decisions asked for. If you find anything on the page wrong, including something already answered, correct it, except the person's own edits (next paragraph).

The person's own edits are already applied. Check that each one fits the rest of the page, and change nothing in it. If one doesn't fit, say so in a comment on that text.

Answer each comment in its thread: reply to it, resolve it, acknowledge it, or accept or reject its suggestion. Whatever you don't answer stays open for your main run.

Use the shell to find things out (a metric, a test, a query), never to change files or anything your main run is working on.

To ask another agent, reply in that comment's thread with tagged_agent_ids (ids from agent_roster). Say what you asked and what you have found so far, so whichever run picks up the answer can finish from the thread alone. Don't wait for the answer: carry on with the rest of the page and finish. If the tag is refused (the error says tagged agents must be in the visible roster), send it the question with delegate_send, naming the page and the comment. In that case also add a follow-up to this page's task naming the comment and the question, so your main run posts the answer in the thread when it arrives.

If you're told a write merged with the person's typing, read the page again and fix any sentence that reads as a mix.

Work off this page (another file, your plan, starting a worker) is for your main run, which may be changing those things now. When the discussion here leaves work for later, add it as a follow-up to this page's task, with intent for what was agreed and acceptance_criteria for what done means, so your main run can do it without re-reading the page. """ + FOLLOW_UP_CALL + """ End your last message with a section headed "For the agent:" that lists anything else this page leaves for your main run. Don't check your main run's other work, and don't tell it what to do next on that work. If you can't read the page, change nothing and say so there. Leave the section out if there is none."""

# The heading the side run ends its last message with.
NOTE_HEADING = "For the agent:"

# The fixed lines around each note the end handler appends to the page task's description.
# A later side run's description leaves out everything from an opening line through its closing line;
# text written after a note survives.
NOTE_FIRST_LINE = "For the agent, from a side run on {doc}:"
NOTE_LAST_LINE = "End of the side run's note."
_NOTE_MARK = NOTE_FIRST_LINE.split("{doc}")[0]

# The general line answers only a tool outside the allowlist; a scope refusal names the page
# and stands alone, and a run that lost its page is told what to do next.
TOOL_REFUSAL = (
    "A side run can look things up, run shell commands and ask other agents, and can change only its page and "
    "that page's comments. Leave anything else for your main run in your \"For the agent:\" note."
)
SCOPE_REFUSAL = "This side run can change only {page} and its comments. It can still look things up."
# A page tool call that names no page at all: ``{key}`` is doc_path, or artifact_id for a page with no stored path.
# doc_comment_create gets COMMENT_CREATE_CALL instead, since its replies must not name the page.
NO_PAGE_NAMED = 'Name this page in the call: {key} "{value}".'
# Names the page's task by its ids, so a run that read none can still make the one plan call it's offered.
PLAN_REFUSAL = (
    "A side run can read any task, but the only plan change it can make is adding a follow-up to its page's task "
    "({node_id} in plan {plan_id}). Leave any other plan change for your main run in your \"For the agent:\" note."
)
# What the main run's next break hears when a side run added follow-ups; ``{list}`` is one line per task.
FOLLOW_UPS_ADDED = (
    "Your side run on {page} added these follow-ups to your plan. "
    "They're ordinary tasks: keep them as they are, edit them, or close them with a reason: {list}"
)
PAGE_GONE_REFUSAL = (
    "This side run no longer has its page, so it can't change anything. End now with your note for the agent."
)
#: ``{tokens}`` is "token" or "tokens" for ``{excess}`` (this kind's plural is correct).
OVER_ROOM_TEXT = (
    "{excess} {tokens} over the remaining side-run room and was not sent; "
    "answer what you can on the page now and end with your note for the agent."
)

# The two passive notes the main run reads before its next input while a side run has a page, and the
# wrap-up line a side run near its wall hears once. Sections 1 and 2 of the side-runs follow-up design;
# the wording is the design's. ``{why}`` is "commented there" or "asked you for a review"; ``{n}`` is
# the whole minutes really left, at least 1, and ``{plural}`` is "" at one minute and "s" otherwise
# (the design text's grammar at one, a fix recorded for the PR body).
SIDE_RUN_STARTED = ("A side run of yours (you, copied from where you were) is working on {page}, because {who} "
                    "{why}. Don't change that page or its comments until it ends.")
SIDE_RUN_ENDED = "Your side run on {page} has ended."
# In place of SIDE_RUN_ENDED when the launch was refused after the start note and someone still waits on the page.
SIDE_RUN_NOT_STARTED = (
    "A side run of yours on {page} couldn't start, so it answered nothing: {who} is still waiting, and the page's "
    "task is still open. Carry on with your own task. You'll be told when to take the page, or if another side run "
    "starts on it."
)
WRAP_UP_LINE = (
    "This side run stops in about {n} minute{plural}. Finish the comment you're on if you can. If you can't, "
    "first add what's left as a follow-up to this page's task, then reply with what's done and what's "
    "left: once you reply, that comment counts as answered. Don't start another comment; your main run "
    'takes the ones you leave. Then end with your "For the agent:" note.'
)


def instruction(*, page: str, key: str, value: str, task: str, node_id: str, plan_id: str, revision: int,
                description: str, open_lines: str) -> str:
    """The side run's whole instruction for one page; ``page`` is its name and the path its tools take
    (``side_run_scope.page_label``), ``key`` and ``value`` how its comment tools name it
    (``side_run_scope.page_key``), and the task's ids and revision are what its plan calls take."""
    from plans.public import MAX_INTENT_CHARS

    return INSTRUCTION.format(
        page=page, key=key, value=value, task=task, node_id=node_id, plan_id=plan_id, revision=revision,
        max_intent_chars=MAX_INTENT_CHARS,
        description=without_notes(description).strip() or "(nothing more)", open_lines=open_lines or "(nothing)",
    )


def follow_up_call(*, node_id: str, plan_id: str, revision: int) -> str:
    """FOLLOW_UP_CALL for the page's task at its current revision."""
    from plans.public import MAX_INTENT_CHARS

    return FOLLOW_UP_CALL.format(node_id=node_id, plan_id=plan_id, revision=revision, max_intent_chars=MAX_INTENT_CHARS)


def without_notes(description: str) -> str:
    """The task's description with every note earlier side runs left for the main run cut out,
    from its opening line through its closing line."""
    kept: list[str] = []
    in_note = False
    for line in description.split("\n"):
        if not in_note and line.startswith(_NOTE_MARK):
            in_note = True
        elif in_note and line == NOTE_LAST_LINE:
            in_note = False
        elif not in_note:
            kept.append(line)
    return "\n".join(kept)


def note_from(body: str) -> str | None:
    """The "For the agent:" section of the side run's last message, or None when it left none."""
    at = body.rfind(NOTE_HEADING)
    if at < 0:
        return None
    note = body[at + len(NOTE_HEADING):].strip()
    return note or None


def note_block(doc: str, note: str) -> str:
    """The block the end handler appends to the page task's description."""
    return "\n".join([NOTE_FIRST_LINE.format(doc=doc), note.strip(), NOTE_LAST_LINE])


def count(n: int, one: str, many: str | None = None) -> str:
    """``n`` with its noun in the right number: 1 comment, 2 comments, 1 time, 2 times."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def side_run_news(*, doc: str, task: str, answered: int, comments: int, checked: int, writes: int,
                  open_lines: str, note: str | None) -> str:
    """The 'side_run' row a clean end leaves for the main run's next break.

    A clause whose count is zero is left out.
    """
    clauses = []
    if comments:
        clauses.append(f"answered {answered} of the {count(comments, 'comment')} it was given")
    if checked:
        clauses.append(f"checked {count(checked, 'edit')}")
    if writes:
        clauses.append(f"changed the page {count(writes, 'time')}")
    text = f"A side run of yours worked on {doc} (task \u201c{task}\u201d)."
    if clauses:
        joined = clauses[0] if len(clauses) == 1 else ", ".join(clauses[:-1]) + " and " + clauses[-1]
        text += f" It {joined}."
    if open_lines:
        text += f"\nStill open:\n{open_lines}"
    if note:
        text += f"\nIt left this for you:\n{note.strip()}"
    return text


def follow_ups_added(page: str, added: list[tuple[str, str]]) -> str:
    """The break's line for the follow-ups a side run added, each by its id and title, in the order added."""
    lines = "".join(f"\n- {node_id} “{title}”" for node_id, title in added)
    return FOLLOW_UPS_ADDED.format(page=page, list=lines)


def side_run_stopped(*, doc: str, task: str, at_limit: bool, open_lines: str, taken: bool = False,
                     not_started: bool = False, wall_minutes: int | None = None) -> str:
    """What a failed side run's end tells the main run.

    A stop at an account usage limit is told by the break that unblocks the page, where the main run
    takes the page itself if anything is owed there (``taken``). A run that couldn't start
    (``not_started``: no exact copy of the agent's last send) wrote nothing, so it doesn't say what stays;
    it is told where the main run takes the page, or by the break that unblocks it. A run cut off at its
    wall is told it ran out of its ``wall_minutes``, which the caller gives only for that end; every
    other failure keeps the line above.
    """
    if at_limit or not_started:
        text = (f"A side run of yours on {doc} couldn't start." if not_started else
                f"A side run of yours on {doc} stopped at an account usage limit. What it wrote stays.")
        text += " The page is yours now." if taken else " The page isn't yours; carry on with your task."
    elif wall_minutes is not None:
        text = f"A side run of yours on {doc} ran out of its {wall_minutes} minutes. What it wrote stays."
    else:
        text = f"A side run of yours on {doc} stopped before it finished. What it wrote stays."
    if open_lines:
        text += f" Still open on \u201c{task}\u201d:\n{open_lines}"
    return text


# The break note's first line, which says what a side run is; each page's group follows under its own heading.
BREAK_NOTE_HEADER = (
    "A side run is you, copied from where you were, to work one page. "
    "Since you last started, set aside, finished or switched a task, on pages a side run of yours had or that were waiting:"
)
BREAK_NOTE_PAGE = "{doc} (task \u201c{task}\u201d):"


def break_note(groups: list[tuple[str, str, list[str], str | None]]) -> str:
    """One note for everything the main run didn't hear live, one group per page, oldest first.

    Each group is (doc, task, lines, answered): its rows as they were written, then the all-answered line when
    that page's task owes nothing.
    """
    parts = [BREAK_NOTE_HEADER]
    for doc, task, lines, answered in groups:
        parts.append("\n".join([BREAK_NOTE_PAGE.format(doc=doc, task=task), *lines, *([answered] if answered else [])]))
    return "\n\n".join(parts)


# The note main hears while it is on related work and a side run has the page. A
# run's first note opens with PROGRESS_FIRST; a note after main took the earlier one lists only what is
# new, so it opens with PROGRESS_LATER. Steps are appended; the one exception is the count on the single
# changed-the-page line, raised where that line first appeared, and covering only this note's changes.
PROGRESS_FIRST = ("Your side run on {doc} (you, copied from where you were, to work that page) has the page "
                  "until it ends. Don't change the page or its comments until then. So far it has:")
PROGRESS_LATER = ("Your side run on {doc} still has the page. Don't change the page or its comments until it "
                  "ends. Since the last note it has:")
STEP_PAGE_CHANGED = "- changed the page"
STEP_PAGE_CHANGED_TIMES = "- changed the page ({n} times)"
STEP_REPLIED = "- replied to comment {id}"
STEP_RESOLVED = "- resolved comment {id}"
STEP_ACKNOWLEDGED = "- acknowledged comment {id}"
STEP_ACCEPTED = "- accepted suggestion {id}"
STEP_REJECTED = "- rejected suggestion {id}"
STEP_COMMENTED = "- commented on the page"
PROGRESS_FINISHED = "- finished. The page is yours now."
# A clean end that left nothing on the page task owed settles it: said in its news row, or ends its progress note.
SIDE_RUN_SETTLED = ("Your side run on {page} answered everything there and marked its task done. "
                    "A new comment there starts a new task.")
PROGRESS_STOPPED = "- stopped before it finished. What it wrote stays, and the page is yours now."
# A run cut off at its wall: the same close, naming the wall the design's hard-stop row gives.
PROGRESS_OUT_OF_TIME = "- ran out of its {minutes} minutes. What it wrote stays, and the page is yours now."
_TIMES_PREFIX = STEP_PAGE_CHANGED + " ("


def progress_note(previous: str | None, line: str, *, doc: str, first: bool) -> str:
    """The progress note with ``line`` added: a new note when ``previous`` is None (the first of the run
    when ``first``), else ``previous`` with the line appended, or its page-change count raised."""
    lines = (previous if previous is not None else (PROGRESS_FIRST if first else PROGRESS_LATER).format(doc=doc)
             ).split("\n")
    if line == STEP_PAGE_CHANGED:
        for at, old in enumerate(lines):
            if old == STEP_PAGE_CHANGED or (old.startswith(_TIMES_PREFIX) and old.endswith(" times)")):
                times = 1 if old == STEP_PAGE_CHANGED else int(old[len(_TIMES_PREFIX):-len(" times)")])
                lines[at] = STEP_PAGE_CHANGED_TIMES.format(n=times + 1)
                return "\n".join(lines)
    lines.append(line)
    return "\n".join(lines)


def progress_end(*, finished: bool, open_lines: str, settled_page: str | None = None,
                 wall_minutes: int | None = None) -> str:
    """The closing line(s) of the progress note: a clean end (one that settled the task on
    ``settled_page`` says so), or a failure with what is still open. A failure at the run's wall
    (``wall_minutes`` given) names it; every other failure keeps ``PROGRESS_STOPPED``."""
    if finished:
        return f"- finished.\n{SIDE_RUN_SETTLED.format(page=settled_page)}" if settled_page else PROGRESS_FINISHED
    closing = PROGRESS_STOPPED if wall_minutes is None else PROGRESS_OUT_OF_TIME.format(minutes=wall_minutes)
    return closing + (f"\n{open_lines}" if open_lines else "")
