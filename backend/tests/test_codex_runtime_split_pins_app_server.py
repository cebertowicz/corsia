"""Pin Codex app-server session construction and thread start behaviour ahead of the Codex runtime module split."""

from __future__ import annotations

import pytest

from subagents import codex_app_server
from subagents.codex_app_server import CodexAppServerSession
from subagents.codex_app_server_errors import CodexAppServerError


def _session(**kwargs) -> CodexAppServerSession:
    kwargs.setdefault("binary", "codex")
    kwargs.setdefault("task", None)
    return CodexAppServerSession(**kwargs)


def _tracked_session(**kwargs) -> CodexAppServerSession:
    """A session whose control-query object exists, so rollout facts can be read."""
    return _session(fork_tool_result_fits=lambda *_a, **_k: True, **kwargs)


class _Requests:
    """Records every request and answers from a queue."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, method: str, params: dict | None = None):
        self.calls.append((method, params or {}))
        return self.responses.pop(0)


# --- __init__ ----------------------------------------------------------------


def test_session_sequences_are_normalised_to_tuples():
    from_lists = _session(
        history_items=[{"role": "user"}],
        dynamic_tools=[{"name": "tool"}],
        config_overrides=["a=1", "b=2"],
    )
    assert from_lists.history_items == ({"role": "user"},)
    assert from_lists.dynamic_tools == ({"name": "tool"},)
    assert from_lists.config_overrides == ("a=1", "b=2")
    assert isinstance(from_lists.history_items, tuple)
    assert isinstance(from_lists.dynamic_tools, tuple)
    assert isinstance(from_lists.config_overrides, tuple)

    omitted = _session(history_items=None, dynamic_tools=None, config_overrides=None)
    assert omitted.history_items == ()
    assert omitted.dynamic_tools == ()
    assert omitted.config_overrides == ()


def test_session_defaults_for_sandbox_approval_and_optional_flags():
    session = _session()

    assert session.sandbox_mode == "read-only"
    assert session.approval_policy == "never"
    assert session.control_only is False
    assert session.ephemeral is None
    assert session.allow_provider_model_fallback is None
    assert session.thread_id is None
    assert session.codex_thread_id is None
    assert CodexAppServerSession.confined is False
    assert session.confined is False


def test_session_without_tools_has_no_control_query_object():
    assert _session()._tool_requests is None
    assert _tracked_session()._tool_requests is not None


def test_session_creates_its_control_queries_before_tool_context_and_project_are_set(
    monkeypatch,
):
    seen: dict = {}

    class _Probe:
        @classmethod
        def for_session(cls, session):
            seen["tool_context"] = hasattr(session, "tool_context")
            seen["project_id"] = hasattr(session, "project_id")
            seen["fork_id"] = session.fork_id
            seen["corsia_thread_id"] = session.corsia_thread_id
            return None

    monkeypatch.setattr(codex_app_server, "ToolRequests", _Probe)

    _session(project_id="p1", fork_id="fork-1", corsia_thread_id="thread-1")

    assert seen == {
        "tool_context": False,
        "project_id": False,
        "fork_id": "fork-1",
        "corsia_thread_id": "thread-1",
    }


# --- _start_or_resume_thread -------------------------------------------------


async def test_start_without_thread_id_in_reply_raises_and_leaves_thread_unset():
    for reply in ({}, {"thread": {}}, None):
        session = _session()
        session._request = _Requests(reply)

        with pytest.raises(
            CodexAppServerError, match="codex app-server did not return a thread id"
        ):
            await session._start_or_resume_thread()

        assert session.thread_id is None


async def test_default_start_sends_neither_ephemeral_nor_provider_fallback():
    session = _session()
    requests = _Requests({"thread": {"id": "t-1"}})
    session._request = requests

    await session._start_or_resume_thread()

    method, params = requests.calls[0]
    assert method == "thread/start"
    assert params["environments"] == []
    assert params["sandbox"] == "read-only"
    assert params["approvalPolicy"] == "never"
    assert "ephemeral" not in params
    assert "allowProviderModelFallback" not in params
    assert "dynamicTools" not in params
    assert session.thread_id == "t-1"


async def test_explicit_false_flags_are_sent_on_start():
    session = _session(ephemeral=False, allow_provider_model_fallback=False)
    requests = _Requests({"thread": {"id": "t-1"}})
    session._request = requests

    await session._start_or_resume_thread()

    params = requests.calls[0][1]
    assert params["ephemeral"] is False
    assert params["allowProviderModelFallback"] is False


async def test_resume_sends_only_the_resume_parameters():
    session = _session(
        codex_thread_id="persisted-thread",
        dynamic_tools=[{"type": "function", "name": "tool", "inputSchema": {}}],
        ephemeral=True,
        allow_provider_model_fallback=True,
    )
    requests = _Requests({"thread": {"id": "persisted-thread"}})
    session._request = requests

    await session._start_or_resume_thread()

    method, params = requests.calls[0]
    assert method == "thread/resume"
    assert params["threadId"] == "persisted-thread"
    assert params["excludeTurns"] is True
    for omitted in ("dynamicTools", "environments", "ephemeral", "allowProviderModelFallback"):
        assert omitted not in params


async def test_start_with_rollout_path_marks_it_fresh_and_resume_marks_it_not_fresh():
    path = "/runtime/home/sessions/rollout-t.jsonl"

    started = _tracked_session()
    started._request = _Requests({"thread": {"id": "t-1", "path": path}})
    await started._start_or_resume_thread()
    assert started._tool_requests.rollout_path == path
    assert started._tool_requests.fresh_rollout is True

    resumed = _tracked_session(codex_thread_id="t-1")
    resumed._request = _Requests({"thread": {"id": "t-1", "path": path}})
    await resumed._start_or_resume_thread()
    assert resumed._tool_requests.rollout_path == path
    assert resumed._tool_requests.fresh_rollout is False


async def test_start_without_rollout_path_leaves_rollout_facts_untouched():
    session = _tracked_session()
    before = session._tool_requests.fresh_rollout
    session._request = _Requests({"thread": {"id": "t-1"}})

    await session._start_or_resume_thread()

    assert session._tool_requests.rollout_path is None
    assert session._tool_requests.fresh_rollout == before


async def test_reported_model_is_recorded_before_thread_started_is_emitted():
    order: list[str] = []

    async def on_event(event: dict) -> None:
        order.append(event["kind"])

    session = _session(on_event=on_event)
    session._request = _Requests({"thread": {"id": "t-1"}, "model": "reported-model"})
    recorded: list[str] = []

    async def record(model: str) -> None:
        recorded.append(model)
        order.append("recorded")

    session._record_reported_model = record

    await session._start_or_resume_thread()

    assert recorded == ["reported-model"]
    assert order == ["recorded", "thread_started"]
