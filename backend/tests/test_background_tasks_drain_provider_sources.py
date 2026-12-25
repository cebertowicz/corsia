"""The shutdown drain ends the shared model-source recheck.

Each test starts the recheck through ``recheck_sources_once``, the entry point the
route and the agent tool use. The first holds ``_recheck`` open with a stand-in of
the same signature. The second runs the real recheck down the managed oMLX sweep
to a settled setup load failure, whose first-run notice the real
``deliver_to_thread`` drives inline; the drain cancels it after the claim and
before any provider write, and the next startup's recovery must claim it again.
"""

import asyncio
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from infra.background_tasks import drain, remaining
from llm.local_model import LocalModel
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, _tracked, drained  # noqa: F401  (fixtures)

RECHECK = "provider_sources:recheck"


@pytest.mark.asyncio
async def test_drain_cancels_the_shared_recheck(drained, monkeypatch) -> None:
    from api import provider_sources

    entered = asyncio.Event()

    async def blocking() -> None:  # the real _recheck takes no parameters
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(provider_sources, "_inflight", None)
    monkeypatch.setattr(provider_sources, "_recheck", blocking)
    callers = [asyncio.create_task(provider_sources.recheck_sources_once()) for _ in range(2)]
    await asyncio.wait_for(entered.wait(), _HANG_GUARD_SECONDS)
    rechecks = _tracked(RECHECK)
    assert rechecks == [provider_sources._inflight], f"shared rechecks the keeper tracks on this loop: {rechecks}"
    await drain()
    assert rechecks[0].cancelled(), "the shared recheck survived the drain"
    assert remaining() == 0
    # Each caller awaits the shared run through a shield, so the drain's cancel reaches it as CancelledError.
    outcomes = await asyncio.gather(*callers, return_exceptions=True)
    assert all(isinstance(outcome, asyncio.CancelledError) for outcome in outcomes), outcomes


# A drain cancel after the recheck's notice has claimed its input and before any
# provider write. Since #4410 a shutdown leaves that Turn running with its input
# queued, and the next startup's recovery claims it again.

THREAD = "drain-recheck-thread"
MODEL = LocalModel("test/qwen", 1024, 32768)
REFUSED = {"ok": False, "cause": "load_refused", "verdict": "no_memory", "ref": "local-1", "catalog_line": "Not loaded"}


@pytest.fixture
def conductor(isolated_db, monkeypatch, tmp_path):
    """The first-run conductor thread, with nothing broadcast.

    The real admission can make this worker's first ``import litellm`` (via the
    checkpoint-capacity token count), inside its write transaction. Unless the cost
    map is local, that import fetches it over the network, as ``main.py`` prevents.
    """
    from infra import state
    from infra.database import get_db
    from onboarding import local_download_wake

    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "true")
    monkeypatch.setattr("infra.config.STATE_ROOT", tmp_path)
    for name in ("broadcast_event", "broadcast_to_user", "broadcast_to_thread"):
        monkeypatch.setattr(state, name, lambda *_args: None)
    monkeypatch.setattr(state, "owner_broadcast", lambda *_args: lambda _frame: None)
    monkeypatch.setattr("infra.corsia_agent.get_corsia_agent", lambda: THREAD)
    monkeypatch.setattr(local_download_wake, "_first_run_rendered", lambda _thread_id: True)
    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
            (THREAD, "user-1", "anthropic/claude-3-5-sonnet", "t0", "t0"),
        )
        db.commit()
    finally:
        db.close()


def _failed_setup(monkeypatch) -> None:
    """A setup whose last step, the load, was refused, restored from its record as a restart does."""
    from llm import local_setup, local_setup_operation as records

    monkeypatch.setattr(local_setup, "_flight", local_setup._Flight())
    monkeypatch.setattr("infra.state.ws.schedule_models_changed", lambda: None)
    monkeypatch.setattr(local_setup, "_emit", lambda *_args, **_kwargs: None)
    operation = replace(records.Operation.for_model(MODEL, "setup", onboarding=True),
                        result=REFUSED, downloaded=True, notified=False)
    records.write(operation)
    local_setup.restore_terminal_flight(operation)


async def _own_server_reports_the_model_loaded(monkeypatch) -> None:
    """CORSIA's managed oMLX, whose status now lists the model; the only server swept.

    Only ``provider_sources``' own name for httpx is replaced, so the sweep's client
    answers from a mock transport and no other module's httpx changes.
    """
    from api import provider_sources
    from infra.db_async import run_in_db
    from llm import network_discovery as nd
    from llm.managed_omlx_binary import MANAGED_INSTANCE_ID

    await run_in_db(partial(nd.upsert_server, "omlx", MANAGED_INSTANCE_ID, "CORSIA", "127.0.0.1", 5200,
                            "online", kind="managed", source="corsia"))

    def status(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok", "loaded_models": [MODEL.model]}, request=request)

    def client(**kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(status), **kwargs)

    monkeypatch.setattr(provider_sources, "httpx", SimpleNamespace(AsyncClient=client))
    # The other checks the recheck gathers pass, so only the sweep does work.
    monkeypatch.setattr(provider_sources, "check_harness_source", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(provider_sources, "refresh_github_connection", lambda **_kwargs: True)


def _claim_state() -> tuple[tuple, list[str]]:
    """The (delivery_state, write_outcome, owned) every input shares, and every Turn's status.

    The notice's batch carries a context digest ahead of it; both must read the same.
    """
    from infra.database import get_db

    db = get_db()
    try:
        states = {tuple(row) for row in db.execute(
            "SELECT delivery_state,write_outcome,active_turn_id IS NOT NULL FROM messages "
            "WHERE thread_id=? AND input_order IS NOT NULL", (THREAD,),
        )}
        assert len(states) == 1, f"inputs disagree: {states}"
        (message,) = states
        turns = [str(row[0]) for row in db.execute(
            "SELECT status FROM active_turns WHERE thread_id=? ORDER BY turn_order", (THREAD,),
        )]
        return message, turns
    finally:
        db.close()


def _hold_after_claim(monkeypatch) -> asyncio.Event:
    """Hold the real drive after its claim and before any provider write."""
    reached = asyncio.Event()

    async def held(*_args, **_kwargs):
        reached.set()
        await asyncio.Event().wait()  # the drain cancels here: claimed, never written

    monkeypatch.setattr("infra.thread_execution._prepare_batch", held)
    return reached


async def _shut_down() -> None:
    """Forget the loop, stop Native owners and drain, in the order ``lifespan`` does."""
    from loguru import logger

    import infra.app_loop as app_loop
    from app_shutdown_native import shutdown_native_turns

    app_loop.capture(asyncio.get_running_loop())
    app_loop.clear()
    await shutdown_native_turns(logger)
    await drain()


@pytest.mark.asyncio
async def test_drain_cancel_after_the_recheck_notice_is_claimed_leaves_it_for_the_next_startup(
    conductor, drained, monkeypatch,  # noqa: F811
) -> None:
    """The real recheck, sweep, settle and ``deliver_to_thread``, cancelled after the claim.

    The managed sweep awaits ``record_reachable``, which awaits ``settle_load_failure``,
    which awaits the first-run notice; ``deliver_to_thread`` drives the claimed batch
    inline. So the drain's cancel lands inside the shared recheck task.
    """
    import infra.app_loop as app_loop
    from api import provider_sources
    from infra.db_async import run_in_db
    from infra.thread_recovery import recover_threads
    from llm import local_setup, local_setup_operation as records
    from onboarding.local_download_wake import resume_pending_local_download

    monkeypatch.setattr(provider_sources, "_inflight", None)
    _failed_setup(monkeypatch)
    await _own_server_reports_the_model_loaded(monkeypatch)
    reached = _hold_after_claim(monkeypatch)

    caller = asyncio.create_task(provider_sources.recheck_sources_once())
    await asyncio.wait_for(reached.wait(), _HANG_GUARD_SECONDS)
    assert _claim_state() == (("queued", None, True), ["running"])
    (recheck,) = _tracked(RECHECK)
    await _shut_down()

    assert recheck.cancelled(), "the shared recheck survived the drain"
    assert remaining() == 0
    assert isinstance((await asyncio.gather(caller, return_exceptions=True))[0], asyncio.CancelledError)
    # The setup settled before the notice, and the notice was never marked delivered.
    assert local_setup.setup_status()["state"] == "ready"
    assert records.read().result["ok"] is True and records.read().notified is False
    assert _claim_state() == (("queued", None, True), ["running"])

    app_loop.capture(asyncio.get_running_loop())  # stands in for the new process
    recovered = await run_in_db(partial(
        recover_threads, boot_epoch="next-boot", recovered_at="t9", successor_id=lambda _thread: "next-turn",
    ))
    assert _claim_state() == (("queued", None, True), ["error", "running"])
    assert [settled.successor.turn_id for settled in recovered.settlements] == ["next-turn"]

    # The next startup also flushes the un-notified record; its delivery id finds the claimed original.
    assert _notice_inputs() == 1
    await asyncio.wait_for(resume_pending_local_download(), _HANG_GUARD_SECONDS)
    assert _notice_inputs() == 1, "the startup flush sent the notice a second time"


def _notice_inputs() -> int:
    """Input rows carrying the local-download notice (admission also queues a context digest)."""
    from infra.database import get_db

    db = get_db()
    try:
        return int(db.execute(
            "SELECT COUNT(*) FROM messages WHERE thread_id=? AND input_order IS NOT NULL "
            "AND json_extract(metadata, '$.event_type')='onboarding.local_download'", (THREAD,),
        ).fetchone()[0])
    finally:
        db.close()


@pytest.mark.asyncio
async def test_an_incomplete_recheck_fails_the_caller_and_logs_no_task_failure(
    isolated_db, drained, monkeypatch,  # noqa: F811
) -> None:
    """An incomplete check is an ordinary result: the caller gets the safe error, the keeper no ERROR."""
    from loguru import logger

    from api import provider_sources

    monkeypatch.setattr(provider_sources, "_inflight", None)
    monkeypatch.setattr(provider_sources.network_discovery, "get_servers", lambda: [])
    monkeypatch.setattr(provider_sources, "check_harness_source", AsyncMock(return_value={"ok": False}))
    monkeypatch.setattr(provider_sources, "refresh_github_connection", lambda **_kwargs: True)
    errors: list[str] = []
    sink = logger.add(lambda message: errors.append(str(message)), level="ERROR")
    try:
        with pytest.raises(provider_sources.SourceChecksIncomplete):
            await provider_sources.recheck_sources_once()
        recheck = provider_sources._inflight
        assert recheck is not None and recheck.done() and not recheck.cancelled()
        await asyncio.sleep(0)  # the keeper's done callback runs on the next loop pass
    finally:
        logger.remove(sink)
    assert recheck.exception() is None
    assert not [line for line in errors if "Background task failed" in line], errors
