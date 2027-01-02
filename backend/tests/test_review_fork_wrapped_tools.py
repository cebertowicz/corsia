"""Warm review wrapper dispatch stays within the review's document scope."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from core.artifact_review_fork_kind import ARTIFACT_REVIEW_KIND
from test_doc_review_requests import request, review_env, stored  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['native', 'shared'])
async def test_wrapped_submission_is_scoped_and_executes_once(review_env, monkeypatch, boundary):
    from core import fork_native_tools
    from core.fork_native import _messages_and_tools
    from core.fork_native_warm import NativeWarmSource
    from core.fork_tools import execute_fork_tool
    from infra import state
    from llm.router import LLMResponse, ToolCallRequest
    from subagents.harness_tool_bridge import build_tool_registry
    from tools import document_feedback
    from tools.catalog import advertised_tool_definitions, fork_tool_definitions

    db, aid = review_env
    row = await asyncio.to_thread(request, db, aid)
    registry = build_tool_registry()
    send_calls = []
    send = document_feedback._send_feedback

    def counted_send(*args):
        send_calls.append(args)
        return send(*args)

    monkeypatch.setattr(document_feedback, '_send_feedback', counted_send)
    live = advertised_tool_definitions(registry)
    prefix = ({'role': 'system', 'content': 'Original prefix'}, {'role': 'user', 'content': 'Source turn'})
    warm = NativeWarmSource('reviewer', None, prefix, live, 'test', 0, 0)
    provider = SimpleNamespace(
        fork_id=row['fork_id'], thread_id='reviewer', working_dir='/workspace',
        target=SimpleNamespace(catalog_id='test'), warm_source=warm,
        instruction='Review and call doc_feedback_send',
    )
    messages, native_tools, _ = await _messages_and_tools(provider, SimpleNamespace(tools=registry), ARTIFACT_REVIEW_KIND)
    assert json.dumps(messages[:-1], separators=(',', ':')) == json.dumps(prefix, separators=(',', ':'))
    assert json.dumps(native_tools, separators=(',', ':')) == json.dumps(live, separators=(',', ':'))
    cold = fork_tool_definitions(registry, ARTIFACT_REVIEW_KIND.tool_allowlist)
    names = lambda definitions: {item['function']['name'] for item in definitions}
    assert {'tool_call', 'tools_load'} <= names(live)
    assert 'doc_feedback_send' not in names(live)
    assert {'doc_feedback_send', 'doc_comment_create'} <= names(cold)

    async def fits(*args):
        return True
    monkeypatch.setattr(fork_native_tools, 'input_fits_off_loop', fits)

    async def call(name, arguments):
        if boundary == 'shared':
            return await execute_fork_tool(ARTIFACT_REVIEW_KIND, provider, registry, asyncio.Event(), name, arguments)
        response = LLMResponse(content='', tool_calls=[ToolCallRequest(id='call', name=name, arguments=arguments)])
        transcript = []
        token = state._current_thread_id.set('reviewer')
        try:
            assert await fork_native_tools.run_tool_calls(SimpleNamespace(tools=registry), response, transcript, asyncio.Event(), provider, native_tools, kind=ARTIFACT_REVIEW_KIND)
        finally:
            state._current_thread_id.reset(token)
        return transcript[-1]['content']

    for args in (
        {'name': 'doc_feedback_send', 'arguments': {'artifact_id': 'unrelated'}},
        {'name': 'write_file', 'arguments': {}},
        {'name': 'tool_call', 'arguments': {'name': 'doc_feedback_send', 'arguments': {'artifact_id': aid}}},
        {'name': 'doc_feedback_send', 'arguments': []},
        {'name': 'doc_feedback_send', 'arguments': {'artifact_id': aid}, 'extra': True},
        {'name': 'doc_feedback_send'},
    ):
        result = await call('tool_call', args)
        assert 'refus' in result.lower() or 'requested document' in result.lower()
        assert stored(db, row['id'])['state'] == 'forked'
    invalid = await call('tool_call', {'name': 'doc_comment_create', 'arguments': {'artifact_id': aid, 'unexpected': True}})
    assert 'invalid parameters' in invalid.lower()
    await call('tool_call', {'name': 'doc_comment_create', 'arguments': {'artifact_id': aid, 'body': 'Proof comment', 'review': True, 'client_id': 'wrapped-proof'}})
    assert db.execute("SELECT COUNT(*) FROM doc_comments WHERE body='Proof comment'").fetchone()[0] == 1
    await call('tool_call', {'name': 'doc_feedback_send', 'arguments': {'artifact_id': aid}})
    assert stored(db, row['id'])['state'] == 'submitted'
    await call('tool_call', {'name': 'doc_feedback_send', 'arguments': {'artifact_id': aid}})
    assert stored(db, row['id'])['state'] == 'submitted'
    assert len(send_calls) == 1
