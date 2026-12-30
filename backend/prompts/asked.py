"""Model-facing words that carry what was asked: a piece of work's goal and done-when list.

Text constants and text formatting functions only (package rule). ``plans.asked``
decides which task was asked, whether it may be told, and whether it fits; this
module owns every word an agent reads about it.
"""

from __future__ import annotations

#: Beside the workflow's own goal in the structured block.
HOW_TO_READ = (
    "intent and acceptance_criteria are the task's and current: they win where run_goal conflicts. "
    "A condition only in run_goal still applies; name it in your result."
)
#: The structured block's one line when the two fields do not fit.
BLOCK_CUT = (
    "Too long to include here. plan_read({where}node_id='{node_id}') returns the intent and "
    "acceptance criteria. Read them before you continue; if you can't, say so in your result."
)
#: Beside either form in the status after a memory cut: its reader may have met an earlier revision.
IF_REVISIONS_DIFFER = (
    "If you have seen this task at another requirements_revision, the highest one is current."
)
#: Beside the block when its reader has that work in hand, to do or to judge. The list alone reads as background.
APPLIES = (
    "Whether you do this work or judge it, the work has to meet every line of these acceptance_criteria that "
    "your part touches. Read them all before you go on, not only at the end."
)
#: The same beside the cut form, whose own line already says to read them.
APPLIES_CUT = (
    "Whether you do this work or judge it, the work has to meet every line of those acceptance criteria that "
    "your part touches."
)

_ASKED = "What was asked (revision {requirements_revision}): {intent}\nDone when: {acceptance_criteria}"
_RUN_GOAL = (
    "\n\nThe workflow's own goal (revision {requirements_revision}): {intent}\n\n"
    '"What was asked" and "Done when" are the task\'s: they win where the workflow\'s own '
    "goal conflicts. A condition only in the workflow's own goal still applies; name it in your result."
)
#: Under every copy in a message: it may be read late or sent again, after an edit whose notice was lost.
_AS_OF = (
    "\n\nThis is as of hand-over. plan_read on your task returns what was asked as it is now: where the two "
    "differ, go by the read."
)
_CUT = (
    "What was asked and Done when are too long to include here. plan_read({where}node_id='{node_id}') "
    "returns them. Read them before you continue; if you can't, say so in your result."
)
#: In the brief of a reviewer the sender already has: the message may wait, and the read says it as it is then.
_READ = (
    "What was asked and Done when: plan_read({where}node_id='{node_id}') returns them as they are now. "
    "Read them before you judge; if you can't, say so in your result."
)
#: Added to any of these lines when the workflow's own goal is left out with it.
_RUN_GOAL_CUT = " plan_read({where}node_id='{node_id}') returns the workflow's own goal."

_TASK_HEAD = 'Your plan task: "{title}" ({node_id}).\n\n'
_WHOLE_PIECE = (
    '\n\nThese are for the whole piece of work, "{title}". Your result has to meet every line your '
    "part touches."
)
_TASK_READ = (
    "\n\nBefore you start, read your task with plan_read(thread_id='{thread_id}', node_id='{node_id}'). "
    "For a workflow step it returns the step's instruction and check, and its standards: read each "
    "standards file whose text is not included."
)

#: What a reviewer handed a workflow step reads first, once the task it belongs to is known.
REVIEWER_BRIEF = (
    'You are the reviewer for the workflow step "{title}". Judge the work against this step and '
    "what was asked, not against how its author describes it.\n\n{asked}\n\n"
    "The step's check, as of hand-over: {check}"
)


def _where(thread_id: str | None) -> str:
    return "" if thread_id is None else f"thread_id='{thread_id}', "


def _cut(line: str, node_id: str, thread_id: str | None, run_read: tuple[str, str | None] | None) -> str:
    text = line.format(where=_where(thread_id), node_id=node_id)
    if run_read is not None:
        run_id, run_thread = run_read
        text += _RUN_GOAL_CUT.format(where=_where(run_thread), node_id=run_id)
    return text


def block_cut(node_id: str, thread_id: str | None, run_read: tuple[str, str | None] | None) -> str:
    """The structured block's cut line; ``run_read`` is the left-out run goal's node and thread."""
    return _cut(BLOCK_CUT, node_id, thread_id, run_read)


def asked_cut(node_id: str, thread_id: str | None, run_read: tuple[str, str | None] | None) -> str:
    """The hand-over's cut line, in place of the goal and the done-when list."""
    return _cut(_CUT, node_id, thread_id, run_read)


def asked_read(node_id: str, thread_id: str | None, run_read: tuple[str, str | None] | None) -> str:
    """The line that names the read, for a reviewer the sender already has."""
    return _cut(_READ, node_id, thread_id, run_read)


def standard_sent(path: str, revision: str | None) -> str:
    """One standards file of the step in hand, with the revision this step was sent, if it was."""
    return path if revision is None else f"{path} (revision {revision})"


def standards_read(node_id: str, thread_id: str | None) -> str:
    """In place of the step's standards files when they are not listed."""
    return f"plan_read({_where(thread_id)}node_id='{node_id}') lists them"


def asked_whole(block: dict) -> str:
    """The goal and the done-when list, the workflow's own goal when the block has one, and what the copy is as of."""
    text = _ASKED.format(
        requirements_revision=block["requirements_revision"], intent=block["intent"],
        acceptance_criteria=block["acceptance_criteria"],
    )
    run_goal = block.get("run_goal")
    if run_goal is not None:
        text += _RUN_GOAL.format(
            requirements_revision=run_goal["requirements_revision"], intent=run_goal["intent"],
        )
    return text + _AS_OF


def task_line(*, title: str, node_id: str, thread_id: str, asked: str, piece_title: str | None) -> str:
    """The line naming a handed task; ``piece_title`` is None when that task is the whole piece."""
    text = _TASK_HEAD.format(title=title, node_id=node_id) + asked
    if piece_title is not None:
        text += _WHOLE_PIECE.format(title=piece_title)
    return text + _TASK_READ.format(thread_id=thread_id, node_id=node_id)
