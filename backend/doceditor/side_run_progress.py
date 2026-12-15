"""What a side run tells its agent's main run while main is on related work.

Each step of the run that changed the page or a comment adds one line to a single unread note; the
run's end adds its closing line. Main on unrelated work, or free, hears none of it live: the run's end
leaves a news row for its next break instead. Every call runs inside the caller's write.
"""

from __future__ import annotations

from typing import Any

_PAGE_WRITES = frozenset({"edit_file", "multi_edit"})


def step_line(tool: str, arguments: dict[str, Any]) -> str | None:
    """The note's line for one successful side-run step, or None for a step the note doesn't list."""
    from prompts import comment_side_run as text

    if tool in _PAGE_WRITES:
        return text.STEP_PAGE_CHANGED
    if tool == "doc_comment_create":
        parent = arguments.get("parent_id")
        return text.STEP_REPLIED.format(id=parent) if parent else text.STEP_COMMENTED
    if tool != "doc_comment_update":
        return None
    comment = arguments.get("comment_id")
    decision = arguments.get("decision")
    if decision in ("accept", "reject"):
        return (text.STEP_ACCEPTED if decision == "accept" else text.STEP_REJECTED).format(id=comment)
    if arguments.get("resolved") is True:
        return text.STEP_RESOLVED.format(id=comment)
    if arguments.get("acked") is True:
        return text.STEP_ACKNOWLEDGED.format(id=comment)
    return None


def on_step(db, fork_id: str, line: str) -> str | None:
    """Add ``line`` to main's note while ``fork_id`` has the page and main is on related work."""
    claim = db.execute("SELECT * FROM doc_page_claims WHERE fork_id=? AND holder='fork'", (fork_id,)).fetchone()
    if claim is None:
        return None
    return tell(db, str(claim["node_id"]), str(claim["thread_id"]), fork_id, line)


def tell(db, node_id: str, thread_id: str, fork_id: str, line: str, *, related: bool | None = None) -> str | None:
    """Add ``line`` to the run's one unread note when main is on related work; the note's id, or None
    when main is not on related work or cannot be told. ``related`` is main's state read before the
    caller marked the task done (a done task is related to nothing); otherwise it is read here."""
    from doceditor import page_claims
    from plans import public
    from prompts.comment_side_run import progress_note

    if related is None:
        related = page_claims.main_state(db, thread_id, node_id) == page_claims.RELATED
    if not related:
        return None
    artifact_id = page_claims.page_artifact(db, node_id)
    doc = public.artifact_name(db, artifact_id) if artifact_id else "the page"
    plan_id = str(db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (node_id,)).fetchone()[0])
    return public.append_side_run_progress(
        db, recipient=thread_id, node_id=node_id, fork_id=fork_id, plan_id=plan_id,
        extend=lambda previous, first: progress_note(previous, line, doc=doc, first=first))
