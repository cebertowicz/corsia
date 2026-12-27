"""A Codex copy looks its rollout up once however many rows it tries, and is only ever of the file it measured."""

from __future__ import annotations

import asyncio

import pytest

from test_checkpoint_external_adapters import _codex_live_turn, _rollout_bytes
from test_fork_last_send import (
    CODEX_ANSWER, CODEX_END, CODEX_USER, FORK_KINDS, THREAD, _copy, _kind, _Request, _row, _said, _seed_owner,
    _switch_away, _target, history as history,
)

PROVIDER = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
NEXT_PROVIDER = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5c"
TURN = _rollout_bytes(*_codex_live_turn("anchor-row"))


def _session(cwd: str, provider: str = PROVIDER) -> bytes:
    return _rollout_bytes({"type": "session_meta", "payload": {"id": provider, "cwd": cwd}})


def _register(provider: str, rollout) -> None:
    from registry import models

    models.register_artifact(integration="codex", type="thread", external_id=provider, parent_thread_id=THREAD,
                             metadata={"rollout_path": str(rollout)})


@pytest.fixture
def lookups(monkeypatch, tmp_path, history):
    """The agent's registered rollout on disk, and each real lookup of it."""
    from core import fork_codex

    _seed_owner()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    rollout = sessions / "rollout.jsonl"
    rollout.write_bytes(_session(str(tmp_path)) + TURN + CODEX_END)
    _register(PROVIDER, rollout)
    monkeypatch.setattr("llm.codex_rollout_files.default_codex_sessions_root", lambda: sessions)
    seen, lookup = [], fork_codex._registered_rollout

    def counted(thread_id):
        seen.append(thread_id)
        return lookup(thread_id)

    monkeypatch.setattr(fork_codex, "_registered_rollout", counted)
    return seen


def _unwritten(count: int) -> list:
    """Rows newer than anything in the file."""
    return [_row(3 + n, f"new-{n}", "user", "not in the file") for n in range(count)]


@pytest.mark.parametrize("newer", [0, 1, 7])
def test_rows_passed_over_add_no_lookup(lookups, history, newer):
    history.rows[:] = [CODEX_USER, CODEX_ANSWER, *_unwritten(newer)]

    source = _copy("codex")

    assert not isinstance(source, str), source
    assert source.boundary.message_id == "row-a"
    assert len(lookups) == 2  # one to measure, one to check the account when the copy is captured


def test_a_copy_that_cant_be_made_looks_up_once(lookups, history):
    history.rows[:] = _unwritten(8)

    assert _copy("codex") == "boundary_not_found:user,opening_send_answered"
    assert len(lookups) == 1


@pytest.mark.parametrize("kind_name", FORK_KINDS)
@pytest.mark.parametrize("longer", ["new", "old"])
def test_a_file_replaced_after_it_was_measured_is_never_cut_at_the_old_length(
    monkeypatch, tmp_path, lookups, history, longer, kind_name,
):
    """A memory save gives the agent a new session between the measuring and the capture. The copy is taken
    again from the new file, whether or not that file is long enough to be cut where the old one was."""
    from core import fork_codex, fork_last_send, fork_runtime

    sessions = tmp_path / "sessions"
    padding = _rollout_bytes(_said("user", "Earlier history. " * 200))
    old = _session(str(tmp_path)) + (padding if longer == "old" else b"") + TURN + CODEX_END
    new = _session(str(tmp_path), NEXT_PROVIDER) + (padding if longer == "new" else b"") + TURN
    (sessions / "rollout.jsonl").write_bytes(old)
    (sessions / "next.jsonl").write_bytes(new + CODEX_END)
    history.rows[:] = [CODEX_USER, CODEX_ANSWER]
    capture, launched, modes = fork_codex.capture_or_refusal, [], []

    async def saved_first(*args, **kwargs):
        if not (sessions / "saved").exists():
            (sessions / "saved").touch()
            await asyncio.to_thread(_switch_away, "codex", "idle_memory_save")
            await asyncio.to_thread(_register, NEXT_PROVIDER, sessions / "next.jsonl")
        return await capture(*args, **kwargs)

    async def invoke_fork(request, _cancel, *, kind):
        launched.append(request.warm_source)
        return "done"

    monkeypatch.setattr(fork_codex, "capture_or_refusal", saved_first)
    monkeypatch.setattr(fork_runtime, "invoke_fork", invoke_fork)
    request = _Request("fork-1", THREAD, _target("codex"), "Answer the comments.", cold_source=None)
    asyncio.run(fork_last_send.invoke(request, asyncio.Event(), _kind(kind_name),
                                      started=lambda mode, case="": modes.append((mode, case))))

    assert modes == [("warm", "")]
    (source,) = launched
    assert source.provider_thread_id == NEXT_PROVIDER
    assert (sessions / "next.jsonl").read_bytes()[:source.rollout_bytes] == new
