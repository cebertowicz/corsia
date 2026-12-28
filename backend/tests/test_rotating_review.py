"""The rotating checkpoint review: which entries a checkpoint offers and how many.

Requirements RT-1 to RT-7 of the continuity retirement design: the queue is every
active entry ordered by last review or change, a batch is sized by tokens and by
the room the fork's window leaves, each verdict stamps a review time, the write
cap counts only writes, and every skip has its own logged reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from tests.test_checkpoint_placement import _add, _lesson, _mark, _raw, _review_setup
from tests.test_continuity_staging import (
    _capture_install,
    _connect,
    _db,
    _request,
    _running,
    _seed_thread,
    _tool_db,
)

_OLD = "2025-01-01T00:00:00+00:00"
_INSTALLED = "2026-01-01T00:00:00+00:00"


def _stamp(db, entry_id: int, when: str) -> None:
    db.execute(
        "UPDATE continuity_entries SET updated_at=? WHERE thread_id='thread-1' AND entry_id=?",
        (when, entry_id),
    )
    db.commit()


def _install(db, checkpoint_id: str) -> None:
    from infra.checkpoints import capture, install

    capture(checkpoint_id, raw_result="usable body", usage_json=None,
            captured_at=_INSTALLED, db=db)
    install(checkpoint_id, installed_at=_INSTALLED, db=db)
    db.commit()


def _offered(block: str | None) -> list[dict]:
    assert block is not None
    return json.loads(block.split("Entries:\n", 1)[1])


def _logs():
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="INFO")
    return messages, sink


@pytest.fixture
def setup(tmp_path, monkeypatch):
    path, db, *_ = _review_setup(tmp_path, monkeypatch)
    # Start from an empty thread: the helper seeds two entries and a checkpoint
    # this file does not want. Each test opens its checkpoint after its entries.
    db.execute("DELETE FROM checkpoints")
    db.execute("DELETE FROM continuity_entries")
    db.commit()
    return path, db


def _open(db, checkpoint_id: str = "cp-1") -> None:
    """Open a checkpoint; a later one covers a later message, so it is a new one."""
    from dataclasses import replace

    from infra.checkpoints import create_running

    if checkpoint_id == "cp-1":
        _running(db)
    else:
        db.execute(
            "INSERT INTO messages (id,thread_id,role,content,created_at,seq) "
            "VALUES ('thread-1-m9','thread-1','user','later','t0',9)"
        )
        db.commit()
        create_running(
            replace(_request("thread-1", checkpoint_id), through_seq=9,
                    previous_generation_id="cp-1",
                    through_message_id="thread-1-m9"),
            db=db,
        )
    db.commit()


def test_queue_is_every_active_entry_oldest_reviewed_or_changed_first(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    _, db = setup
    monkeypatch.setattr("core.placement_answer.history", lambda *_: [])
    newest = _add(db, "facts", _lesson("newest fact"))
    step = _add(db, "next_actions", _lesson("run the next test"))
    oldest = _add(db, "decisions", {**_lesson("oldest decision"), "rationale": "r"})
    middle = _add(db, "active_constraints", _lesson("middle constraint"))
    for entry, when in ((oldest, "2025-01-01"), (middle, "2025-02-01"),
                        (step, "2025-03-01"), (newest, "2025-04-01")):
        _stamp(db, entry, f"{when}T00:00:00+00:00")
    _open(db)

    offered = _offered(review_block("cp-1", "thread-1", 20_000, db=db))

    assert [item["entry_id"] for item in offered] == [oldest, middle, step, newest]
    assert [item["kind"] for item in offered] == [
        "lesson", "user_rule", "work_state", "work_state",
    ]


def test_entries_changed_since_the_previous_install_are_not_offered(setup) -> None:
    from core.placement_review import review_block

    _, db = setup
    old = _add(db, "facts", _lesson("old fact"))
    _stamp(db, old, _OLD)
    _open(db)
    _install(db, "cp-1")
    fresh = _add(db, "facts", _lesson("written after the last checkpoint"))
    _open(db, "cp-2")

    offered = _offered(review_block("cp-2", "thread-1", 20_000, db=db))

    assert [item["entry_id"] for item in offered] == [old]
    assert fresh not in [item["entry_id"] for item in offered]


def test_only_a_selected_mark_still_current_keeps_an_entry_out(setup) -> None:
    from core.placement_review import review_block
    from infra.placement_marks import set_mark

    _, db = setup
    queued, kept, outdated = (_add(db, "facts", _lesson(text)) for text in "abc")
    for entry in (queued, kept, outdated):
        _stamp(db, entry, _OLD)
    revision = lambda entry: _mark(db, entry)["revision"]  # noqa: E731
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=queued,
             state="selected", revision=revision(queued), detail="{}")
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=kept,
             state="reaffirmed", revision=revision(kept), detail=None)
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=outdated,
             state="selected", revision=revision(outdated) - 1, detail="{}")
    db.commit()
    _open(db)

    offered = _offered(review_block("cp-1", "thread-1", 20_000, db=db))

    assert sorted(item["entry_id"] for item in offered) == sorted([kept, outdated])


def _many_facts(db, count: int) -> list[int]:
    ids = [_add(db, "facts", _lesson(f"fact {n} " + "word " * 500)) for n in range(count)]
    for position, entry in enumerate(ids):
        _stamp(db, entry, f"2025-01-{position + 1:02d}T00:00:00+00:00")
    _open(db)
    return ids


def _entry_tokens(db, thread_id: str = "thread-1") -> list[int]:
    from core.placement_review import _due_entries, _offer, _offer_tokens

    due = _due_entries(db, "cp-1", thread_id)
    return [_offer_tokens(_offer(db, thread_id, entry)) for entry in due]


def test_batch_fills_oldest_first_and_offers_nothing_when_no_entry_fits(setup) -> None:
    from core.placement_review import _fixed_text, review_block
    from core.token_estimation import _text_tokens

    _, db = setup
    ids = _many_facts(db, 4)
    each = _entry_tokens(db)
    fixed = _text_tokens(_fixed_text(db, "thread-1", True), None)

    two = _offered(review_block("cp-1", "thread-1", fixed + each[0] + each[1], db=db))
    messages, sink = _logs()
    try:
        none = review_block("cp-1", "thread-1", fixed + each[0] - 1, db=db)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in two] == ids[:2]
    assert none is None
    assert any("placement.review_skipped" in m and "reason=no-room" in m for m in messages)


def test_an_entry_that_does_not_fit_never_holds_back_the_ones_behind_it(setup) -> None:
    from core.placement_review import _fixed_text, review_block
    from core.token_estimation import _text_tokens

    _, db = setup
    large = _add(db, "facts", _lesson("large " + "word " * 700))
    small = [_add(db, "facts", _lesson(f"small {n}")) for n in range(2)]
    for position, entry in enumerate((large, *small)):
        _stamp(db, entry, f"2025-01-{position + 1:02d}T00:00:00+00:00")
    _open(db)
    each = _entry_tokens(db)
    fixed = _text_tokens(_fixed_text(db, "thread-1", True), None)
    messages, sink = _logs()
    try:
        offered = _offered(review_block("cp-1", "thread-1", fixed + each[0] - 1, db=db))
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in offered] == small
    batch = [m for m in messages if "placement.review_batch" in m]
    assert len(batch) == 1 and "entries=2" in batch[0] and "passed_over=1" in batch[0]


def test_no_history_search_runs_for_an_entry_too_long_on_its_own(
    setup, monkeypatch
) -> None:
    from core.placement_review import _fixed_text, review_block
    from core.token_estimation import _text_tokens

    _, db = setup
    large = _add(db, "active_constraints", _lesson("large " + "word " * 700))
    small = _add(db, "active_constraints", _lesson("small"))
    for position, entry in enumerate((large, small)):
        _stamp(db, entry, f"2025-01-{position + 1:02d}T00:00:00+00:00")
    _open(db)
    searched: list[int] = []

    def history(_db, _thread_id, offer) -> list[dict]:
        searched.append(offer["entry_id"])
        return []

    monkeypatch.setattr("core.placement_answer.history", history)
    room = _text_tokens(_fixed_text(db, "thread-1", True), None) + 300

    offered = _offered(review_block("cp-1", "thread-1", room, db=db))

    assert [item["entry_id"] for item in offered] == [small]
    assert searched == [small]


def test_every_searched_entry_is_offered_with_the_history_that_fits(
    setup, monkeypatch
) -> None:
    """A search whose entry was then left out would be paid again for each one behind it."""
    from core.placement_review import _fill, _offer_tokens, _own_text

    _, db = setup
    hits = [{"field": "decisions", "statement": f"hit {n} " + "word " * 40} for n in range(3)]
    searched: list[int] = []

    def history(_db, _thread_id, offer) -> list[dict]:
        searched.append(offer["entry_id"])
        return hits

    monkeypatch.setattr("core.placement_answer.history", history)
    due = [
        {"entry_id": n, "field": "active_constraints", "body": _lesson(f"rule {n}"),
         "kept_reason": None}
        for n in range(1, 21)
    ]
    own = _own_text(due[0])
    two_hits = _offer_tokens({**own, "earlier_history": hits[:2]})

    partly, partly_cut = _fill(db, "thread-1", due[:1], two_hits)
    bare, bare_cut = _fill(db, "thread-1", due[:1], _offer_tokens(own))
    searched.clear()
    batch, _ = _fill(db, "thread-1", due, 2 * _offer_tokens({**own, "earlier_history": hits}))

    assert partly[0]["earlier_history"] == hits[:2] and partly_cut == 1
    assert "earlier_history" not in bare[0] and bare_cut == 1
    assert batch and searched == [item["entry_id"] for item in batch]
    assert len(searched) < len(due)


def _equal_facts(db, count: int, pad: int) -> tuple[int, int]:
    """``count`` due entries of one length; the fixed text's tokens and a full batch's.

    One length, at each remainder of the estimate's rounding, is the hardest case:
    every entry then loses the same fraction of a token.
    """
    from core.placement_review import _fixed_text
    from core.token_estimation import _text_tokens

    for n in range(count):
        _add(db, "facts", _lesson(f"fact {n:02d} " + "x" * pad))
    _open(db)
    fixed = _text_tokens(_fixed_text(db, "thread-1", True), None)
    return fixed, sum(_entry_tokens(db)[:17])


_REMAINDERS = pytest.mark.parametrize("pad", range(3))
_COUNTS = pytest.mark.parametrize("count", [1, 40])


@_REMAINDERS
@_COUNTS
def test_the_finished_text_never_passes_its_room_or_the_cap(
    setup, monkeypatch, count, pad
) -> None:
    """Rounding and separators add up over a batch, so the whole text is measured."""
    from core.placement_review import review_block
    from core.token_estimation import _text_tokens

    _, db = setup
    fixed, full = _equal_facts(db, count, pad)
    cap = "infra.placement_marks.REVIEW_BATCH_TOKENS"
    for spare in range(full, full + 8):
        monkeypatch.setattr(cap, 1_000_000)
        block = review_block("cp-1", "thread-1", fixed + spare, db=db)
        assert _text_tokens(block, None) <= fixed + spare
        monkeypatch.setattr(cap, spare)
        offered = _offered(review_block("cp-1", "thread-1", 1_000_000, db=db))
        assert _text_tokens(json.dumps(offered, ensure_ascii=False), None) <= spare


@pytest.mark.asyncio
@_REMAINDERS
@_COUNTS
async def test_the_instruction_with_its_review_never_passes_the_forks_room(
    setup, monkeypatch, count, pad
) -> None:
    from core.placement_review import attach_review
    from core.token_estimation import _text_tokens

    path, db = setup
    fixed, full = _equal_facts(db, count, pad)
    db.close()
    monkeypatch.setattr("infra.config.DB_PATH", path)
    monkeypatch.setattr("infra.database.DB_PATH", path)
    reviewed = 0
    for dots in range(3):
        request = _checkpoint_request(200_000, "Summarize." + "." * dots)
        own = _text_tokens(request.instruction, None)
        for room in range(own + fixed + full, own + fixed + full + 8):
            monkeypatch.setattr(
                "core.checkpoint_room.fork_instruction_room", lambda *_args, room=room: room)
            result = await attach_review(request)
            reviewed += result.instruction != request.instruction
            assert _text_tokens(result.instruction, None) <= room
    assert reviewed


def test_a_search_that_found_nothing_always_says_so_and_is_not_counted_as_cut(
    setup, monkeypatch
) -> None:
    from core.placement_review import _fill, _offer_tokens, _own_text

    _, db = setup
    monkeypatch.setattr("core.placement_answer.history", lambda *_args: [])
    due = [{"entry_id": 1, "field": "active_constraints", "body": _lesson("rule"),
            "kept_reason": None}]
    most = _offer_tokens({**_own_text(due[0]), "earlier_history": []})

    offered = []
    for budget in range(most - 15, most + 1):
        entries, cut = _fill(db, "thread-1", due, budget)
        assert cut == 0
        offered += entries

    assert offered and all(entry["earlier_history"] == [] for entry in offered)


def test_an_entry_passed_over_is_offered_first_at_the_next_checkpoint(
    setup, monkeypatch
) -> None:
    from core.placement_review import _fixed_text, review_block
    from core.token_estimation import _text_tokens

    path, db = setup
    first = _add(db, "facts", _lesson("first " + "word " * 100))
    large = _add(db, "facts", _lesson("large " + "word " * 700))
    last = _add(db, "facts", _lesson("last"))
    for position, entry in enumerate((first, large, last)):
        _stamp(db, entry, f"2025-01-{position + 1:02d}T00:00:00+00:00")
    _open(db)
    # Room for the large entry on its own, but not after the first one.
    room = _text_tokens(_fixed_text(db, "thread-1", True), None) + _entry_tokens(db)[1]
    one = _offered(review_block("cp-1", "thread-1", room, db=db))
    db.close()
    continuity = _tool_db(path, monkeypatch)
    for entry in (first, last):
        continuity._run(
            "thread-1", "review",
            {"entry_id": entry, "verdict": "reaffirm", "reason": "still true"}, "cp-1",
        )
    db = _connect(str(path))
    _install(db, "cp-1")
    _open(db, "cp-2")
    two = _offered(review_block("cp-2", "thread-1", room, db=db))

    assert [item["entry_id"] for item in one] == [first, last]
    assert [item["entry_id"] for item in two] == [large]


def test_batch_never_passes_the_token_cap_however_much_room_there_is(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    _, db = setup
    ids = _many_facts(db, 4)
    each = _entry_tokens(db)
    monkeypatch.setattr("infra.placement_marks.REVIEW_BATCH_TOKENS", each[0] + each[1])
    messages, sink = _logs()
    try:
        offered = _offered(review_block("cp-1", "thread-1", 1_000_000, db=db))
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in offered] == ids[:2]
    batch = [m for m in messages if "placement.review_batch" in m]
    assert len(batch) == 1
    assert "entries=2" in batch[0] and "kinds=work_state=2" in batch[0]


def _checkpoint_request(window: int, instruction: str = "Summarize."):
    from core.checkpoint_types import CheckpointProviderForkRequest
    from core.fork_types import FORK_OUTPUT_TOKENS

    return CheckpointProviderForkRequest(
        fork_id="cp-1", thread_id="thread-1",
        target=SimpleNamespace(context_window=window),
        instruction=instruction, reasoning_effort=None, working_dir=".",
        max_output_tokens=FORK_OUTPUT_TOKENS,
    )


@pytest.mark.asyncio
async def test_a_smaller_window_gets_a_smaller_batch_and_a_tiny_one_none(
    setup, monkeypatch
) -> None:
    from core.checkpoint_room import fork_instruction_room
    from core.placement_review import attach_review
    from core.token_estimation import _text_tokens

    path, db = setup
    _many_facts(db, 12)
    db.close()
    monkeypatch.setattr("infra.config.DB_PATH", path)
    monkeypatch.setattr("infra.database.DB_PATH", path)

    sizes = {}
    for window in (1_000_000, 200_000, 100_000, 32_000):
        request = _checkpoint_request(window)
        attached = await attach_review(request)
        block = attached.instruction[len(request.instruction):]
        sizes[window] = len(_offered(block.split("\n\n", 1)[1])) if block else 0
        room = fork_instruction_room(window, request.max_output_tokens)
        assert _text_tokens(attached.instruction, None) <= max(room, _text_tokens("Summarize.", None))

    assert sizes[1_000_000] >= sizes[200_000] > sizes[100_000] > sizes[32_000] == 0


def test_fork_room_is_the_launch_reserve_less_output_and_one_tool_round_trip() -> None:
    from core.fork_pressure import CHECKPOINT_INSTRUCTION_BUDGET_TOKENS
    from core.fork_pressure import soft_pressure_remaining
    from core.checkpoint_room import fork_instruction_room
    from core.fork_types import FORK_OUTPUT_TOKENS, FORK_TOOL_ROUND_TRIP_TOKENS

    # The window that launches at exactly the instruction budget is unchanged.
    assert fork_instruction_room(200_000, FORK_OUTPUT_TOKENS) == (
        CHECKPOINT_INSTRUCTION_BUDGET_TOKENS
    )
    assert CHECKPOINT_INSTRUCTION_BUDGET_TOKENS == 8_192
    for window in (32_000, 64_000, 100_000, 200_000, 1_000_000):
        assert fork_instruction_room(window, FORK_OUTPUT_TOKENS) == max(
            soft_pressure_remaining(window)
            - FORK_OUTPUT_TOKENS - FORK_TOOL_ROUND_TRIP_TOKENS, 0,
        )
    assert fork_instruction_room(32_000, FORK_OUTPUT_TOKENS) == 0


def test_a_checkpoint_does_not_launch_earlier_than_before() -> None:
    from core.fork_pressure import WARM_FORK_RESERVE_TOKENS
    from core.fork_pressure import soft_pressure_remaining

    assert WARM_FORK_RESERVE_TOKENS == 16_384 + 8_192 + 4_096
    assert soft_pressure_remaining(200_000) == 28_672


def test_every_verdict_stamps_a_review_time_and_sends_the_entry_to_the_back(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    path, db = setup
    first, second, third = (_add(db, "facts", _lesson(text)) for text in "abc")
    for entry, when in ((first, "2025-01-01"), (second, "2025-02-01"), (third, "2025-03-01")):
        _stamp(db, entry, f"{when}T00:00:00+00:00")
    _open(db)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    kept = continuity._run(
        "thread-1", "review",
        {"entry_id": first, "verdict": "reaffirm", "reason": "freeze until Friday"}, "cp-1",
    )
    queued = continuity._run(
        "thread-1", "review", {"entry_id": second, "verdict": "select", "placement": _raw()},
        "cp-1",
    )
    db = _connect(str(path))
    unreviewed = db.execute("SELECT reviewed_at FROM continuity_entries").fetchall()
    _install(db, "cp-1")
    stamps = {
        entry: db.execute(
            "SELECT reviewed_at FROM continuity_entries WHERE entry_id=?", (entry,)
        ).fetchone()[0]
        for entry in (first, second, third)
    }
    _open(db, "cp-2")
    offered = _offered(review_block("cp-2", "thread-1", 20_000, db=db))

    assert kept == f"Staged entry {first} verdict reaffirm."
    assert queued == f"Staged entry {second} verdict select."
    assert [row[0] for row in unreviewed] == [None, None, None]
    assert stamps[first] and stamps[second] and stamps[third] is None
    # The kept entry goes behind the one nobody reviewed; the selected one waits for its write.
    assert [item["entry_id"] for item in offered] == [third, first]
    assert offered[1]["kept_before"] == "freeze until Friday"


def test_a_next_step_goes_through_the_rotation_like_any_work_state_entry(
    setup, monkeypatch
) -> None:
    path, db = setup
    keep, finish = (_add(db, "next_actions", _lesson(text)) for text in ("run the suite", "old step"))
    _open(db)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    kept = continuity._run(
        "thread-1", "review",
        {"entry_id": keep, "verdict": "reaffirm", "reason": "the suite still has to run"}, "cp-1",
    )
    dropped = continuity._run(
        "thread-1", "drop", {"entry_id": finish, "reason": "done"}, "cp-1",
    )

    assert kept == f"Staged entry {keep} verdict reaffirm."
    assert dropped == f"Staged entry {finish} retirement."


def test_a_lesson_is_never_kept_and_a_keep_needs_a_reason(setup, monkeypatch) -> None:
    path, db = setup
    lesson = _add(db, "decisions", {**_lesson("prefer small commits"), "rationale": "r"})
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    db.close()
    continuity = _tool_db(path, monkeypatch)

    def run(**params):
        return continuity._run("thread-1", "review", params, "cp-1")

    assert run(entry_id=lesson, verdict="reaffirm", reason="why not").startswith(
        "Error: a lesson is never kept in continuity")
    assert run(entry_id=fact, verdict="reaffirm").startswith(
        "Error: verdict reaffirm requires reason")
    assert run(entry_id=fact, verdict="already", reason="because", destination="x.md",
               quote="a quote long enough").startswith(
        "Error: reason goes only with verdict reaffirm")
    assert run(entry_id=lesson, verdict="select", placement=_raw(q1="thread")).startswith(
        "Error: a lesson leaves continuity")


def test_the_write_cap_refuses_a_select_when_the_fork_answers(setup, monkeypatch) -> None:
    path, db = setup
    first, second = (_add(db, "facts", _lesson(text)) for text in ("one", "two"))
    _open(db)
    db.close()
    monkeypatch.setattr("infra.placement_marks.OUTSTANDING_CAP", 1)
    continuity = _tool_db(path, monkeypatch)

    def run(entry, **params):
        return continuity._run("thread-1", "review", {"entry_id": entry, **params}, "cp-1")

    written = run(first, verdict="select", placement=_raw())
    refused = run(second, verdict="select", placement=_raw())
    kept = run(second, verdict="reaffirm", reason="still true")

    assert written == f"Staged entry {first} verdict select."
    assert refused.startswith("Error: the write queue is full")
    assert kept == f"Staged entry {second} verdict reaffirm."


def test_at_the_cap_the_review_is_offered_without_the_write_outcome(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block
    from infra.placement_marks import outstanding_count, set_mark

    _, db = setup
    waiting, other = (_add(db, "facts", _lesson(text)) for text in ("waiting", "other"))
    monkeypatch.setattr("infra.placement_marks.OUTSTANDING_CAP", 1)
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=waiting,
             state="reaffirmed", revision=_mark(db, waiting)["revision"], detail=None)
    db.commit()
    _open(db)
    below = review_block("cp-1", "thread-1", 20_000, db=db)
    set_mark(db, thread_id="thread-1", history_epoch=0, entry_id=waiting,
             state="selected", revision=_mark(db, waiting)["revision"], detail="{}")
    db.commit()
    at_cap = review_block("cp-1", "thread-1", 20_000, db=db)

    assert outstanding_count(db) == 1
    # A keep is not a write: it never counts toward the cap.
    assert 'verdict "select": write it to a file' in below
    assert "verdict select is unavailable" not in below
    assert 'verdict "select": write it to a file' not in at_cap
    assert "verdict select is unavailable" in at_cap
    assert [item["entry_id"] for item in _offered(at_cap)] == [other]


def test_every_skip_has_its_own_logged_reason(setup, monkeypatch) -> None:
    from core.placement_review import review_block

    _, db = setup
    _open(db)
    messages, sink = _logs()
    try:
        assert review_block("cp-1", "thread-1", 20_000, db=db) is None
        fact = _add(db, "facts", _lesson("a fact"))
        db.commit()
        db.execute("DELETE FROM checkpoints")
        _open(db)
        assert review_block("cp-1", "thread-1", 1, db=db) is None
        _seed_thread(db, "parent")
        db.execute("UPDATE threads SET spawned_by='parent' WHERE id='thread-1'")
        assert review_block("cp-1", "thread-1", 20_000, db=db) is None
    finally:
        logger.remove(sink)

    reasons = [m.split("reason=")[1].split()[0] for m in messages if "review_skipped" in m]
    assert reasons == ["nothing-due", "no-room", "child-thread"]
    assert fact


def test_a_standing_agent_that_began_as_a_subagent_is_reviewed(setup) -> None:
    """It keeps its spawner when it joins the roster; only a temporary worker is skipped (#5366)."""
    from core.placement_review import review_block

    _, db = setup
    fact = _add(db, "facts", _lesson("a fact"))
    _seed_thread(db, "parent")
    db.execute("UPDATE threads SET spawned_by='parent', agent_enabled=0 WHERE id='thread-1'")
    _open(db)
    assert review_block("cp-1", "thread-1", 20_000, db=db) is None

    db.execute("UPDATE threads SET agent_enabled=1 WHERE id='thread-1'")

    assert [item["entry_id"] for item in _offered(review_block("cp-1", "thread-1", 20_000, db=db))] == [fact]


@pytest.mark.asyncio
async def test_a_window_that_is_not_known_skips_the_review_and_says_so(
    setup, monkeypatch
) -> None:
    from core.placement_review import attach_review

    path, db = setup
    _add(db, "facts", _lesson("a fact"))
    _open(db)
    db.close()
    monkeypatch.setattr("infra.config.DB_PATH", path)
    monkeypatch.setattr("infra.database.DB_PATH", path)
    request = _checkpoint_request(None)  # type: ignore[arg-type]
    messages, sink = _logs()
    try:
        attached = await attach_review(request)
    finally:
        logger.remove(sink)

    assert attached.instruction == request.instruction
    assert any("reason=no-window" in m for m in messages)


# -- the bootloader left out of a warm review -----------------------------------


def _tray(tmp_path) -> Path:
    return tmp_path / ".threads" / "thread-1"


def _bootloader(tmp_path, text: str) -> Path:
    """The thread's bootloader file, as an agent tray holds one."""
    context = _tray(tmp_path) / "context"
    context.mkdir(parents=True, exist_ok=True)
    responsibility = context / "RESPONSIBILITY.md"
    responsibility.write_text(text)
    return responsibility


def _set_model(db, model: str, **fields) -> None:
    assignments = ",".join(f"{name}=?" for name in fields)
    db.execute(
        f"UPDATE threads SET model=?{',' if fields else ''}{assignments} WHERE id='thread-1'",
        (model, *fields.values()),
    )
    db.commit()


def _prepared_dispatch(db_path, *, model: str, harness: str, mode: str = "cold"):
    """A prepared dispatch built by the production collector, versions stamped."""
    from core.dynamic_context_registry import collect_context_sources
    from core.effective_context import build_effective_context_snapshot
    from infra.config import WORKSPACE

    connection = _connect(str(db_path))
    try:
        collection = collect_context_sources(
            thread_id="thread-1", project_id=None, workspace=WORKSPACE,
            db=connection, selected_model=model,
        )
    finally:
        connection.close()
    snapshot = build_effective_context_snapshot(
        thread_id="thread-1", reason="test", scope_facts={}, agent_facts={},
        harness_model_facts={"harness": harness, "model": model},
        cwd=None, source_root=None, sources=collection.sources, history=[],
        current_user_content="hi",
    )
    return SimpleNamespace(
        mode=mode,
        reconstruction=SimpleNamespace(installed=collection.installed, snapshot=snapshot),
    )


def _deliver(
    db_path, monkeypatch, *, model: str = "claude-code/sonnet",
    harness: str = "claude-code", mode: str = "cold",
    turn_id: str = "turn-1", started: str = "2026-01-01T00:00:00+00:00",
) -> str:
    """Record one dispatch through the production persist and manifest recorders."""
    from core.guidance_manifest import ManifestHeader, record_turn_manifest
    from core.installed_context import persist_prepared_installed_context

    monkeypatch.setattr("infra.config.DB_PATH", str(db_path))
    monkeypatch.setattr("infra.database.DB_PATH", str(db_path))
    prepared = _prepared_dispatch(db_path, model=model, harness=harness, mode=mode)
    persist_prepared_installed_context("thread-1", prepared)
    turns = _connect(str(db_path))
    turns.execute(
        "UPDATE active_turns SET status='completed', ended_at=? "
        "WHERE thread_id='thread-1' AND status IN ('running','waiting_retry')",
        (started,),
    )
    turns.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
        "started_at,boot_epoch) VALUES (?,?,0,?,'running',?,'b')",
        (turn_id, "thread-1", model, started),
    )
    turns.commit()
    manifest_id = record_turn_manifest(
        "thread-1", turn_id, prepared, ManifestHeader(harness, model, None, None),
    )
    turns.close()
    assert manifest_id is not None
    return manifest_id


def test_warm_and_unchanged_leaves_the_bootloader_out_and_offers_entries(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    path, db = setup
    _bootloader(path.parent, "# Responsibility\n\nA bootloader rule that stayed.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _deliver(path, monkeypatch)
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A bootloader rule that stayed." not in block
    assert '"bootloader"' not in block
    assert any(
        "placement.review_batch" in m and "bootloader=left-out" in m for m in messages
    )


def test_warm_after_an_edit_keeps_the_bootloader(setup, monkeypatch) -> None:
    """The dispatch is recorded through the production recorders, then the file changes."""
    from core.placement_review import review_block

    path, db = setup
    responsibility = _bootloader(path.parent, "# Responsibility\n\nThe old rule.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _deliver(path, monkeypatch)
    responsibility.write_text("# Responsibility\n\nA rule edited since delivery.\n")
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule edited since delivery." in block
    assert '"bootloader"' in block
    assert any("placement.review_batch" in m and "bootloader=edited" in m for m in messages)


def test_warm_with_no_recorded_delivery_keeps_the_bootloader(setup, monkeypatch) -> None:
    from core.placement_review import review_block

    path, db = setup
    responsibility = _bootloader(path.parent, "# Responsibility\n\nA rule.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule." in block
    assert any(
        "placement.review_batch" in m and "bootloader=no-record" in m for m in messages
    )
    assert responsibility.exists()


def test_cold_keeps_the_bootloader_even_after_a_matching_delivery(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    path, db = setup
    _bootloader(path.parent, "# Responsibility\n\nA rule.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _deliver(path, monkeypatch)
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule." in block
    assert any(
        "placement.review_batch" in m and "bootloader=cold" in m for m in messages
    )


def test_a_live_model_switch_keeps_the_bootloader_until_it_is_sent(
    setup, monkeypatch
) -> None:
    """A same-harness live switch keeps the provider session: the resume sends
    no sources, so its manifest can match the edited file while the session
    still holds the old text. Only the retained boundary proves otherwise."""
    from core.placement_review import review_block

    path, db = setup
    responsibility = _bootloader(
        path.parent, "# Responsibility\n\nThe rule as first sent.\n",
    )
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _set_model(db, "claude-code/sonnet")
    _deliver(path, monkeypatch, model="claude-code/sonnet")
    responsibility.write_text("# Responsibility\n\nThe rule edited after the switch.\n")
    _set_model(
        db, "claude-code/opus",
        execution_epoch=1, runtime_context_epoch=1,
    )
    _deliver(
        path, monkeypatch, model="claude-code/opus", mode="provider_resume",
        turn_id="turn-2", started="2026-01-01T00:01:00+00:00",
    )
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "The rule edited after the switch." in block
    assert '"bootloader"' in block
    assert any(
        "placement.review_batch" in m and "bootloader=edited" in m for m in messages
    )


def test_a_live_model_switch_without_an_edit_still_leaves_the_copy_out(
    setup, monkeypatch
) -> None:
    from core.placement_review import review_block

    path, db = setup
    _bootloader(path.parent, "# Responsibility\n\nA rule that stayed.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _set_model(db, "claude-code/sonnet")
    _deliver(path, monkeypatch, model="claude-code/sonnet")
    _set_model(db, "claude-code/opus", execution_epoch=1, runtime_context_epoch=1)
    _deliver(
        path, monkeypatch, model="claude-code/opus", mode="provider_resume",
        turn_id="turn-2", started="2026-01-01T00:01:00+00:00",
    )
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule that stayed." not in block
    assert '"bootloader"' not in block
    assert any(
        "placement.review_batch" in m and "bootloader=left-out" in m for m in messages
    )


def test_a_boundary_without_retained_sources_keeps_the_bootloader(
    setup, monkeypatch
) -> None:
    """A manifest with no retained sources to compare proves nothing the
    session holds; the copy stays."""
    from core.guidance_manifest import ManifestHeader, record_turn_manifest
    from core.placement_review import review_block

    path, db = setup
    _bootloader(path.parent, "# Responsibility\n\nA rule.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    monkeypatch.setattr("infra.config.DB_PATH", str(path))
    monkeypatch.setattr("infra.database.DB_PATH", str(path))
    prepared = _prepared_dispatch(path, model="claude-code/sonnet", harness="claude-code")
    turns = _connect(str(path))
    turns.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
        "started_at,boot_epoch) VALUES ('turn-1','thread-1',0,'m','running',"
        "'2026-01-01T00:00:00+00:00','b')"
    )
    turns.commit()
    record_turn_manifest(
        "thread-1", "turn-1", prepared,
        ManifestHeader("claude-code", "claude-code/sonnet", None, None),
    )
    turns.close()
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule." in block
    assert '"bootloader"' in block
    assert any(
        "placement.review_batch" in m and "bootloader=no-record" in m for m in messages
    )


def test_a_boundary_newer_than_the_last_send_keeps_the_bootloader(
    setup, monkeypatch
) -> None:
    """A cache warm prepares and retains a dispatch without sending a turn:
    with a fresh disk read the boundary holds a copy the session never saw,
    ahead of the last send, and only the manifest's hash still disagrees."""
    from core.installed_context import persist_prepared_installed_context
    from core.placement_review import review_block

    path, db = setup
    responsibility = _bootloader(path.parent, "# Responsibility\n\nThe old rule.\n")
    fact = _add(db, "facts", _lesson("a fact"))
    _open(db)
    _deliver(path, monkeypatch)
    responsibility.write_text("# Responsibility\n\nA rule edited after delivery.\n")
    _set_model(db, "claude-code/sonnet", execution_epoch=1)
    monkeypatch.setattr("infra.config.DB_PATH", str(path))
    monkeypatch.setattr("infra.database.DB_PATH", str(path))
    prepared = _prepared_dispatch(
        path, model="claude-code/sonnet", harness="claude-code",
    )
    persist_prepared_installed_context("thread-1", prepared)
    messages, sink = _logs()
    try:
        block = review_block("cp-1", "thread-1", 20_000, db=db, warm=True)
    finally:
        logger.remove(sink)

    assert [item["entry_id"] for item in _offered(block)] == [fact]
    assert "A rule edited after delivery." in block
    assert '"bootloader"' in block
    assert any(
        "placement.review_batch" in m and "bootloader=edited" in m for m in messages
    )


@pytest.mark.asyncio
async def test_the_measured_capacity_case_offers_entries_once_warm(
    setup, monkeypatch
) -> None:
    """A 15,900-character bootloader and 25 skills at a 262,144 window.

    Carried as today the fixed text fills the room and nothing is offered; with
    the bootloader left out the entries fill it. The reserve is the production
    one: the real window, output tokens and tool round trip.
    """
    from dataclasses import replace

    from core.placement_review import attach_review

    monkeypatch.setattr("core.placement_answer.history", lambda *_: [])
    path, db = setup
    marker = "Capacity bootloader marker. "
    _bootloader(
        path.parent, marker + "x" * (15_900 - len(marker)),
    )
    for number in range(25):
        name = f"skill-{number:02d}"
        skill = _tray(path.parent) / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when running task {number:02d}"
            f" of the set.\n---\n\n# {name}\n"
        )
    for field, text in (
        ("decisions", "prefer small commits"),
        ("decisions", "gate every merge on checks"),
        ("decisions", "keep logs out of the tree"),
        ("active_constraints", "no force-pushes"),
        ("active_constraints", "one worker per lane"),
        ("facts", "the suite runs in two minutes"),
        ("facts", "the release cadence is weekly"),
        ("facts", "the tray holds the skills"),
        ("blockers", "waiting on the review"),
        ("blockers", "waiting on the credential"),
        ("next_actions", "run the next test"),
        ("next_actions", "file the follow-up"),
    ):
        body = _lesson(f"{text} " + "word " * 40)
        if field == "decisions":
            body = {**body, "rationale": "a reason"}
        _add(db, field, body)
    _open(db)
    _deliver(path, monkeypatch)
    db.close()
    request = _checkpoint_request(262_144)
    messages, sink = _logs()
    try:
        cold = await attach_review(request)
        warm = await attach_review(replace(request, warm_source=object()))
    finally:
        logger.remove(sink)

    # The bootloader carried, as every path other than a proven warm one does.
    assert cold.instruction == request.instruction
    assert any("reason=no-room" in m and "bootloader=" in m for m in messages)
    # Left out, the same checkpoint offers its entries.
    assert marker not in warm.instruction
    assert '"bootloader"' not in warm.instruction
    offered = _offered(warm.instruction[len(request.instruction):])
    assert len(offered) == 12
