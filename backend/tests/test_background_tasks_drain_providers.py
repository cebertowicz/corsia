"""The shutdown drain ends the Providers lane's detached model load and pinned-harness install.

Each test starts the work through the entry point production uses, holds its body
open, and requires the drain to find and cancel it. The
``api/provider_sources.py`` recheck and the network discovery names are deferred
to #4406; the recheck can drive a turn inside its own task.
"""

import asyncio

import pytest
from test_local_model_load import SERVER, SERVER_KEY, Seat, _target

from infra.background_tasks import background_tasks, drain, remaining
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401  (fixtures)


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


@pytest.fixture
def seat(monkeypatch, tmp_path):
    """One oMLX seat on a disposable database, with the load module's holders replaced."""
    from llm import local_model_load

    monkeypatch.setattr(local_model_load, "_SEAT_LOCKS", {})
    monkeypatch.setattr(local_model_load, "_LOADS", {})
    return Seat(monkeypatch, tmp_path)


@pytest.fixture
def parked_load(monkeypatch, seat):
    """oMLX's explicit load, parked where the real ``_load`` waits on its HTTP POST.

    The stand-ins take the replaced functions' real signatures; the loaded-model
    notify stays real, so a test can prove a cancelled load never records itself.
    """
    entered = asyncio.Event()

    async def load_model(cfg: dict, model_key: str, **_opts) -> dict:
        assert cfg == {"server_id": SERVER}
        entered.set()
        await asyncio.Event().wait()
        return {"ok": True}

    async def read_loaded(cfg: dict):
        return [{"identifier": name} for name in seat.loaded]

    monkeypatch.setattr("llm.providers.omlx_lifecycle.load_model", load_model)
    monkeypatch.setattr("llm.providers.omlx_lifecycle.read_loaded", read_loaded)
    return entered


@pytest.mark.asyncio
async def test_drain_cancels_an_in_flight_local_model_load(drained, seat, parked_load) -> None:
    from llm.local_model_load import ensure_loaded

    seat.model("target", 10)
    send = asyncio.create_task(ensure_loaded(_target()))
    await asyncio.wait_for(parked_load.wait(), _HANG_GUARD_SECONDS)
    loads = _tracked("local_model_load:load")
    assert len(loads) == 1, f"model loads the keeper tracks on this loop: {loads}"
    await drain()
    assert loads[0].cancelled(), "the in-flight model load survived the drain"
    assert remaining() == 0
    await asyncio.gather(send, return_exceptions=True)  # the shielded caller ends with the load


@pytest.mark.asyncio
async def test_drain_cancelling_an_in_flight_load_leaves_the_loaded_cache_unclaimed(
    drained, seat, parked_load,
) -> None:
    """The drain cuts the load inside oMLX's load call: nothing is recorded loaded afterwards.

    oMLX may still finish server-side; the health sweep's next pass re-reads the seat
    (``record_reachable`` replaces the observed set), so the stale cache repairs itself.
    """
    from llm import local_model_load
    from llm.local_model_load import ensure_loaded

    seat.model("target", 10)
    send = asyncio.create_task(ensure_loaded(_target()))
    await asyncio.wait_for(parked_load.wait(), _HANG_GUARD_SECONDS)
    (load,) = _tracked("local_model_load:load")
    await drain()
    assert load.cancelled(), "the in-flight model load survived the drain"
    # The real notify never ran, and the keyed registry forgot the cancelled task.
    assert "target" not in seat.loaded, "a cancelled load recorded itself loaded"
    assert SERVER_KEY not in local_model_load._LOADS
    assert remaining() == 0
    await asyncio.gather(send, return_exceptions=True)


@pytest.mark.asyncio
async def test_drain_cancels_a_pinned_harness_install(drained, isolated_db, monkeypatch) -> None:
    """The re-check's starter drops the task (``connections/source_state.py:171``); the drain ends it.

    A cancel cannot stop the install thread itself; that is unchanged. The row stays
    ``not_installed`` and the next start's ``install_used_harnesses`` tries again.
    """
    import connections
    from connections import pinned_harness
    from connections.source_state import check_harness_source

    monkeypatch.setattr(pinned_harness, "_installs", {})
    monkeypatch.setattr("tools.managed_runtime.installed_runtime_path", lambda vendor: None)
    monkeypatch.setattr(connections, "resolve_builtin_binary", lambda provider, *, db=None: ({}, None))
    started: asyncio.Queue[str] = asyncio.Queue()

    async def parking_install(vendor: str) -> bool:
        started.put_nowait(vendor)
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(pinned_harness, "install_if_used", parking_install)

    await check_harness_source("claude-code")  # the fire-and-forget starter, result dropped
    await asyncio.wait_for(started.get(), _HANG_GUARD_SECONDS)
    installs = _tracked("pinned_harness:install_then_check:claude-code")
    assert len(installs) == 1, f"pinned-harness installs the keeper tracks on this loop: {installs}"
    await drain()
    assert installs[0].cancelled(), "the pinned-harness install survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancelling_an_install_after_the_row_lands_keeps_the_row(
    drained, isolated_db, monkeypatch,
) -> None:
    """The install task records the installed copy; the drain then ends the task.

    The re-check that started it has already recorded ``not_installed``, so an available
    row can only be the task's own write. The stand-in holds the refresh open inside the
    task; in production each account's refresh is its own task, which the refresh
    shutdown step ends before the drain runs.
    """
    import connections
    from connections import pinned_harness, stored_binary
    from connections.models import ConnectionStatus, get_connection
    from connections.source_state import check_harness_source

    binary_path = "/opt/test/claude-code"
    copy_landed = asyncio.Event()
    refreshing = asyncio.Event()

    async def install(vendor: str) -> bool:
        await copy_landed.wait()
        return True

    async def parked_refresh(provider, *, reason, harness_version=None, db=None,
                             binary=None, account_id=None, expected_receipt=None):
        refreshing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(pinned_harness, "_installs", {})
    monkeypatch.setattr("tools.managed_runtime.installed_runtime_path", lambda vendor: None)
    monkeypatch.setattr(connections, "resolve_builtin_binary",
                        lambda provider, *, db=None: ({}, binary_path if copy_landed.is_set() else None))
    monkeypatch.setattr(pinned_harness, "install_if_used", install)
    monkeypatch.setattr("connections.harness_models.refresh_provider", parked_refresh)

    await check_harness_source("claude-code")  # the fire-and-forget starter, result dropped
    assert get_connection("claude-code")["status"] == ConnectionStatus.NOT_INSTALLED
    copy_landed.set()
    await asyncio.wait_for(refreshing.wait(), _HANG_GUARD_SECONDS)
    installs = _tracked("pinned_harness:install_then_check:claude-code")
    assert len(installs) == 1, f"pinned-harness installs the keeper tracks on this loop: {installs}"
    await drain()
    assert installs[0].cancelled(), "the install task survived the drain"
    row = get_connection("claude-code")
    assert row["status"] == ConnectionStatus.AVAILABLE, f"the task's own row write is missing: {row}"
    assert row["config"]["binary"] == stored_binary("claude-code", binary_path)
    assert remaining() == 0
