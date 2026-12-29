"""Draining the background saves ends once every save has finished."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace


async def test_drain_ends_when_a_finished_save_has_not_left_the_set_yet(
    tmp_path, monkeypatch,
) -> None:
    from host_access.processes import ProcessOwner

    owner = ProcessOwner(runtime_dir=tmp_path)
    saved = asyncio.get_running_loop().create_future()

    async def save(_record, _kind) -> None:
        saved.set_result(None)

    owner.configure_transition_callback(save)
    runtime = SimpleNamespace(
        record=SimpleNamespace(handle="handle-a", mode="background"), transition_task=None,
    )
    task = owner._notify_transition(runtime, "terminal")
    await saved
    # This test resumes ahead of the task's own done callback.
    assert task.done() and owner._transition_tasks == {task}

    # A drain that never yields can't be timed out from this loop, so a second round fails here.
    # One finished save needs one round: its callback is already queued when the drain yields.
    gathered: list[tuple] = []
    gather = asyncio.gather

    def gather_once(*tasks, **options):
        assert not gathered, "the drain awaited a finished save again"
        gathered.append(tasks)
        return gather(*tasks, **options)

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "gather", gather_once)
        await owner.drain_transitions()

    assert gathered == [(task,)]
    assert not owner._transition_tasks
