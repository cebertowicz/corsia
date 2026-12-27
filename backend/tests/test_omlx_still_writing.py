"""#5130: a local model writing a long file keeps its call; a stuck one is still cut.

oMLX holds a tool call back until it is complete and sends empty chunks meanwhile.
The fake oMLX here is a real loopback server, so the request id header, the admin
sign-in and the activity page all cross the wire, through the real litellm stream.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from loguru import logger

IDLE_S = 0.3
BEAT_S = IDLE_S / 10
SILENT_S = IDLE_S * 4  # how long the tool call takes to write
BOUND_S = 20.0  # a test must fail by timing out here, never hang the suite
REQUEST_ID = "11111111-2222-3333-4444-555555555555"
MODEL = "openai/m"


def _chunk(delta: dict, finish: str | None = None) -> bytes:
    body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return f"data: {json.dumps(body)}\n\n".encode()


def _activity(**rows) -> dict:
    """oMLX 0.8.9's answer, beside another model that has a request of its own."""
    other = {"id": "other", "waiting": [], "prefilling": [],
             "generating": [{"request_id": "someone-else", "last_activity_age_seconds": 0.0, "generated_tokens": 5}]}
    mine = {"id": "m", "waiting": [], "prefilling": [], "generating": [], **rows}
    return {"active_models": {"models": [other, mine]}}


def _writing(age: float) -> dict:
    return _activity(generating=[
        {"request_id": REQUEST_ID, "last_activity_age_seconds": age, "generated_tokens": 1200}])


class _Omlx:
    """Says something, goes silent for as long as the tool call takes, then sends it whole."""

    def __init__(self, answer, *, header: bool = True, sign_in: int = 200) -> None:
        self.answer, self.header, self.sign_in = answer, header, sign_in
        self.asked = 0
        self.on_call = lambda: None
        self.client_left = asyncio.Event()

    async def chat(self, request: web.Request) -> web.StreamResponse:
        await request.json()
        self.on_call()
        headers = {"Content-Type": "text/event-stream"}
        if self.header:
            headers["X-oMLX-Request-ID"] = REQUEST_ID
        response = web.StreamResponse(headers=headers)
        await response.prepare(request)
        try:
            await response.write(_chunk({"role": "assistant", "content": "Writing it now."}))
            for _ in range(round(SILENT_S / BEAT_S)):
                await asyncio.sleep(BEAT_S)
                await response.write(_chunk({"content": ""}))
            await response.write(_chunk({"tool_calls": [{
                "index": 0, "id": "t1", "type": "function",
                "function": {"name": "write_file", "arguments": '{"path": "a"}'}}]}))
            await response.write(_chunk({}, "tool_calls"))
            await response.write(b"data: [DONE]\n\n")
        except (ConnectionError, asyncio.CancelledError):
            self.client_left.set()
            raise
        return response

    async def login(self, _request: web.Request) -> web.Response:
        response = web.json_response({}, status=self.sign_in)
        response.set_cookie("omlx_admin_session", "signed-in")
        return response

    async def activity(self, _request: web.Request) -> web.Response:
        self.asked += 1
        answer = self.answer(self.asked) if callable(self.answer) else self.answer
        if isinstance(answer, int):
            return web.Response(status=answer)
        return web.json_response(answer)


@pytest.fixture
def said():
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.fixture
def call(monkeypatch):
    """Run one streamed call to the fake server through the production retry ladder."""
    import llm.base as llm_base
    import llm.router  # noqa: F401  # imported on the first call; keep that out of the timing
    from infra import constants
    from llm.providers import omlx_endpoints

    monkeypatch.setattr(constants, "LLM_STREAM_IDLE_TIMEOUT_S", BOUND_S)
    monkeypatch.setattr(llm_base, "_omlx_loaded_only_preflight", AsyncMock(return_value=None))
    monkeypatch.setattr(omlx_endpoints, "_admin_key", AsyncMock(return_value="k"))
    monkeypatch.setattr(omlx_endpoints, "_sessions", {})

    async def sink(_text) -> None:
        """The Turn is listening."""

    async def run(omlx: _Omlx, server_id: str | None = "seat"):
        # The short bound starts once the call has arrived: a process's first call is slow to leave.
        omlx.on_call = lambda: monkeypatch.setattr(constants, "LLM_STREAM_IDLE_TIMEOUT_S", IDLE_S)
        app = web.Application()
        app.router.add_post("/v1/chat/completions", omlx.chat)
        app.router.add_post("/admin/api/login", omlx.login)
        app.router.add_get("/admin/api/activity", omlx.activity)
        async with TestServer(app, host="127.0.0.1", port=0) as server:
            monkeypatch.setattr(omlx_endpoints, "_resolve_endpoint", lambda _cfg: ("127.0.0.1", server.port))
            return await asyncio.wait_for(llm_base._completion_with_retries(
                {"model": MODEL, "messages": [{"role": "user", "content": "go"}], "api_key": "k",
                 "api_base": str(server.make_url("/v1")), "num_retries": 0},
                model=MODEL, use_streaming=True, on_reasoning_chunk=sink, on_content_chunk=sink,
                on_tool_call_chunk=None, on_response_started=None,
                retry_transient_errors=False, omlx_server_id=server_id,
            ), BOUND_S)

    return run


@pytest.mark.asyncio
async def test_a_call_still_being_written_is_kept_to_its_end(call, said):
    omlx = _Omlx(_writing(0.0))
    response = await call(omlx)
    assert response.error_kind is None
    assert [(t.name, t.arguments) for t in response.tool_calls] == [("write_file", {"path": "a"})]
    # Asked once per silent bound, not once per empty chunk after the first bound.
    assert 1 <= omlx.asked <= SILENT_S / IDLE_S + 1
    assert any("last token 0 s ago, 1200 written" in line for line in said)


@pytest.mark.asyncio
@pytest.mark.parametrize("omlx_kwargs, says", [
    ({"answer": _writing(IDLE_S * 2)}, "last token 1 s ago"),
    ({"answer": _writing(None)}, "generating"),
    ({"answer": _activity(prefilling=[{"request_id": REQUEST_ID}])}, "prefilling"),
    ({"answer": _activity(waiting=[{"request_id": REQUEST_ID}])}, "waiting"),
    ({"answer": _activity()}, "not listed"),
    ({"answer": 500}, "HTTP 500"),
    ({"answer": {"active_models": []}}, "an answer CORSIA can't read"),
    ({"answer": _writing(0.0), "sign_in": 401}, "no answer (OmlxSignInError"),
], ids=["stopped", "no_age", "reading_prompt", "queued", "not_listed", "error", "unreadable", "refused"])
async def test_a_call_with_no_sign_of_writing_is_cut_as_before(call, said, omlx_kwargs, says):
    from llm.stream_idle import STALLED_ERROR_KIND

    omlx = _Omlx(**omlx_kwargs)
    response = await call(omlx)
    assert (response.finish_reason, response.error_kind) == ("error", STALLED_ERROR_KIND)
    await asyncio.wait_for(omlx.client_left.wait(), BOUND_S)  # the connection was closed
    assert any(REQUEST_ID in line and says in line for line in said)


@pytest.mark.asyncio
async def test_a_call_that_stops_writing_is_cut_at_the_next_question(call):
    from llm.stream_idle import STALLED_ERROR_KIND

    omlx = _Omlx(lambda asked: _writing(0.0 if asked == 1 else IDLE_S))
    response = await call(omlx)
    assert response.error_kind == STALLED_ERROR_KIND
    assert omlx.asked == 2


@pytest.mark.asyncio
async def test_a_question_that_fails_is_no_sign_of_writing(call, said, monkeypatch):
    """CORSIA's own failure to ask ends the call as a stall, never as that failure."""
    from llm.providers import omlx_endpoints
    from llm.stream_idle import STALLED_ERROR_KIND

    monkeypatch.setattr(
        omlx_endpoints, "_admin_key", AsyncMock(side_effect=sqlite3.OperationalError("database is locked")))
    omlx = _Omlx(_writing(0.0))
    response = await call(omlx)
    assert (response.finish_reason, response.error_kind) == ("error", STALLED_ERROR_KIND)
    assert any("no answer (OperationalError" in line for line in said)


@pytest.mark.asyncio
async def test_an_age_below_zero_earns_no_more_than_one_bound(call):
    from llm.stream_idle import STALLED_ERROR_KIND

    omlx = _Omlx(lambda asked: _writing(-SILENT_S * 10 if asked == 1 else IDLE_S))
    response = await call(omlx)
    assert response.error_kind == STALLED_ERROR_KIND
    assert omlx.asked == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("header, server_id", [(False, "seat"), (True, None)], ids=["no_request_id", "not_our_server"])
async def test_a_call_that_cannot_be_matched_is_never_asked_about(call, header, server_id):
    from llm.stream_idle import STALLED_ERROR_KIND

    omlx = _Omlx(_writing(0.0), header=header)
    response = await call(omlx, server_id)
    assert response.error_kind == STALLED_ERROR_KIND
    assert omlx.asked == 0


@pytest.mark.asyncio
async def test_stop_while_oMLX_is_being_asked_ends_the_read(monkeypatch):
    """Stop cancels the call: the held read must not outlive it."""
    from infra import constants
    from llm.stream_idle import bounded_stream

    monkeypatch.setattr(constants, "LLM_STREAM_IDLE_TIMEOUT_S", 0.01)
    asking, read_ended, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Silent:
        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                await asyncio.Event().wait()
            finally:
                read_ended.set()

        async def aclose(self):
            closed.set()

    async def never_answers():
        asking.set()
        await asyncio.Event().wait()

    async def consume():
        async with bounded_stream(Silent(), last_token_age=never_answers) as items:
            async for _ in items:
                pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(asking.wait(), BOUND_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, BOUND_S)
    assert read_ended.is_set() and closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("item, kept, asked", [("", [], 1), ("text", ["text"], 2)], ids=["empty", "output"])
async def test_only_output_outweighs_an_answer_of_not_writing(monkeypatch, item, kept, asked):
    """An item that lands while oMLX is being asked saves the call only if it carries output."""
    from infra import constants
    from llm.stream_idle import ProviderStreamStalled, bounded_stream

    monkeypatch.setattr(constants, "LLM_STREAM_IDLE_TIMEOUT_S", 0.01)
    asking, arrived = asyncio.Event(), asyncio.Event()
    questions, got = [], []

    async def lands_while_asking():
        await asking.wait()
        arrived.set()
        yield item
        await asyncio.Event().wait()

    async def not_writing():
        questions.append(1)
        asking.set()
        await arrived.wait()

    async def consume():
        async with bounded_stream(lands_while_asking(), is_progress=bool, last_token_age=not_writing) as items:
            async for value in items:
                got.append(value)

    with pytest.raises(ProviderStreamStalled):
        await asyncio.wait_for(consume(), BOUND_S)
    assert (got, len(questions)) == (kept, asked)
