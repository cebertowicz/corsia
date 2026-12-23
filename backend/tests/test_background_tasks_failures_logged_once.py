"""A kept task's failure is logged once, by the keeper, under the task's name.

Each test starts the work through the entry point production uses, with a stand-in
that takes the replaced function's parameters and raises, then counts the ERROR
lines that carry its failure. The one line keeps the traceback the removed
callbacks logged.
"""

import asyncio
from typing import NoReturn

import pytest

from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, _tracked, drained  # noqa: F401  (fixtures)


async def _errors_for(name: str, start) -> list[str]:
    """Start the work, let it fail, and return every ERROR line that carries its failure."""
    from loguru import logger

    errors: list[str] = []
    sink = logger.add(lambda message: errors.append(str(message)), level="ERROR")
    try:
        start()
        (task,) = _tracked(name)
        await asyncio.wait({task}, timeout=_HANG_GUARD_SECONDS)
        assert task.done() and not task.cancelled()
        await asyncio.sleep(0)  # done callbacks run on the next loop pass
    finally:
        logger.remove(sink)
    return [line for line in errors if f"boom:{name}" in line]


def _fail(name: str) -> NoReturn:
    raise RuntimeError(f"boom:{name}")


@pytest.mark.asyncio
async def test_a_failed_classifier_failure_notice_is_logged_once(
    drained, monkeypatch
) -> None:
    from automation import update_failure_notice as notice

    name = notice._CLASSIFIER_FAILURE_NOTICE

    async def failing(version: str, reason: str, reader: str) -> None:
        _fail(name)

    monkeypatch.setattr(
        notice, "tell_conductor_about_corrections_classifier_failure", failing
    )
    errors = await _errors_for(
        name, lambda: notice.tell_corrections_classifier_failure_detached("v", "r", "x")
    )
    assert (
        len(errors) == 1
        and f"Background task failed (task={name}" in errors[0]
        and "Traceback" in errors[0]
    ), errors


@pytest.mark.asyncio
async def test_a_failed_classifier_load_crash_notice_is_logged_once(
    drained, monkeypatch
) -> None:
    from automation import update_failure_notice as notice

    name = notice._CLASSIFIER_LOAD_CRASH_NOTICE

    async def failing(version: str) -> None:
        _fail(name)

    monkeypatch.setattr(
        notice, "tell_conductor_about_corrections_classifier_load_crash", failing
    )
    errors = await _errors_for(
        name, lambda: notice.tell_corrections_classifier_load_crash_detached("v")
    )
    assert (
        len(errors) == 1
        and f"Background task failed (task={name}" in errors[0]
        and "Traceback" in errors[0]
    ), errors


@pytest.mark.asyncio
async def test_a_failed_update_notice_is_logged_once(drained, monkeypatch) -> None:
    from automation import update_failure_notice as notice

    name = notice._FAILED_UPDATE_NOTICE

    async def failing(operation_id: str) -> None:
        _fail(name)

    monkeypatch.setattr(notice, "tell_conductor_about_failed_update", failing)
    errors = await _errors_for(name, lambda: notice.tell_conductor_detached("op"))
    assert (
        len(errors) == 1
        and f"Background task failed (task={name}" in errors[0]
        and "Traceback" in errors[0]
    ), errors


@pytest.mark.asyncio
async def test_a_failed_schedule_lapse_notice_is_logged_once(
    drained, monkeypatch
) -> None:
    from automation import update_failure_notice as notice

    name = notice._SCHEDULE_LAPSE_NOTICE

    async def failing(owner_id: str | None, summary: str, *, delivery_id: str) -> None:
        _fail(name)

    monkeypatch.setattr(notice, "tell_conductor_about_scheduled_lapse", failing)
    errors = await _errors_for(
        name, lambda: notice.tell_scheduled_lapse_detached("o", "s", delivery_id="d")
    )
    assert (
        len(errors) == 1
        and f"Background task failed (task={name}" in errors[0]
        and "Traceback" in errors[0]
    ), errors


@pytest.mark.asyncio
async def test_a_failed_restart_resume_is_logged_once(drained) -> None:
    from automation import restart_resumption

    name = restart_resumption._RESUME_THREAD

    async def failing(thread_id: str) -> object:
        _fail(name)

    errors = await _errors_for(
        name, lambda: restart_resumption.resume_threads_detached(["t"], failing)
    )
    assert (
        len(errors) == 1
        and f"Background task failed (task={name}" in errors[0]
        and "Traceback" in errors[0]
    ), errors
