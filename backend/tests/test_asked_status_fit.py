"""What gives way when the status after a memory cut is too long: in one order, never what was asked.

The done-when list grows a little at a time, so each status is one step tighter than
the last. The next step gives way first, then the plan's top rows, then the standards
to the read that lists them, then what was asked to its cut form, after which the
rows come back. The current task is last.
"""

from __future__ import annotations

import pytest

from plans import service, status_context
from tests.asked_helpers import PUBLIC, attach, piece, run, task
from tests.child_parent_notice_helpers import db
from tests.review_settle_helpers import AUTHOR
from tests.test_asked_back_in_hand import APPLIES_CUT
from tests.test_asked_status import DIFFER, _clock, _receipt, assert_only_adds, standards, start, status

__all__ = ["_clock", "db", "standards"]

LIMIT = 2048


def _size(found: dict) -> int:
    return len(status_context.render(found).encode())


def _stage(found: dict) -> tuple:
    """How far each part has given way, in the order they do; a part that is not there is None."""
    def shrunk(key: str) -> bool | None:
        return None if found[key] is None else "title" not in found[key]

    return (
        shrunk("next_step"), len(found["top_of_plan"]["items"]), isinstance(found["standards"], str),
        "cut" in found["asked"], shrunk("current_task"),
    )


def _grown(db, whole, thread_id: str = AUTHOR):
    """The status at each length of the piece's done-when list, from short to far too long."""
    for length in range(1, 2000, 16):
        service.touch_node(db, whole.id, acceptance_criteria="d" * length)
        found = status(db, thread_id)
        assert _size(found) <= LIMIT
        yield found


def _full_plan(db, standards, owner: str = AUTHOR):
    """A step with a sent standard, and more rows at the top of ``owner``'s plan than one."""
    path = standards()
    whole = piece(db, goal="Open?", done="Done")
    _phase, steps = run(db, parent=whole, goal="One page.")
    if owner != AUTHOR:
        attach(db, steps["Estimate"], owner)
    for number in range(6):
        task(db, owner=owner, title=f"Other work {number}")
    if owner == AUTHOR:
        start(db, steps["Estimate"])
    _receipt(db, steps["Estimate"], path, "1a2b3c4d" + "0" * 56)
    return whole, steps


@pytest.mark.parametrize("reader", [AUTHOR, "helper"])
def test_each_part_gives_way_in_order_and_the_rows_come_back_after_the_cut(db, standards, reader):
    """An agent has a current task and so no next step; a helper that started nothing has the reverse."""
    whole, _steps = _full_plan(db, standards, reader)
    has_next = None if reader == AUTHOR else False
    current = False if reader == AUTHOR else None

    seen = list(dict.fromkeys(_stage(found) for found in _grown(db, whole, reader)))

    full = seen[0][1]
    assert full >= 6 and seen[0] == (has_next, full, False, False, current)
    if has_next is False:
        assert seen.pop(0) and seen[0] == (True, full, False, False, current)
        has_next = True
    *rows, listed, cut = seen
    assert [stage[1] for stage in rows] == sorted({stage[1] for stage in rows}, reverse=True)
    assert rows[-1] == (has_next, 1, False, False, current) and len(rows) > 2
    assert {(*stage[:1], *stage[2:]) for stage in rows} == {(has_next, False, False, current)}
    assert listed == (has_next, 1, True, False, current)
    assert cut == (has_next, full, True, True, current)


def test_the_cut_form_names_each_read(db, standards):
    whole, steps = _full_plan(db, standards)

    *_, last = _grown(db, whole)

    assert last["standards"] == f"plan_read(node_id='{steps['Estimate']}') lists them"
    assert last["asked"] == {
        "node_id": whole.id, "title": "Sunday opening", "requirements_revision": 1,
        "cut": (
            f"Too long to include here. plan_read(node_id='{whole.id}') returns the intent and acceptance "
            "criteria. Read them before you continue; if you can't, say so in your result. "
            f"plan_read(node_id='{_run_of(db, steps)}') returns the workflow's own goal."
        ),
        "if_revisions_differ": DIFFER, "applies_to_your_work": APPLIES_CUT,
    }


def _run_of(db, steps) -> str:
    return service._node_row(db, steps["Estimate"])["parent_id"]


def test_a_helpers_reads_name_the_plan_that_holds_each_task(db, standards):
    whole, steps = _full_plan(db, standards, "helper")

    *_, last = _grown(db, whole, "helper")

    where = f"plan_read(thread_id='{AUTHOR}', node_id="
    assert last["asked"]["cut"].startswith(f"Too long to include here. {where}'{whole.id}') returns")
    assert f" {where}'{_run_of(db, steps)}') returns the workflow's own goal." in last["asked"]["cut"]
    assert last["standards"] == f"{where}'{steps['Estimate']}') lists them"


def test_the_read_of_what_was_asked_outlasts_every_other_part(db, standards, monkeypatch):
    """With room for nothing, each part is at its shortest and the read is still there."""
    whole, _steps = _full_plan(db, standards)
    service.touch_node(db, whole.id, acceptance_criteria="d" * 2400)
    monkeypatch.setattr(status_context, "CHECKPOINT_BYTES", 1)

    found = status(db)

    assert _stage(found) == (None, 1, True, True, True)
    assert whole.id in found["asked"]["cut"]


def test_a_block_shorter_than_its_cut_form_is_kept_whole(db, monkeypatch):
    """A short goal costs less than the line naming its read, so cutting it would save nothing."""
    start(db, task(db, intent="Open?"))
    monkeypatch.setattr(status_context, "CHECKPOINT_BYTES", 1)

    found = status(db)

    assert "title" not in found["current_task"]
    assert found["asked"]["intent"] == "Open?" and "cut" not in found["asked"]


def test_the_biggest_status_still_fits_with_the_read_of_what_was_asked(db, standards):
    """Every part at its longest at once, for a helper whose reads all name another plan."""
    long, helper = "\u0117" * 60, "h" * 36
    path = standards()
    whole = piece(db, title=long, goal="g" * 600, done="d" * 5000)
    _phase, steps = run(db, parent=whole, goal="r" * 600)
    attach(db, steps["Estimate"], helper)
    _receipt(db, steps["Estimate"], path, "1a2b3c4d" + "0" * 56)
    own = task(db, owner=helper, title=long)
    for _number in range(12):
        task(db, owner=helper, title=long)
    start(db, own, helper)

    found = status(db, helper)

    assert _size(found) <= LIMIT
    assert whole.id in found["asked"]["cut"] and found["asked"]["if_revisions_differ"] == DIFFER
    assert "delegated_plan_guidance" in found and found["current_task"]["id"] == own


def test_a_status_with_neither_key_is_fitted_as_before(db, monkeypatch):
    """A reviewer whose plan does not fit: the same rows and the same reads as every other status."""
    _phase, steps = run(db, parent=piece(db), steps=PUBLIC)
    attach(db, steps["Review"], "reviewer", version="v1")
    for number in range(12):
        task(db, owner="reviewer", title=f"Another piece of work, number {number}")
    monkeypatch.setattr(status_context, "CHECKPOINT_BYTES", 1200)

    found = assert_only_adds(db, "reviewer")

    assert 1 < len(found["top_of_plan"]["items"]) < 10
