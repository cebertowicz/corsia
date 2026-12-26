"""Daily history index updates preserve History and never fail maintenance."""
from __future__ import annotations

import json
import signal
import subprocess

import pytest
from loguru import logger


def git(repo, *args, input=None):
    return subprocess.run(["git", "-C", str(repo), *args], input=input, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_history_graph_preserves_versions_and_truncation(tmp_path, monkeypatch):
    from infra import config
    from infra.document_history import list_versions
    from jobs import history_graph

    repo = tmp_path / "workspace"
    repo.mkdir()
    git(repo, "init", "-q")
    commits = []
    for i in range(510):
        commits.append(
            f"commit refs/heads/main\ncommitter A <a@example.com> {1700000000 + i * 900} +0000\n"
            f"data 6\nsave!\nM 100644 inline note.md\ndata 4\n{i:03d}\n"
        )
    git(repo, "fast-import", "--quiet", input="".join(commits).encode())
    git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    monkeypatch.setattr(config, "WORKSPACE", str(repo))
    monkeypatch.setattr(history_graph, "_HISTORY_GRAPH_FILTERS", 200)
    before = json.dumps(list_versions(repo, "note.md")).encode()
    assert json.loads(before)[1] is True
    records = []
    sink = logger.add(lambda message: records.append(message.record))
    try:
        for _ in range(3):
            await history_graph.update_history_graph()
            assert (repo / ".git/objects/info/commit-graphs/commit-graph-chain").exists()
            assert json.dumps(list_versions(repo, "note.md")).encode() == before
    finally:
        logger.remove(sink)
    messages = [r["message"] for r in records]
    assert sum("outcome=still filling commits=510 filters=200 elapsed_ms=" in m for m in messages) == 2
    assert any("outcome=complete commits=510 filters=110 elapsed_ms=" in m for m in messages)


@pytest.mark.asyncio
async def test_history_off_skips_and_a_git_failure_logs_what_git_said(tmp_path, monkeypatch):
    from infra import config
    from jobs.history_graph import update_history_graph

    repo = tmp_path / "workspace"
    repo.mkdir()
    monkeypatch.setattr(config, "WORKSPACE", str(repo))
    await update_history_graph()
    assert not (repo / ".git").exists()
    git(repo, "init", "-q")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial")
    graph_dir = repo / ".git/objects/info/commit-graphs"
    graph_dir.mkdir(parents=True)
    (graph_dir / "commit-graph-chain.lock").write_text("")
    records = []
    sink = logger.add(lambda message: records.append(str(message)))
    try:
        await update_history_graph()
        (repo / ".git/refs/heads/broken").write_text("1" * 40 + "\n")
        await update_history_graph()
    finally:
        logger.remove(sink)
    locked, broken = records
    assert "history graph outcome=failed commits=1 " in locked and "commit-graph-chain.lock': File exists" in locked
    assert '"event"' not in locked  # Git's trace shares the error output
    assert "history graph outcome=failed commits=unknown " in broken and "refs/heads/broken" in broken


@pytest.mark.asyncio
async def test_graph_timeout_is_a_warning_and_next_write_succeeds(tmp_path, monkeypatch):
    """The stopped child stands in for Git, which can miss a SIGTERM sent just as it starts; the next write is real Git."""
    from infra import config
    from jobs import history_graph

    repo = tmp_path / "workspace"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-qm", "initial")
    monkeypatch.setattr(config, "WORKSPACE", str(repo))
    popen = subprocess.Popen
    stopped = []
    waited = []

    class TimeoutGraph(popen):
        def __init__(self, args, **kwargs):
            self.is_graph = "commit-graph" in args
            super().__init__(["sleep", "60"] if self.is_graph else args, **kwargs)

        def communicate(self, *args, **kwargs):
            if self.is_graph and kwargs.get("timeout") != 5:
                raise subprocess.TimeoutExpired(self.args, kwargs["timeout"])
            result = super().communicate(*args, **kwargs)
            if self.is_graph:
                waited.append(self.returncode)
            return result

        def terminate(self):
            stopped.append(self.pid)
            return super().terminate()

    monkeypatch.setattr(history_graph.subprocess, "Popen", TimeoutGraph)
    records = []
    sink = logger.add(lambda message: records.append(message.record))
    try:
        await history_graph.update_history_graph()
    finally:
        logger.remove(sink)
    assert any(r["level"].name == "WARNING" and "outcome=stopped at bound commits=1 filters=unknown elapsed_ms=" in r["message"] for r in records)
    assert len(stopped) == 1 and waited == [-signal.SIGTERM]
    graph_dir = repo / ".git/objects/info/commit-graphs"
    assert not (graph_dir / "commit-graph-chain").exists()
    monkeypatch.setattr(history_graph.subprocess, "Popen", popen)
    await history_graph.update_history_graph()
    assert (graph_dir / "commit-graph-chain").exists()
    assert not (graph_dir / "commit-graph-chain.lock").exists()
