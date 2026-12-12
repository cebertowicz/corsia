"""What a comment side run reads, and the notes its end leaves for the agent's main run (O13, O14).

The side run is the same agent started from its saved memory, working one page while its main run
works on something else. Every can and can't in ``INSTRUCTION`` is enforced by the
``comment_side_run`` fork kind: its tool list has no plan tools, and its executor refuses writes
outside the page and its comments (O33 fix 1).
"""

from __future__ import annotations

INSTRUCTION = """You are a side run of yourself: the same agent, started from your saved memory, working only on {doc} while your main run works on something else. You can read files, and you can change only this page and its comments. You have no plan tools.

Your task for this page is "{task}". Here is what it holds, as it arrived:
{description}

Still open:
{open_lines}

Work the page the way you would in your main run: look things up, answer, rewrite the text, accept or reject suggestions, and make the decisions asked for. If you find anything on the page wrong, including something already answered, correct it.

The person's own edits are already applied. Check that each one fits the rest of the page, and change nothing in it. If one doesn't fit, say so in a comment on that text.

Answer each comment in its thread: reply to it, resolve it, acknowledge it, or accept or reject its suggestion. Whatever you don't answer stays open for your main run.

If you're told a write merged with the person's typing, read the page again and fix any sentence that reads as a mix.

Work off this page (another file, your plan, starting a worker) is for your main run, which may be changing those things now. End your last message with a section headed "For the agent:" that lists it. Leave the section out if there is none."""

# The heading the side run ends its last message with (O14).
NOTE_HEADING = "For the agent:"

# O39 (1): the fixed lines around each note the end handler appends to the page task's description.
# A later side run's description leaves out everything from an opening line through its closing line
# (O33 fix 3); text written after a note survives.
NOTE_FIRST_LINE = "For the agent, from a side run on {doc}:"
NOTE_LAST_LINE = "End of the side run's note."
_NOTE_MARK = NOTE_FIRST_LINE.split("{doc}")[0]

# O40: the general line answers only a tool outside the allowlist; a scope refusal names the page
# and stands alone, and a run that lost its page is told what to do next.
TOOL_REFUSAL = "A side run can read files, and can change only its page and that page's comments."
SCOPE_REFUSAL = "This side run can change only {doc} and its comments. It can still read files."
PAGE_GONE_REFUSAL = (
    "This side run no longer has its page, so it can't change anything. End now with your note for the agent."
)
#: ``{tokens}`` is "token" or "tokens" for ``{excess}`` (O40: this kind's plural is correct).
OVER_ROOM_TEXT = (
    "{excess} {tokens} over the remaining side-run room and was not sent; "
    "answer what you can on the page now and end with your note for the agent."
)


def instruction(*, doc: str, task: str, description: str, open_lines: str) -> str:
    """The side run's whole instruction for one page."""
    return INSTRUCTION.format(
        doc=doc, task=task, description=without_notes(description).strip() or "(nothing more)",
        open_lines=open_lines or "(nothing)",
    )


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
    """The block the end handler appends to the page task's description (O14, O39 (1))."""
    return "\n".join([NOTE_FIRST_LINE.format(doc=doc), note.strip(), NOTE_LAST_LINE])


def count(n: int, one: str, many: str | None = None) -> str:
    """``n`` with its noun in the right number: 1 comment, 2 comments, 1 time, 2 times."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def side_run_news(*, doc: str, task: str, answered: int, comments: int, checked: int, writes: int,
                  open_lines: str, note: str | None) -> str:
    """The 'side_run' row a clean end leaves for the main run's next break (O34 (1), O39 (2)).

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


def side_run_stopped(*, doc: str, task: str, at_limit: bool, open_lines: str) -> str:
    """The row a failed side run leaves (O39 (3)); at an account usage limit the page is blocked (O16)."""
    if at_limit:
        text = (f"A side run of yours on {doc} stopped at an account usage limit. What it wrote stays. "
                "The page is yours from this break.")
    else:
        text = f"A side run of yours on {doc} stopped before it finished. What it wrote stays."
    if open_lines:
        text += f" Still open on \u201c{task}\u201d:\n{open_lines}"
    return text
