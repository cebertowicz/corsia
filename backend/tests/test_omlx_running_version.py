"""The server list names the build CORSIA's own oMLX is running next to the one this app ships (#3808)."""

from __future__ import annotations

import os

import pytest

from api.network_servers import list_servers
from llm.managed_omlx_binary import MANAGED_INSTANCE_ID
from llm.network_discovery import upsert_server
from llm.omlx_release import OMLX_VERSION
from llm.providers import omlx_process as process


@pytest.fixture
def servers(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setattr("infra.config.RUNTIME_DIR", tmp_path)
    own = upsert_server("omlx", MANAGED_INSTANCE_ID, "CORSIA", "127.0.0.1", 9, "online", source="corsia")
    person = upsert_server("omlx", "person-fixture", "Studio", "192.0.2.10", 8000, "online")
    return tmp_path, own, person


async def _rows() -> dict[str, dict]:
    return {row["id"]: row for row in (await list_servers())["servers"]}


async def test_running_matches_the_bundled_build(servers):
    runtime, own, _ = servers
    process.write_pid(runtime, own, os.getpid(), omlx_version=OMLX_VERSION)

    assert (await _rows())[own]["omlx_version"] == {"running": OMLX_VERSION, "bundled": OMLX_VERSION}


async def test_an_adopted_older_server_reads_as_different(servers):
    runtime, own, _ = servers
    process.write_pid(runtime, own, os.getpid(), omlx_version="0.8.4")

    assert (await _rows())[own]["omlx_version"] == {"running": "0.8.4", "bundled": OMLX_VERSION}


async def test_an_unreadable_record_says_unknown_and_a_persons_server_gets_no_field(servers):
    runtime, own, person = servers
    rows = await _rows()
    assert rows[own]["omlx_version"] == {"running": None, "bundled": OMLX_VERSION}  # no spawn record

    process.write_pid(runtime, own, os.getpid())  # a record from before the build field
    assert (await _rows())[own]["omlx_version"]["running"] is None
    assert "omlx_version" not in rows[person]
