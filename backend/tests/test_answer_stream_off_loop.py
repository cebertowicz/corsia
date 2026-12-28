"""A streamed reply reads the Focus setting off the event loop, and a reset during that read is safe."""

import asyncio
import threading

import pytest

from infra.chat_comment_answers import VisibleAnswerStream

HANG_GUARD = 30


@pytest.fixture
def blocked_focus_read(monkeypatch):
    """Focus is off, and reading it blocks until the test releases it."""
    entered, release = threading.Event(), threading.Event()

    def read(db=None):
        entered.set()
        assert release.wait(HANG_GUARD), "the read was never released"
        return False

    monkeypatch.setattr("infra.chat_comment_answers.focus_mode_on", read)
    yield entered, release
    release.set()


async def _until(event: threading.Event) -> None:
    async with asyncio.timeout(HANG_GUARD):
        while not event.is_set():
            await asyncio.sleep(0)


def test_other_work_runs_while_the_focus_setting_is_read(isolated_db, blocked_focus_read):
    entered, release = blocked_focus_read

    async def run():
        reply = asyncio.create_task(VisibleAnswerStream().feed("Hello"))
        await _until(entered)
        assert not reply.done()  # Reached only because the loop is free during the read.
        release.set()
        assert await reply == "Hello"

    asyncio.run(run())


def test_text_from_a_stopped_turn_stays_out_of_the_next_one(isolated_db, blocked_focus_read):
    entered, release = blocked_focus_read

    async def run():
        stream = VisibleAnswerStream()
        late = asyncio.create_task(stream.feed("Old turn\n\n[c1.1"))
        await _until(entered)
        stream.reset()
        release.set()
        assert await late == "Old turn"
        assert await stream.feed("New turn") == "New turn"

    asyncio.run(run())


def test_the_setting_is_read_once_for_each_step(isolated_db, monkeypatch):
    reads = []
    monkeypatch.setattr("infra.chat_comment_answers.focus_mode_on", lambda db=None: reads.append(1) is None)

    async def run():
        stream = VisibleAnswerStream()
        assert [await stream.feed(text) for text in ("a ", "\n\n[c1.1] b")] == ["a ", "\n\n[c1.1] b"]
        assert len(reads) == 1
        stream.reset()
        await stream.feed("c")
        assert len(reads) == 2

    asyncio.run(run())
