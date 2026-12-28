"""The log line for a lost oMLX cache says what the restart is about to erase, and never holds the restart up."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from llm.providers import omlx_cache_loss
from test_omlx_cache_loss import GB, _server_says

STARTED = 1767225600.0  # 2026-01-01T00:00:00+00:00


@pytest.fixture(autouse=True)
def _mac(monkeypatch, tmp_path):
    """One external drive, and the record of the process CORSIA started."""
    monkeypatch.setattr("infra.config.RUNTIME_DIR", tmp_path)
    _mounted(monkeypatch, "/", "/Volumes/Models", "/Volumes/Models/other")
    _spawned(tmp_path, 4242)


def _mounted(monkeypatch, *paths: str) -> None:
    mounts = [SimpleNamespace(mountpoint=path) for path in paths]
    monkeypatch.setattr(omlx_cache_loss.psutil, "disk_partitions", lambda all: mounts)


def _spawned(runtime_dir, pid: int, created: float = STARTED) -> None:
    (runtime_dir / "omlx-seat.pid").write_text(json.dumps({"pid": pid, "create_time": created}))


@pytest.mark.parametrize(("folder", "mount"), [
    ("/Volumes/Models/cache", "/Volumes/Models"),
    ("/volumes/MODELS/cache", "/Volumes/Models"),  # macOS opens the same folder under either spelling
    ("/Volumes/Models 1/cache", "/"),  # made again on the startup drive while the drive has another name
])
def test_the_mount_is_the_one_the_folder_is_on(folder, mount):
    assert omlx_cache_loss._mount_of(folder) == mount


def test_an_accented_drive_name_matches_in_either_form(monkeypatch):
    _mounted(monkeypatch, "/", "/Volumes/Mode\u0301les")
    assert omlx_cache_loss._mount_of("/Volumes/Mod\u00e9les/cache") == "/Volumes/Mode\u0301les"


async def test_a_loss_names_the_mount_and_the_process(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    assert await omlx_cache_loss.cache_out_of_reach("seat")
    assert ("finds 0 to 0; folder /cache is on the drive mounted at /; "
            "process 4242 started 2026-01-01T00:00:00+00:00") in caplog.text


async def test_a_process_replaced_during_the_check_is_not_blamed(monkeypatch, tmp_path, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    from llm.providers import omlx_settings
    answer = omlx_settings.get_settings

    async def replaced_meanwhile(cfg):
        _spawned(tmp_path, 5353, STARTED + 60)
        return await answer(cfg)

    monkeypatch.setattr(omlx_settings, "get_settings", replaced_meanwhile)
    assert await omlx_cache_loss.cache_out_of_reach("seat")
    assert ("process 4242 started 2026-01-01T00:00:00+00:00, now "
            "5353 started 2026-01-01T00:01:00+00:00") in caplog.text


@pytest.mark.parametrize(("record", "reason"), [
    (None, "FileNotFoundError"),
    ("4242", "TypeError"),  # an older build's record: only a number
    ('{"pid": 4242}', "KeyError"),
    ('{"pid": 4242, "create_time": 1e100}', "Error"),  # no such date
    ('{"pid": 4242, "create_time": NaN}', "ValueError"),
])
async def test_a_failed_lookup_says_why_and_the_loss_stands(monkeypatch, tmp_path, caplog, record, reason):
    def refused(all):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(omlx_cache_loss.psutil, "disk_partitions", refused)
    path = tmp_path / "omlx-seat.pid"
    path.unlink() if record is None else path.write_text(record)
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    assert await omlx_cache_loss.cache_out_of_reach("seat")
    assert "mounted at unknown (PermissionError(1, 'Operation not permitted'))" in caplog.text
    process = caplog.text.split("; process ")[1]
    assert process.startswith("unknown (") and reason in process


async def test_a_cache_that_is_not_lost_logs_the_line_as_before(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=490 * GB, free=[980 * GB, 980 * GB])
    with caplog.at_level("INFO"):
        assert not await omlx_cache_loss.cache_out_of_reach("seat")
    assert "reuses little of its cache" in caplog.text and "mounted at" not in caplog.text
