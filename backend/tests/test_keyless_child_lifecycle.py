"""One-shot keyless children are concurrent and never outlive their callers."""
import asyncio
import subprocess
import sys
import textwrap

import pytest

from infra import agent_pool_route
from tools import web_keyless_search as keyless
from tools.web import WebFetchTool
from tools.web_search_outcome import FAILED, REASON_TIMEOUT


@pytest.mark.asyncio
async def test_cancelled_child_is_killed_and_reaped(monkeypatch):
    started = asyncio.Event()
    real_spawn = asyncio.create_subprocess_exec
    children = []

    async def spawn(*args, **kwargs):
        child = await real_spawn(*args, **kwargs)
        children.append(child)
        started.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(keyless._one_shot({"query": "q", "count": 1, "_test_delay": 10}))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert children[0].returncode is not None


@pytest.mark.asyncio
async def test_fallback_searches_overlap_and_do_not_block_extraction(monkeypatch):
    children = []
    both_started = asyncio.Event()
    real_spawn = asyncio.create_subprocess_exec
    real_one_shot = keyless._one_shot

    async def spawn(*args, **kwargs):
        proc = await real_spawn(*args, **kwargs)
        children.append(proc)
        if len(children) == 2:
            both_started.set()
        return proc

    async def delayed(payload):
        return await real_one_shot({**payload, "_test_delay": 10})

    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(keyless, "_one_shot", delayed)
    tasks = [asyncio.create_task(keyless.keyless_search("query")) for _ in range(2)]
    try:
        await asyncio.wait_for(both_started.wait(), 5)
        assert all(proc.returncode is None for proc in children)
        html = "<html><title>Example</title><p>Body content</p></html>"
        result = await asyncio.wait_for(asyncio.to_thread(WebFetchTool()._extract_html, html, "text"), 5)
        assert "Example" in result
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert all(proc.returncode is not None for proc in children)


@pytest.mark.asyncio
async def test_timeout_reaps_child(monkeypatch):
    real_one_shot = keyless._one_shot
    children = []
    real_spawn = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        proc = await real_spawn(*args, **kwargs)
        children.append(proc)
        return proc

    async def delayed(payload):
        return await real_one_shot({**payload, "_test_delay": 10})

    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(keyless, "_one_shot", delayed)
    monkeypatch.setattr(keyless, "TIMEOUT_SECONDS", 1)
    result = await keyless.keyless_search("query")
    assert (result.kind, result.reason) == (FAILED, REASON_TIMEOUT)
    assert children and all(proc.returncode is not None for proc in children)


@pytest.mark.skipif(not hasattr(sys, "_is_gil_enabled"), reason="requires free-threaded interpreter")
def test_cold_child_imports_engine_before_gil_guard():
    from infra.agent_pool_worker import worker_environment

    code = textwrap.dedent("""
        import builtins
        from infra.agent_pool_keyless import run_search
        original = builtins.__import__
        def stub_engine(name, globals=None, locals=None, fromlist=(), level=0):
            module = original(name, globals, locals, fromlist, level)
            if name == 'ddgs' and 'DDGS' in fromlist:
                import ddgs.ddgs as real
                real.DDGS.text = lambda self, query, **kwargs: []
            return module
        builtins.__import__ = stub_engine
        answer = run_search('query', 1, 14)
        assert answer.get('kind') == 'works', answer
        assert answer['results'] == []
    """)
    subprocess.run([sys.executable, "-c", code], env=worker_environment(), check=True, capture_output=True, text=True)


@pytest.mark.asyncio
async def test_real_child_returns_search_result(monkeypatch, tmp_path):
    (tmp_path / "sitecustomize.py").write_text(
        "from ddgs.ddgs import DDGS\n"
        "DDGS.text = lambda self, query, **kwargs: "
        "[{'title': query, 'href': 'https://example.test', 'body': 'body'}]\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    result = await keyless.keyless_search("query", 1)
    assert result.results == [{"title": "query", "url": "https://example.test", "description": "body"}]


@pytest.mark.asyncio
async def test_child_crash_raises_and_logs_stderr_tail(monkeypatch, caplog):
    real_spawn = asyncio.create_subprocess_exec

    async def crashing(*args, **kwargs):
        return await real_spawn(sys.executable, "-c", "import sys; sys.stderr.write('x' * 100000 + 'crash tail'); sys.stderr.flush(); sys.exit(7)", **kwargs)

    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", crashing)
    with pytest.raises(RuntimeError, match="keyless search failed"):
        await keyless.keyless_search("query")
    assert "crash tail" in caplog.text
    assert "x" * 8193 not in caplog.text


@pytest.mark.asyncio
async def test_spawn_error_raises(monkeypatch, caplog):
    async def fail(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(agent_pool_route, "enabled", lambda: False)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail)
    with pytest.raises(RuntimeError, match="keyless search failed"):
        await keyless.keyless_search("query")
    assert "spawn failed" in caplog.text
