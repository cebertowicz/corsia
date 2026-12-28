"""One unanswered loaded-model check doesn't end a local model's turn (#5391).

CORSIA asks oMLX whether the model is loaded before each call. A check that gets
no answer goes through the same attempts as the call it guards; an answer of
"not loaded" still ends the call at once.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm import base  # noqa: E402
from omlx_provider_fixtures import _patch_httpx, _resp  # noqa: E402

#: The value that marks a call as going to oMLX.
LOCAL = "omlx"
LOADED = _resp(200, {"models": [{"id": "target", "loaded": True}]})
NOT_LOADED = _resp(200, {"models": [{"id": "target", "loaded": False}]})
#: What httpx raises for a server that is slow, down, or closes the connection.
UNANSWERED = [
    httpx.ReadTimeout(""),
    httpx.ConnectTimeout(""),
    httpx.ConnectError("All connection attempts failed"),
    httpx.RemoteProtocolError("Server disconnected without sending a response."),
]

#: The whole message a person reads when the server is down or drops the connection.
UNREACHABLE = (
    "Error calling LLM: The provider endpoint is not running or not reachable. "
    "Start the server and try again."
)


def _completion() -> object:
    message = SimpleNamespace(content="ok", tool_calls=None)
    usage = SimpleNamespace(
        prompt_tokens=1, completion_tokens=1, total_tokens=2,
        cache_creation_input_tokens=0, cache_read_input_tokens=0,
    )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage,
    )


@pytest.fixture
def seat(monkeypatch):
    """A server that gives each check the next outcome, then repeats the last."""
    state = SimpleNamespace(outcomes=[], checks=0, model=AsyncMock(return_value=_completion()))

    def answer(_request: httpx.Request) -> httpx.Response:
        outcome = state.outcomes[min(state.checks, len(state.outcomes) - 1)]
        state.checks += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _patch_httpx(monkeypatch, answer)
    monkeypatch.setattr(base, "acompletion", state.model)
    monkeypatch.setattr(base, "_RETRY_DELAYS", [0, 0, 0])
    return state


async def _call(**overrides):
    return await base.base_completion(
        [{"role": "user", "content": "hi"}], model="openai/target",
        api_key=LOCAL, api_base="http://127.0.0.1:8000/v1", **overrides,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("missed", UNANSWERED, ids=lambda error: type(error).__name__)
async def test_a_call_survives_one_unanswered_check(seat, missed):
    seat.outcomes = [missed, LOADED]
    response = await _call()
    assert (response.finish_reason, response.content) == ("stop", "ok")
    assert (seat.checks, seat.model.await_count) == (2, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(("missed", "says"), [
    (UNANSWERED[0], "timed out"),
    (UNANSWERED[1], "timed out"),
    (UNANSWERED[2], UNREACHABLE),
    (UNANSWERED[3], UNREACHABLE),
], ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "")
async def test_a_server_that_never_answers_ends_the_call_and_says_so(seat, missed, says):
    seat.outcomes = [missed]
    response = await _call()
    assert response.finish_reason == "error"
    assert says in response.content
    assert type(missed).__name__ not in response.content
    assert response.error_kind == "provider_server_unreachable"
    assert (seat.checks, seat.model.await_count) == (3, 0)


@pytest.mark.asyncio
async def test_a_model_that_is_not_loaded_fails_at_once(seat):
    seat.outcomes = [NOT_LOADED]
    response = await _call()
    assert response.finish_reason == "error"
    assert "no longer loaded" in response.content
    assert response.error_kind == "provider_model_not_loaded"
    assert (seat.checks, seat.model.await_count) == (1, 0)


@pytest.mark.asyncio
async def test_a_model_name_never_makes_not_loaded_retry(seat, monkeypatch):
    """The retry list matches text such as 503; the kind of failure decides here."""
    from llm.providers import omlx_lifecycle

    check = AsyncMock(side_effect=omlx_lifecycle.OmlxModelNotLoadedError("model not loaded: coder-503b"))
    monkeypatch.setattr(omlx_lifecycle, "require_loaded_model", check)
    response = await _call()
    assert response.error_kind == "provider_model_not_loaded"
    assert (check.await_count, seat.model.await_count) == (1, 0)


@pytest.mark.asyncio
async def test_a_check_retried_after_a_failed_call_shares_its_attempts(seat):
    """Checks and calls count against one limit of three attempts, not three each."""
    seat.outcomes = [LOADED, UNANSWERED[0], LOADED]
    seat.model.side_effect = RuntimeError("503 service unavailable")
    response = await _call()
    assert response.finish_reason == "error"
    assert (seat.checks, seat.model.await_count) == (3, 2)


@pytest.mark.asyncio
async def test_a_caller_that_asked_for_no_retries_gets_one_check(seat):
    seat.outcomes = [UNANSWERED[0], LOADED]
    response = await _call(retry_transient_errors=False)
    assert response.finish_reason == "error"
    assert (seat.checks, seat.model.await_count) == (1, 0)
