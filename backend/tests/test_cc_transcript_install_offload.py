"""A cold CC start installs its transcript off the loop, after the build accepts it."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.cc_runtime_fixtures import cc_target
from tests.test_cc_prepared_context import (
    _default_claude_root,  # noqa: F401 (autouse: the Default account's root)
    _prepared_context,
    _prepared_provider_resume,
    _projection,
    _register_live_provider,
    _with_rendered_destination,
)

_TEXT = "current user turn"


def _prepare(db, *, provider_resume: bool):
    from subagents import cc_runtime

    target = cc_target()
    db.execute("UPDATE threads SET model=? WHERE id='main-1'", (target.catalog_id,))
    db.commit()
    projection = _projection(
        ("prepared-user", 1, "user", "hello"),
        ("prepared-answer", 2, "assistant", "hi"),
    )
    if provider_resume:
        session_id = "11111111-2222-3333-4444-555555555555"
        _register_live_provider(db, session_id)
        prepared = _prepared_provider_resume(projection)
    else:
        prepared = _prepared_context(projection, mode="exact")
    with pytest.MonkeyPatch.context() as patch:
        if provider_resume:
            patch.setattr("subagents.cc_destination._require_session_in_root",
                          lambda *_args: None)
        destination = cc_runtime.prepare_cc_destination_payload(
            "main-1", target=target, current_user_text=_TEXT,
            selection=prepared.replay, provider_resume=provider_resume,
            is_subagent=False, db=db,
        )
    return target, destination, _with_rendered_destination(prepared, destination)


def _build(db, target, prepared):
    from subagents.cc_startup_context import build_cc_startup_context

    row = db.execute("SELECT * FROM threads WHERE id='main-1'").fetchone()
    return build_cc_startup_context(
        "main-1", _TEXT, row=row, target=target, is_subagent=False,
        prepared_context=prepared, db=db,
    )


async def _start(tmp_path, target, prepared, lock):
    from subagents import cc_runtime_resume

    async with lock:
        return await cc_runtime_resume.start_cc_for_row(
            "main-1", target=target, current_user_text=_TEXT,
            prepared_context=prepared, claude_dir=str(tmp_path / "cc-home"),
            binary="claude", broadcast=lambda *_args: None,
            surface_exit_error_fn=lambda *_args: None,
            finalize_fn=lambda *_args: None, held_lock=lock,
        )


def _stub_launch(monkeypatch) -> list:
    launched: list = []

    async def fake_launch(*args, **_kwargs):
        launched.append(args)
        return SimpleNamespace()

    monkeypatch.setattr("subagents.cc_runtime_resume.launch_cc_process", fake_launch)
    return launched


def _history(tmp_path) -> Path:
    return tmp_path / "cc-home" / "history.jsonl"


@pytest.mark.asyncio
async def test_transcript_write_runs_off_the_event_loop(main_db, tmp_path, monkeypatch):
    from subagents import cc_transcript_store

    target, destination, prepared = _prepare(main_db, provider_resume=False)
    launched = _stub_launch(monkeypatch)
    real = cc_transcript_store.write_atomic
    writers: list[int] = []

    def spy(path, data):
        writers.append(threading.get_ident())
        return real(path, data)

    monkeypatch.setattr(cc_transcript_store, "write_atomic", spy)
    await _start(tmp_path, target, prepared, asyncio.Lock())

    assert len(writers) == 1
    assert writers[0] != threading.get_ident()
    path = Path(destination.transcript.reconstruction.path)
    assert path.read_bytes() == destination.transcript.content.encode("utf-8")
    assert destination.cc_session_id in _history(tmp_path).read_text(encoding="utf-8")
    assert len(launched) == 1


@pytest.mark.parametrize("provider_resume", [False, True])
def test_build_returns_the_prepared_transcript_without_writing(
    main_db, tmp_path, provider_resume,
):
    target, destination, prepared = _prepare(main_db, provider_resume=provider_resume)
    context = _build(main_db, target, prepared)

    assert context.resume_session_id == destination.cc_session_id
    assert context.synthetic_resume is not provider_resume
    if provider_resume:
        assert context.reconstructed_transcript is None
    else:
        assert context.reconstructed_transcript == destination.transcript.reconstruction
        assert not Path(context.reconstructed_transcript.path).exists()
    assert not _history(tmp_path).exists()


@pytest.mark.asyncio
async def test_refused_start_leaves_no_transcript(main_db, tmp_path, monkeypatch):
    from subagents.cc_confinement import ConfinementRefused

    target, destination, prepared = _prepare(main_db, provider_resume=False)
    launched = _stub_launch(monkeypatch)

    def refuse(*_args):
        raise ConfinementRefused("refused")

    monkeypatch.setattr("subagents.cc_startup_context._launch_confinement", refuse)
    with pytest.raises(ConfinementRefused):
        await _start(tmp_path, target, prepared, asyncio.Lock())

    assert not Path(destination.transcript.reconstruction.path).exists()
    assert not _history(tmp_path).exists()
    assert not launched


@pytest.mark.asyncio
async def test_cancel_during_install_leaves_transcript_but_no_seed_or_process(
    main_db, tmp_path, monkeypatch,
):
    """The running install finishes, so its transcript and history.jsonl line remain."""
    from subagents import cc_runtime_resume, cc_transcript_store

    target, destination, prepared = _prepare(main_db, provider_resume=False)
    launched = _stub_launch(monkeypatch)
    recorded: list = []
    monkeypatch.setattr(cc_runtime_resume, "record_cc_startup_context",
                        lambda *args, **_kwargs: recorded.append(args))
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    real = cc_transcript_store.write_atomic

    def held(path, data):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "hang guard: the test never released the write"
        return real(path, data)

    monkeypatch.setattr(cc_transcript_store, "write_atomic", held)
    lock = asyncio.Lock()
    task = asyncio.create_task(_start(tmp_path, target, prepared, lock))
    try:
        await asyncio.wait_for(entered.wait(), 30)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 30)

    assert not recorded
    assert not launched
    assert not lock.locked()
    assert Path(destination.transcript.reconstruction.path).exists()
    assert destination.cc_session_id in _history(tmp_path).read_text(encoding="utf-8")
