"""The bounded, newest-first read of one server's log files, and the answer built from it."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from infra.otel_logs import store as log_store
from llm.providers.omlx_server_log.fields import Known
from llm.providers.omlx_server_log.shapes import rebuild

CHUNK_BYTES = 256 * 1024
LEVELS = ("INFO", "WARNING", "ERROR", "CRITICAL")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SKIP_MARGIN_US = 5_000_000
_ZONE_MARGIN_US = 2 * 86_400_000_000  # more than any change of time zone
_FILE_NAME = re.compile(r"server\.log\.[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HEADER = re.compile(
    rb"([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}),([0-9]{3})"
    rb" - ([A-Za-z0-9_.]{1,100}) - ([A-Za-z0-9 ]{1,20}) - \[[^\]]{0,200}\] - "
)

# --- the files ------------------------------------------------------------------


def _stamp(us: int) -> str:
    moment = _EPOCH + timedelta(microseconds=us)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _microseconds(moment: datetime) -> int:
    return (moment - _EPOCH) // timedelta(microseconds=1)


class _Clock:
    """One file's local, zoneless times as UTC; none for a time after its last write."""

    def __init__(self, fd: int) -> None:
        self._last: tuple[bytes, int] = (b"", 0)
        self._latest = os.fstat(fd).st_mtime_ns // 1000 + _ZONE_MARGIN_US

    def __call__(self, header: re.Match[bytes]) -> int | None:
        second = header.group(1)
        if second != self._last[0]:
            try:
                local = datetime.fromisoformat(second.decode("ascii"))
                self._last = (second, _microseconds(local.astimezone(timezone.utc)))
            except (ValueError, OverflowError, OSError):
                return None
        us = self._last[1] + int(header.group(2)) * 1000
        return us if us <= self._latest else None


def _open_logs(folder: Path) -> tuple[list[int], list[str]]:
    """Open file descriptors, newest first, and the names that are there but can't be read.

    ``server.log`` is opened before the folder is listed, so a file that rotates in
    between is still held, and is recognised under its new name by its inode.
    """
    files: list[int] = []
    unopened: list[str] = []
    seen: set[tuple[int, int]] = set()

    def add(name: str) -> None:
        try:
            fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return
        except OSError:
            unopened.append(name)
            return
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            unopened.append(name)
        elif (info.st_dev, info.st_ino) not in seen:
            seen.add((info.st_dev, info.st_ino))
            files.append(fd)
            return
        os.close(fd)

    add("server.log")
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        names = []
    except OSError:
        names = []
        unopened.append("the log folder")
    for name in sorted((n for n in names if _FILE_NAME.fullmatch(n)), reverse=True):
        add(name)
    return files, unopened


def _first_header(fd: int, offset: int, clock: _Clock) -> tuple[int, int] | None:
    """``(line start, time)`` of the first header line starting after ``offset``, or at 0."""
    block = os.pread(fd, CHUNK_BYTES, offset)
    at = 0 if offset == 0 else block.find(b"\n") + 1
    while 0 <= at < len(block) and (offset == 0 or at > 0):
        header = _HEADER.match(block, at)
        if header and (us := clock(header)) is not None:
            return offset + at, us
        at = block.find(b"\n", at) + 1
        if at == 0:
            break
    return None


def _end_before(fd: int, size: int, until_us: int, clock: _Clock) -> int:
    """An offset at or after every line older than ``until_us``, so later ones need no read."""
    low, high, end = 0, size, size
    while high - low > CHUNK_BYTES:
        middle = (low + high) // 2
        found = _first_header(fd, middle, clock)
        after = _first_header(fd, found[0], clock) if found else None  # one time can be a stray
        if found and after and min(found[1], after[1]) >= until_us + _SKIP_MARGIN_US:
            high, end = middle, found[0]
        else:
            low = middle
    return end


def _lines_backwards(fd: int, end: int) -> Iterator[tuple[bytes, bool, int]]:
    """``(line, too_long, position)`` from ``end`` to the start; a too-long line gives only its head.

    ``position`` is how far back the file has been read: everything before it is still to come.
    Holds one chunk and at most one line of up to a chunk. A last line with no
    newline is still being written and is not yielded.
    """
    if end <= 0:
        return
    lines = _split_backwards(fd, end)
    if os.pread(fd, 1, end - 1) != b"\n":
        next(lines, None)  # the text after the last newline
    yield from lines


def _split_backwards(fd: int, end: int) -> Iterator[tuple[bytes, bool, int]]:
    position, carry, head, dropping = end, b"", b"", False
    while position > 0:
        take = min(CHUNK_BYTES, position)
        position -= take
        parts = os.pread(fd, take, position).split(b"\n")
        if dropping:
            if len(parts) == 1:
                head = (parts[0][:256] + head)[:256]
                continue
            yield (parts.pop()[:256] + head)[:256], True, position
            dropping = False
        else:
            parts[-1] += carry
        for index in range(len(parts) - 1, 0, -1):
            line = parts[index]
            too_long = len(line) > CHUNK_BYTES
            yield line[:256] if too_long else line, too_long, position
        carry = parts[0]
        if len(carry) > CHUNK_BYTES:
            head, carry, dropping = carry[:256], b"", True
    yield head if dropping else carry, dropping, 0


# --- the read -------------------------------------------------------------------


@dataclass
class _Moment:
    """Everything read at one millisecond, kept or dropped together."""

    us: int
    records: list[dict] = field(default_factory=list)
    hidden_known: int = 0
    shown_known: int = 0
    left_out: dict[str, int] = field(default_factory=dict)

    def leave_out(self, level: str, count: int = 1) -> None:
        self.left_out[level] = self.left_out.get(level, 0) + count


@dataclass(frozen=True)
class LogQuery:
    since: datetime
    until: datetime
    min_level: str
    limit: int
    logger: str | None = None
    contains: str | None = None


class _Read:
    def __init__(self, query: LogQuery, known: Known) -> None:
        self.query, self.known = query, known
        self.since_us, self.until_us = _microseconds(query.since), _microseconds(query.until)
        self.floor = LEVELS.index(query.min_level)
        self.needle = query.contains.lower() if query.contains else None
        self.records: list[dict] = []
        self.hidden_known = self.shown_known = 0
        self.left_out: dict[str, int] = {}
        self.moment: _Moment | None = None
        self.reached: int | None = None  # the oldest millisecond read completely
        self.timed_out = False
        self.headerless = 0  # lines with no header, waiting for the header above them

    def close_moment(self) -> None:
        moment, self.moment = self.moment, None
        if moment is None:
            return
        self.reached = moment.us
        self.hidden_known += moment.hidden_known
        self.shown_known += moment.shown_known
        for level, count in moment.left_out.items():
            self.left_out[level] = self.left_out.get(level, 0) + count
        # One past the limit tells that there are more; older moments are only counted.
        if len(self.records) <= self.query.limit:
            self.records.extend(moment.records)

    def take(self, line: bytes, too_long: bool, us: int, header: re.Match[bytes]) -> None:
        if self.moment is None or self.moment.us != us:
            self.close_moment()
            self.moment = _Moment(us)
        moment = self.moment
        if self.headerless:
            moment.leave_out("other", self.headerless)
            self.headerless = 0
        level = header.group(4).decode("ascii")
        level = level if level in LEVELS else "other"
        logger = header.group(3).decode("ascii")
        text = None
        if not too_long and level != "other":
            text = rebuild(logger, line[header.end():].decode("utf-8", "replace"), self.known)
        if text is None:
            moment.leave_out(level)
        elif LEVELS.index(level) < self.floor:
            moment.hidden_known += 1
        else:
            moment.shown_known += 1
            if ((not self.query.logger or logger.startswith(self.query.logger))
                    and (not self.needle or self.needle in text.lower())
                    and len(moment.records) <= self.query.limit):
                moment.records.append(
                    {"time": _stamp(us), "level": level, "logger": logger, "message": text})

    def run(self, files: list[int], deadline: float) -> None:
        for fd in files:
            clock, info = _Clock(fd), os.fstat(fd)
            if info.st_mtime_ns // 1000 + 1_000_000 < self.since_us:
                continue  # last written before the window
            first = _first_header(fd, 0, clock)
            if first and first[1] >= self.until_us + _SKIP_MARGIN_US:
                continue  # started after the window
            end = _end_before(fd, info.st_size, self.until_us, clock)
            older = 0  # bytes of consecutive lines older than the window
            for line, too_long, position in _lines_backwards(fd, end):
                # Until one time is read whole there is no `until` to go on from, so keep going.
                if self.reached is not None and time.monotonic() > deadline:
                    self.timed_out = True
                    self.moment = None  # perhaps read in part: the next call takes it whole
                    return
                header = _HEADER.match(line)
                us = clock(header) if header else None
                if header is None or us is None:
                    if too_long or line:
                        self.headerless += 1
                    continue
                if us < self.since_us:
                    self.headerless = 0
                    # Times can be out of order. A whole chunk of old ones is the past, unless
                    # lines of this window are found further back.
                    older += len(line) + 1
                    if older > CHUNK_BYTES and position > CHUNK_BYTES:
                        if _end_before(fd, position, self.since_us, clock) == position:
                            break
                        older = 0
                    continue
                older = 0
                if us >= self.until_us:
                    self.headerless = 0
                    continue
                self.take(line, too_long, us, header)
        self.close_moment()
        if self.headerless:
            self.left_out["other"] = self.left_out.get("other", 0) + self.headerless


def _oldest_kept(files: list[int]) -> int | None:
    for fd in reversed(files):
        if found := _first_header(fd, 0, _Clock(fd)):
            return found[1]
    return None


def _clock_went_back(start_us: int, end_us: int) -> int | None:
    """When the clock went back near the span: zoneless times can't tell the repeated hour."""
    def offset(second: int) -> timedelta:
        return datetime.fromtimestamp(second, timezone.utc).astimezone().utcoffset() or timedelta()

    low, high = start_us // 1_000_000 - 3600, end_us // 1_000_000 + 3600
    if high <= low or offset(high) >= (before := offset(low)):
        return None
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (low, middle) if offset(middle) < before else (middle, high)
    return high * 1_000_000


def _cut(records: list[dict], keep: int) -> list[dict]:
    """The newest ``keep`` records, ending between two times so ``until`` can page on."""
    if len(records) <= keep:
        return records
    end = keep
    while end and records[end - 1]["time"] == records[keep]["time"]:
        end -= 1
    return records[:end or keep]


def _notes(read: _Read, shown: list[dict], cut: bool, size_cut: bool, oldest: int | None,
           unopened: list[str]) -> str:
    query, notes = read.query, []
    if unopened:
        notes.append("These are there but couldn't be opened, so their lines aren't here: "
                     f"{', '.join(unopened)}.")
    if cut:
        until = shown[-1]["time"] if shown else _stamp(read.until_us)
        notes.append(
            f"Showing {len(shown)} newest matching records"
            + (" (cut to stay under 16 KiB)" if size_cut else "")
            + f". For older ones call again with until={until}, or narrow the "
            "filters (min_level, logger, contains).")
        if read.timed_out:
            notes.append("Counts cover only the part of this window that was read.")
    elif read.timed_out and read.reached is not None:
        until = _stamp(read.reached)
        notes.append(
            f"The read ran out of time at {until}, so older lines weren't looked at. "
            f"Call again with until={until}.")
    if not shown:
        if read.shown_known:
            notes.append(
                f"{read.shown_known} lines at this level are in this window, but none match "
                "contains or logger. Call again without them to see the lines.")
        elif read.hidden_known:
            notes.append(
                f"No matching lines at {query.min_level} or above, but {read.hidden_known} "
                "lower-level lines are in this window; call again with min_level=INFO to see them.")
        elif left := sum(read.left_out.values()):
            notes.append(
                f"{left} lines in this window are of a kind this tool doesn't show. "
                "That is not the same as nothing happening.")
    if oldest is not None and read.since_us < oldest and not unopened:
        notes.append(f"This server's log starts at {_stamp(oldest)}; nothing older is kept.")
    if oldest is not None and (back := _clock_went_back(
            max(read.since_us, oldest), min(read.until_us, int(time.time() * 1_000_000)))):
        notes.append(
            f"This computer's clock went back at {_stamp(back)}: lines written just after that "
            "show a time that is too early, and lines near it can be missing.")
    return " ".join(notes)


def read_server_log(
    folder: Path, query: LogQuery, known: Known, *, started_with: dict | None,
    window: list[str], max_bytes: int,
) -> str:
    """The answer for one server: blocking file reads, so call it off the event loop."""
    deadline = time.monotonic() + log_store.READ_DEADLINE_SECONDS
    read = _Read(query, known)
    files, unopened = _open_logs(folder)
    try:
        read.run(files, deadline)
        oldest = _oldest_kept(files)
    finally:
        for fd in files:
            os.close(fd)
    records = sorted(read.records, key=lambda r: r["time"], reverse=True)
    more = len(records) > query.limit
    keep, size_cut = min(len(records), query.limit), False
    while True:
        shown = _cut(records, keep)
        result: dict[str, Any] = {
            "window": window,
            "records": shown,
            "more_matching": more,
            "truncated_for_size": size_cut,
            "below_min_level": read.hidden_known,
            "left_out": read.left_out,
            "started_with": started_with or "not recorded",
        }
        note = (_notes(read, shown, more or size_cut, size_cut, oldest, unopened)
                if files or unopened else "this server has not written a log yet")
        if note:
            result["note"] = note
        answer = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(answer.encode("utf-8", "replace")) <= max_bytes or not shown:
            return answer
        keep, size_cut = len(shown) - 1, True
