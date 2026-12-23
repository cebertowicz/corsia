"""A checkpoint fork short of room sends the part of its review batch that fits.

The batch is sized for a fork launched at the soft-pressure point. One launched a
little past it has less room, and must lose entries, not the whole review.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from loguru import logger

from core.fork_types import FORK_TOOL_ROUND_TRIP_TOKENS
from core.placement_review import _offer_tokens
from test_checkpoint_warm_fork_unusable import _warm_request
from tests.test_checkpoint_placement import _add, _lesson, _review_setup
from tests.test_rotating_review import _logs, _offered, _open, _stamp

WINDOW = 262_144


@pytest.fixture
def due(tmp_path, monkeypatch):
    """Open a checkpoint with one due fact per given text, oldest first; return their ids."""
    path, db, *_ = _review_setup(tmp_path, monkeypatch)
    db.execute("DELETE FROM checkpoints")
    db.execute("DELETE FROM continuity_entries")
    db.commit()
    monkeypatch.setattr("infra.config.DB_PATH", path)
    monkeypatch.setattr("infra.database.DB_PATH", path)

    def open_with(texts: list[str]) -> list[int]:
        ids = [_add(db, "facts", _lesson(text)) for text in texts]
        for day, entry in enumerate(ids, start=1):
            _stamp(db, entry, f"2025-01-{day:02d}T00:00:00+00:00")
        _open(db)
        db.close()
        return ids

    return open_with


async def _attached():
    """The checkpoint's request with its review, for a window of ``WINDOW`` tokens."""
    from core.placement_review import attach_review

    request = _warm_request("claude-code")
    return await attach_review(replace(
        request, fork_id="cp-1", instruction="Summarize.",
        target=replace(request.target, context_window=WINDOW),
    ))


async def _sent(monkeypatch, request, short_by: int) -> tuple[list[int], list[str]]:
    """The entry ids a fork sends when the whole review is ``short_by`` tokens too long, and its logs."""
    from core import fork_cc_cold as cold
    from core.token_estimation import measure_request

    whole = measure_request(
        {"messages": [{"role": "user", "content": request.instruction}]}, target=request.target,
    ).tokens
    reserve = request.max_output_tokens + FORK_TOOL_ROUND_TRIP_TOKENS

    async def loaded_context(*_args):
        return WINDOW - reserve - whole + short_by, WINDOW

    monkeypatch.setattr(cold, "_loaded_context", loaded_context)
    messages, sink = _logs()
    try:
        payload = await cold.prepare_warm_payload(None, request, asyncio.Event(), 0.0)
    finally:
        logger.remove(sink)
    assert payload is not None
    content = json.loads(payload)["message"]["content"]
    text = content if isinstance(content, str) else content[0]["text"]
    ids = [entry["entry_id"] for entry in _offered(text)] if "Entries:\n" in text else []
    return ids, messages


@pytest.mark.asyncio
async def test_a_fork_past_the_launch_point_keeps_the_entries_that_waited_longest(
    due, monkeypatch
) -> None:
    ids = due([f"fact {n} " + "word " * 300 for n in range(6)])
    request = await _attached()
    entry = _offer_tokens(_offered(request.instruction)[0])

    whole, quiet = await _sent(monkeypatch, request, 0)
    assert whole == ids
    assert not any("placement.review_" in line for line in quiet)

    for lost in range(1, len(ids)):
        # Half an entry short of keeping one more.
        sent, messages = await _sent(monkeypatch, request, lost * entry - entry // 2)
        assert sent == ids[:-lost]
        assert any(
            "placement.review_shortened" in line and f"entries={len(sent)} of=6" in line
            for line in messages
        )
        assert not any("reason=no-room-at-fork" in line for line in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [0, 1])
async def test_an_entry_too_long_for_the_fork_does_not_hold_back_the_ones_behind_it(
    due, monkeypatch, place
) -> None:
    texts = [f"small {n} " + "word " * 100 for n in range(5)]
    texts.insert(place, "large " + "word " * 780)
    ids = due(texts)
    request = await _attached()
    offered = _offered(request.instruction)
    large, small = _offer_tokens(offered[place]), _offer_tokens(offered[-1])
    # Room for this many of the small entries together, and never for the large one.
    for room in (4, 3, 1):
        short_by = large + (5 - room) * small - small // 2
        sent, _ = await _sent(monkeypatch, request, short_by)
        assert sent == [entry for entry in ids if entry != ids[place]][:room]

    whole, _ = await _sent(monkeypatch, request, 0)
    assert whole == ids
