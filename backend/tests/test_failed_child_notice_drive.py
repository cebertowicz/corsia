"""Post-commit notice driving cannot replace an admission failure."""

import pytest

from infra.failed_child_admission import drive_failed_child
from infra.thread_input_types import FailedInputBatch
from infra.turn_admission_driver import drive_turn_admission


@pytest.mark.asyncio
async def test_notice_drive_refusal_does_not_raise(monkeypatch):
    async def refuse(_threads):
        raise RuntimeError('parent drive failed')

    monkeypatch.setattr('plans.public.drive_threads', refuse)
    await drive_failed_child((('parent',), False))


@pytest.mark.asyncio
async def test_notice_is_driven_even_if_broadcast_fails(monkeypatch):
    driven = []

    async def refuse(*_args):
        raise RuntimeError('broadcast failed')

    async def drive(threads):
        driven.extend(threads)

    monkeypatch.setattr('infra.turn_admission_driver.broadcast_message_rows', refuse)
    monkeypatch.setattr('plans.public.drive_threads', drive)
    failure = FailedInputBatch('worker', ('input',), 'admission failed', (('parent',), False))
    with pytest.raises(RuntimeError, match='broadcast failed'):
        await drive_turn_admission(failure)
    assert driven == ['parent']
