"""CORSIA's managed oMLX asks every request for its key, on a new install and on one set up earlier."""

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest

from llm.omlx_release import OMLX_VERSION
from llm.providers import omlx_restart
from llm.providers import omlx_supervisor as sup
from omlx_admin_fixtures import CFG, KEY, OTHER_KEY, omlx  # noqa: F401

SETTINGS = "http://127.0.0.1:8000/admin/api/global-settings"


@pytest.fixture
def managed(tmp_path, monkeypatch):
    """A managed server's supervisor with the process, database and key store stood in for."""
    server = SimpleNamespace(managed=True, key=KEY, running_pid=None, alive=[])

    async def healthy(*_args, **_kwargs):
        return "healthy"

    monkeypatch.setattr(sup, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(sup, "_is_managed_omlx_server", lambda _sid: server.managed)
    monkeypatch.setattr(sup, "_managed_bind_host", lambda: "127.0.0.1")
    monkeypatch.setattr(sup, "_managed_launch_settings", lambda settings: settings)
    monkeypatch.setattr(sup, "_resolve_settings", lambda _cfg: {})
    monkeypatch.setattr(sup, "_read_pid", lambda *_args, **_kwargs: server.running_pid)
    monkeypatch.setattr(sup, "_process_alive", lambda _pid: True)
    monkeypatch.setattr(sup, "_port_owner_pid", lambda *_args: server.running_pid)
    monkeypatch.setattr(sup, "_spawn_process", lambda *_args: SimpleNamespace(pid=12345))
    monkeypatch.setattr(sup, "_wait_for_healthy", healthy)
    monkeypatch.setattr(sup, "_mark_endpoint_alive", lambda sid, *_args: server.alive.append(sid))
    monkeypatch.setattr(sup, "upsert_endpoint", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(sup, "watch", lambda *_args: None)
    monkeypatch.setattr(sup.process, "managed_omlx_install_error", lambda: None)
    monkeypatch.setattr(sup.process, "managed_omlx_executable", lambda: "/fake/omlx")
    monkeypatch.setattr("infra.key_store_servers.resolve_server", lambda _sid: server.key)
    monkeypatch.setattr("llm.providers.omlx_endpoints._resolve_endpoint", lambda _cfg: ("127.0.0.1", 8000))
    return server


def _start() -> dict:
    return asyncio.run(sup.start_server({k: CFG[k] for k in ("server_id", "host", "port")}))


def _status_without_a_key() -> int:
    async def read() -> int:
        async with httpx.AsyncClient() as client:
            return (await client.get(SETTINGS)).status_code

    return asyncio.run(read())


@pytest.mark.parametrize("running_pid", [None, 4321], ids=["started", "already running"])
def test_a_server_set_up_earlier_asks_for_its_key_once_corsia_has_it_up(managed, omlx, running_pid):  # noqa: F811
    omlx.skip = True
    managed.running_pid = running_pid
    assert _status_without_a_key() == 200

    assert _start()["ok"] is True

    assert _status_without_a_key() == 401
    assert omlx.writes("/global-settings") == [{"skip_api_key_verification": False}]


def test_a_restart_after_a_crash_asks_for_the_key_too(managed, omlx):  # noqa: F811
    omlx.skip = True
    assert asyncio.run(sup._start_recovery({k: CFG[k] for k in ("server_id", "host", "port")}))["ok"] is True
    assert _status_without_a_key() == 401


def test_a_start_that_could_not_change_the_setting_still_runs_and_the_next_one_changes_it(managed, omlx, caplog):  # noqa: F811
    omlx.skip = True
    managed.key = OTHER_KEY  # oMLX refuses this sign-in
    with caplog.at_level(logging.WARNING):
        assert _start()["ok"] is True
    assert managed.alive == [CFG["server_id"]]
    assert _status_without_a_key() == 200
    assert "key check" in caplog.text
    assert KEY not in caplog.text and OTHER_KEY not in caplog.text

    managed.key = KEY
    assert _start()["ok"] is True
    assert _status_without_a_key() == 401


def test_the_persons_own_server_is_never_changed(managed, omlx):  # noqa: F811
    omlx.skip = True
    managed.managed = False
    managed.running_pid = 4321
    assert _start()["ok"] is True
    assert omlx.requests == []


@pytest.mark.parametrize(
    ("recorded", "state", "reason"),
    [("0.7.1rc1", "busy", "busy"), ("0.7.1rc1", "unreadable", "not_idle"), (OMLX_VERSION, "idle", "already_current")],
)
def test_a_server_found_running_asks_for_its_key_when_it_is_not_replaced(
    managed, omlx, monkeypatch, recorded, state, reason,  # noqa: F811
):
    async def omlx_state(_sid, *, reads):
        return state

    omlx.skip = True
    sid = CFG["server_id"]
    monkeypatch.setattr(sup, "_life", {sid: omlx_restart.Life()})
    monkeypatch.setattr("llm.providers.omlx_process.recorded_omlx_version", lambda *_args: recorded)
    monkeypatch.setattr("llm.network_discovery.get_loaded_model_ids", lambda _sid: set())
    monkeypatch.setattr("infra.carry_in_capacity.omlx_state", omlx_state)
    monkeypatch.setattr(omlx_restart, "emit", lambda *_args, **_kwargs: None)

    async def found_running() -> dict:
        return await sup.schedule_startup_upgrade(sid)

    assert asyncio.run(found_running()) == {"restarted": False, "reason": reason}
    assert _status_without_a_key() == 401


def test_a_server_turned_off_but_still_running_asks_for_its_key_and_is_not_replaced(managed, omlx, monkeypatch):  # noqa: F811
    from llm.managed_omlx_binary import MANAGED_INSTANCE_ID
    from llm.providers import omlx_startup

    sid = CFG["server_id"]
    row = {"id": sid, "provider": "omlx", "kind": "managed", "source": "corsia",
           "instance_id": MANAGED_INSTANCE_ID, "status": "disabled"}
    omlx.skip = True
    monkeypatch.setattr("llm.network_discovery.get_servers", lambda: [row])
    monkeypatch.setattr(omlx_startup, "_reconcile_servers", lambda *_args: {sid: 4321})
    monkeypatch.setattr(sup, "schedule_startup_upgrade", lambda _sid: pytest.fail("a server turned off was replaced"))

    async def start_corsia() -> None:
        task = await omlx_startup.adopt_and_upgrade(logging.getLogger("test"))
        assert task is not None
        await task

    asyncio.run(start_corsia())
    assert _status_without_a_key() == 401
