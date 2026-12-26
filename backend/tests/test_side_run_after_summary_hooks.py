"""Each harness tells a refused side run's page about the summary and the settled step after it, at a moment when the
chat has a copy that fits.

The settle hooks, the install, the swap and the side run's own copy and size test are real, on the chats of
``test_side_run_copy_after_summary``; that file says what the provider is stood in for. The start itself is only
counted here: what it checks and does is in ``test_side_run_after_summary``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core import side_run_after_summary as after_summary
from core.fork_last_send import NoColdStart
from core.turn_core import TurnIdentity
from test_side_run_copy_after_summary import (  # noqa: F401 - ``cc_forks`` and ``codex_forks`` are fixtures
    DISCOVERED_MODELS, NEW_CODEX, NEXT_REPLY, THREAD, WINDOW, _add_rows, _append, _call_row, _cc_call, _cc_full_chat,
    _cc_written_user, _codex_full_chat, _codex_step, _launch, _native_full_chat, _result_row, cc_forks, codex_forks,
)

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login
TURN = TurnIdentity("turn-current", 0)
FULL = "warm_fork_over_window"


@pytest.fixture
def page(monkeypatch):
    """A page whose side run was refused for size in this turn; ``started`` has each start it was given."""
    started: list[str] = []
    monkeypatch.setattr(after_summary, "_start_again", lambda _page, fork_id: started.append(fork_id) or True)
    after_summary._pages.clear()
    after_summary.refused("refused-run", FULL, ("page-task", THREAD, TURN.turn_id))
    (waiting,) = after_summary._pages.values()

    async def starts() -> int:
        """The starts so far, once any under way has been made."""
        while waiting.fork_id is not None and waiting.fork_id not in started:
            await asyncio.sleep(0)
        return len(started)

    yield SimpleNamespace(waiting=waiting, started=started, starts=starts)
    after_summary._pages.clear()


def _result(row: str, call: str, step: str):
    from core._tool_result_delivery_support import ToolExecutionResult
    from subagents.harness_tool_bridge import ToolBridgeResult

    text = f"RESULT_OF_{call}"
    return ToolBridgeResult(text, ToolExecutionResult(
        message_id=row, assistant_step_id=step, invocation_id=call, provider_tool_call_id=call, name="test",
        content=text, content_sha256="", content_byte_count=len(text), is_error=False), TURN)


def _owes(live, step: str, *calls: str) -> None:
    """The live turn is waiting for these calls' results."""
    live.tool_step_ids.update(dict.fromkeys(calls, step))
    live.tool_names.update(dict.fromkeys(calls, "test"))
    live.tools_settled.clear()


@pytest.mark.asyncio
async def test_claude_code_starts_it_when_every_result_of_the_step_after_the_summary_is_in(
    isolated_db, monkeypatch, tmp_path, cc_forks, page,  # noqa: F811
):
    from core.fork_cc_context import CCForkContext
    from subagents.cc_runtime_state import _LIVE
    from subagents.cc_stream import CCStreamSession
    from subagents.harness_tool_bridge import settle_cc_tool_result

    async def counted(*_args):  # Claude's report of the reply's size, which its process would send
        return None

    monkeypatch.setattr(CCStreamSession, "record_tool_reply", counted)
    async with _cc_full_chat(monkeypatch, tmp_path, cc_forks) as chat:
        async def settle_the_full_step(old):
            old.session.tool_context = CCForkContext(chat.target, WINDOW + 20)
            _owes(old, "a9", "current-call")
            assert await settle_cc_tool_result(old, THREAD, _result("r10", "current-call", "a9"), TURN)

        file, resumed = await chat.summarize(settle_the_full_step)
        assert await page.starts() == 0 and page.waiting.tries == after_summary.TRIES

        live, session = _LIVE.get(THREAD), file.stem
        _append(file, _cc_written_user("claude-assigned", resumed), _cc_call(session, "msg-pair", "pair-1"),
                _cc_call(session, "msg-pair", "pair-2"))
        _add_rows(_call_row("a11", "pair-1", "msg-pair"), _call_row("a12", "pair-2", "msg-pair"),
                  _result_row("r13", "pair-1", "a11"))
        _owes(live, "a11", "pair-1")
        _owes(live, "a12", "pair-2")
        assert not await settle_cc_tool_result(live, THREAD, _result("r13", "pair-1", "a11"), TURN)
        assert await page.starts() == 0  # one result is still missing
        _add_rows(_result_row("r14", "pair-2", "a12"))
        assert not await settle_cc_tool_result(live, THREAD, _result("r14", "pair-2", "a12"), TURN)
        assert await page.starts() == 1
        await _launch(chat.target)  # what that start finds: a copy that fits
        assert b"FOLDED_HISTORY" not in cc_forks.copies[-1]


async def _codex_settle(live, row: str, call: str, step: str, tokens: int) -> None:
    from subagents.codex_tool_requests import ToolRequests
    from subagents.harness_tool_bridge import settle_codex_tool_result

    session = live.session
    session.corsia_thread_id = THREAD
    if session._tool_requests is None:  # the chat's fixture gives its sessions no tools
        session._tool_requests = ToolRequests(session)
    session._tool_requests.measure_tool_reply = lambda _reply, _target: tokens  # Codex's receipt and the reply's size
    _owes(live, step, call)
    await settle_codex_tool_result(session, _result(row, call, step), {})


@pytest.mark.asyncio
@pytest.mark.parametrize("summary_from", ["settled_step", "codex_compacting"])
async def test_codex_starts_it_at_the_step_after_the_summary_and_once_more_if_that_step_had_no_copy(
    isolated_db, monkeypatch, tmp_path, codex_forks, page, summary_from,  # noqa: F811
):
    from subagents.codex_compaction_retire import retire_compacting_handle
    from subagents.codex_runtime_state import _LIVE

    async with _codex_full_chat(monkeypatch, tmp_path) as chat:
        async def boundary(old):
            if summary_from == "settled_step":
                await _codex_settle(old, "r10", "current-call", "a9", WINDOW + 20)
            else:
                await retire_compacting_handle(THREAD, old, old.session)

        file, first_send = await chat.summarize(boundary)
        opening, live = file.read_bytes(), _LIVE.get(THREAD)
        assert await page.starts() == 0 and page.waiting.tries == after_summary.TRIES

        step = _codex_step(NEW_CODEX, "next-call", used=first_send, total=WINDOW + first_send)
        _append(file, *step[:2])
        _add_rows(_call_row("a11", "next-call"), _result_row("r12", "next-call", "a11"))
        await _codex_settle(live, "r12", "next-call", "a11", first_send)
        assert await page.starts() == 1
        await _launch(chat.target)  # what that start finds: a copy that fits
        assert codex_forks == [opening]

        # A start slow enough to land after the step's receipt finds no copy, and is owed the next step.
        _append(file, *step[2:])
        with pytest.raises(NoColdStart) as none_yet:
            await _launch(chat.target)
        after_summary.refused(page.started[0], none_yet.value.case, None)
        after_summary.forget(page.started[0])
        through_next = file.read_bytes()
        later = _codex_step(NEW_CODEX, "later-call", used=first_send + 50, total=WINDOW + 2 * first_send)
        _append(file, NEXT_REPLY, *later[:2])
        _add_rows(_call_row("a13", "later-call"), _result_row("r14", "later-call", "a13"))
        await _codex_settle(live, "r14", "later-call", "a13", first_send + 50)
        assert await page.starts() == 2
        await _launch(chat.target)
        assert codex_forks == [opening, through_next]


@pytest.mark.asyncio
async def test_native_starts_it_when_the_step_after_the_summary_has_settled(isolated_db, monkeypatch, tmp_path, page):
    from core import fork_last_send
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_types import ProviderForkRequest

    seen = {}

    async def look(target, moment: str) -> None:
        seen[moment] = await page.starts(), page.waiting.tries
        if moment == "send_2":
            await fork_last_send.fork_request(ProviderForkRequest(  # what that start finds: a copy that fits
                fork_id="side-run", thread_id=THREAD, target=target, instruction="Answer.", reasoning_effort=None,
                working_dir=str(tmp_path)), COMMENT_SIDE_RUN_KIND)

    await _native_full_chat(monkeypatch, tmp_path, look)
    left = after_summary.TRIES
    assert seen == {"full": (0, 0), "send_1": (0, left), "during_next-call": (0, left), "send_2": (1, left - 1),
                    "during_pair-1": (1, left - 1), "during_pair-2": (1, left - 1), "send_3": (1, left - 1)}
