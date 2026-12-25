"""The supervisor's spawn record: which build it started, and which process, even after the system clock changes."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess

import psutil
import pytest

from llm.providers import omlx_process as process


def test_a_stamped_record_names_the_build_and_an_unmanaged_one_records_nothing(tmp_path):
    process.write_pid(tmp_path, "seat", os.getpid(), omlx_version="0.7.3")

    assert process.recorded_omlx_version(tmp_path, "seat") == "0.7.3"

    process.write_pid(tmp_path, "unmanaged", os.getpid())  # a person's server records no build
    assert process.recorded_omlx_version(tmp_path, "unmanaged") is None
    assert process.recorded_omlx_version(tmp_path, "no-such-server") is None


@pytest.fixture
def server():
    proc = subprocess.Popen(["sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    yield proc
    if proc.poll() is None:
        proc.kill()
    proc.wait()


@pytest.fixture
def move_clock(monkeypatch):
    """Move the clock since psutil was loaded: the boot time, a wall-clock value, moves with it."""
    boot_time = psutil.boot_time()

    def move(seconds: float) -> None:
        monkeypatch.setattr(psutil._psplatform, "boot_time", lambda: boot_time + seconds)

    move(0)
    return move


# A CORSIA that loaded psutil after the change sees no change, so (2, 0) is a record read after CORSIA restarts.
@pytest.mark.parametrize(("written", "read"), [(0, 2), (0, -2), (2, 0), (-2, 0)])
def test_a_clock_change_does_not_lose_the_running_server(tmp_path, server, move_clock, written, read):
    move_clock(written)
    process.write_pid(tmp_path, "seat", server.pid)
    before = psutil.Process(server.pid).create_time()

    move_clock(read)

    assert psutil.Process(server.pid).create_time() != before  # what the record used to rely on
    assert process.read_pid(tmp_path, "seat") == server.pid
    assert process.is_recorded_process(tmp_path, server.pid)


def test_stop_ends_the_server_after_a_clock_change(tmp_path, server, move_clock, monkeypatch):
    from llm.providers import omlx_supervisor as supervisor

    monkeypatch.setattr(supervisor, "RUNTIME_DIR", tmp_path)
    supervisor._write_pid("ns-clock", server.pid)
    move_clock(2)

    result = asyncio.run(supervisor.stop_server({"server_id": "ns-clock"}))

    assert result["ok"] is True
    assert not result.get("already_stopped")
    assert not psutil.pid_exists(server.pid) or server.wait(timeout=2) is not None


def test_start_finds_its_own_server_after_a_clock_change(tmp_path, server, move_clock, monkeypatch):
    from llm.providers import omlx_supervisor as supervisor

    async def ready(*_args, **_kwargs):
        return None

    monkeypatch.setattr(supervisor, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(supervisor, "_port_owner_pid", lambda _host, _port: server.pid)
    monkeypatch.setattr(supervisor, "_confirm_ready", ready)
    monkeypatch.setattr(supervisor, "_is_managed_omlx_server", lambda _sid: False)
    supervisor._write_pid("ns-clock", server.pid)
    move_clock(-2)

    result = asyncio.run(supervisor._start_server(
        {"server_id": "ns-clock", "host": "127.0.0.1", "port": 5200}, "ns-clock", require_preload=False))

    assert result["ok"] is True
    assert result["already_running"] is True
    assert result["pid"] == server.pid


def _rewrite(folder, change) -> None:
    path = process.pid_path(folder, "seat")
    record = json.loads(path.read_text())
    change(record)
    path.write_text(json.dumps(record))


def test_a_reused_process_id_is_not_the_recorded_server(tmp_path, server):
    process.write_pid(tmp_path, "seat", server.pid)
    _rewrite(tmp_path, lambda record: record.update(started=record["started"] - 1))

    assert process.read_pid(tmp_path, "seat") is None
    assert not process.pid_path(tmp_path, "seat").exists()


def _older_build_record(folder, pid) -> None:
    process.write_pid(folder, "seat", pid, omlx_version="0.8.8")
    _rewrite(folder, lambda record: record.pop("started"))


@pytest.mark.parametrize("seconds", [2, -2])
def test_a_server_that_ran_through_the_update_survives_a_later_clock_change(
        tmp_path, server, move_clock, monkeypatch, seconds):
    from llm.providers import omlx_supervisor as supervisor

    monkeypatch.setattr(supervisor, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(supervisor, "_resolve_endpoint_via_freshness", lambda _cfg: (None, None))
    _older_build_record(tmp_path, server.pid)

    assert supervisor.reconcile({"server_id": "seat"})["adopted"] is True  # what startup does
    move_clock(seconds)

    assert process.read_pid(tmp_path, "seat") == server.pid
    assert process.recorded_omlx_version(tmp_path, "seat") == "0.8.8"


def test_an_older_record_that_cannot_be_updated_still_finds_the_server(tmp_path, server, monkeypatch, caplog):
    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(process, "write_atomic", full_disk)
    _older_build_record(tmp_path, server.pid)

    assert process.read_pid(tmp_path, "seat") == server.pid
    assert process.pid_path(tmp_path, "seat").exists()
    assert "could not be updated" in caplog.text


def test_an_older_record_of_another_process_is_rejected(tmp_path, server):
    _older_build_record(tmp_path, server.pid)
    _rewrite(tmp_path, lambda record: record.update(create_time=record["create_time"] - 1))

    assert process.read_pid(tmp_path, "seat") is None
    assert not process.pid_path(tmp_path, "seat").exists()
