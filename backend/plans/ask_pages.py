"""Cut what a lead reads before it places asks into pages its tool view never shortens.

A reading is a list of blocks: the priorities files that rank the lead's work, then the asks it
places, oldest first. Pages are cut as they are read, not ahead of time, and a page's start is
stored as a mark: the block it begins at, that block's version, and how far into its text. So a
move never shifts a page, an ask that leaves is skipped, one that arrives joins the end, and one
whose text changed halfway is shown again from its start.

Pure functions: nothing here reads the database, a file or the clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.token_estimation import _estimate_tokens
from prompts import ask_review as text

#: A tool result longer than 4,096 of these tokens reaches the model as a cut preview
#: (``core.tool_result_projection``); the difference is room for the reference line added to it.
PAGE_TOKENS = 4_000

#: A block's section, first in its order. ``LATE`` holds asks an earlier page couldn't show.
FILES, ASKS, NOTES, LATE = "0", "1", "2", "3"
_FRAME = "\n".join((
    text.PAGE_TODAY.format(today="2026-12-30"), text.PAGE_ASKS.format(page=9999, of=9999),
    max(text.PAGE_NEXT_REVIEW, text.PAGE_NEXT_ARRIVALS, key=len).format(page=9999),
))


@dataclass(frozen=True)
class Block:
    """One priorities file, one ask, or one line about asks. ``order`` sorts it and stays the same across moves."""

    order: tuple[str, ...]
    version: str
    head: str
    body: str


@dataclass(frozen=True)
class Page:
    """One page's own lines, whether they are asks, and the mark the next page starts at (None: no more)."""

    lines: str
    asks: bool
    after: list[Any] | None
    of: int  # how many pages the reading has, as it stands now


def cut(blocks: list[Block], marks: list[list[Any]], number: int) -> Page:
    """Page ``number`` of a reading; ``marks`` holds where page 2 and each later page begin."""
    index, start = (0, 0) if number == 1 else _find(blocks, marks[number - 2])
    asks = index >= len(blocks) or blocks[index].order[0] != FILES
    pieces, index, start = _fill(blocks, index, start)
    after = _mark(blocks[index], start) if index < len(blocks) else None
    of = number
    while index < len(blocks):
        _, index, start = _fill(blocks, index, start)
        of += 1
    return Page("\n".join(pieces) or text.PAGE_EMPTY, asks, after, of)


def _mark(block: Block, start: int) -> list[Any]:
    return [list(block.order), block.version, start]


def _find(blocks: list[Block], mark: list[Any]) -> tuple[int, int]:
    """The block a mark names, or the next one if it has gone; from its start if its text changed."""
    order, version, start = tuple(mark[0]), mark[1], mark[2]
    for index, block in enumerate(blocks):
        if block.order >= order:
            same = block.order == order and block.version == version
            return index, start if same else 0
    return len(blocks), 0


def _fill(blocks: list[Block], index: int, start: int) -> tuple[list[str], int, int]:
    """Whole blocks while they fit, files never beside asks; one too long for a page of its own is split."""
    pieces: list[str] = []
    files = index < len(blocks) and blocks[index].order[0] == FILES
    while index < len(blocks) and (blocks[index].order[0] == FILES) == files:
        block, row = blocks[index], len(pieces) + 1
        whole = _piece(block, row, start, len(block.body))
        if _fits([*pieces, whole]):
            pieces.append(whole)
            index, start = index + 1, 0
            continue
        if not pieces:
            end = _split(block, start)
            return [_piece(block, row, start, end)], index, end
        break
    return pieces, index, start


def _piece(block: Block, row: int, start: int, end: int) -> str:
    """One block, or a part of one, as the lead reads it."""
    part, goes_on = block.body[start:end], end < len(block.body)
    if block.order[0] == FILES:
        return f"{block.head}{text.PAGE_CONTINUED if start else ''}:\n{part.strip(chr(10))}"
    if block.order[0] == NOTES:
        return f"{block.head}{text.PAGE_CONTINUED if start else ''}: {part.strip()}"
    if not block.body:
        return f"{row}. {block.head}, {text.PAGE_NO_TEXT}"
    return (f"{row}. {block.head}, text{text.PAGE_CONTINUED if start else ''}: \"{part.strip()}\""
            + (text.PAGE_GOES_ON if goes_on else ""))


def _split(block: Block, start: int) -> int:
    """How far into the block's text one page reaches, at a line or word end when one is near."""
    low, high = start + 1, len(block.body)
    while low < high:
        middle = (low + high + 1) // 2
        if _fits([_piece(block, 1, start, middle)]):
            low = middle
        else:
            high = middle - 1
    for edge in ("\n", " "):
        at = block.body.rfind(edge, start, low)
        if at > start + (low - start) // 2:
            return at + 1
    return low


def _fits(pieces: list[str]) -> bool:
    return _estimate_tokens("\n".join((_FRAME, *pieces))) <= PAGE_TOKENS
