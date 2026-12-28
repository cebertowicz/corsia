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
    """A drive mounted under another name, and the record of the process CORSIA started."""
    monkeypatch.setattr("infra.config.RUNTIME_DIR", tmp_path)
    mounts = [SimpleNamespace(mountpoint=path) for path in ("/", "/Volumes/Models 1")]
    monkeypatch.setattr(omlx_cache_loss.psutil, "disk_partitions", lambda all: mounts)
    _spawned(tmp_path, 4242)


def _spawned(runtime_dir, pid: int, created: float = STARTED) -> None:
    (runtime_dir / "omlx-seat.pid").write_text(json.dumps({"pid": pid, "create_time": created}))


async def test_a_loss_gives_the_folder_the_process_and_the_mounts(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    assert await omlx_cache_loss.cache_out_of_reach("seat")
    assert ("finds 0 to 0; folder /cache; process on record 4242 started 2026-01-01T00:00:00+00:00; "
            "mounts /, /Volumes/Models 1") in caplog.text


async def test_a_record_that_changed_during_the_check_is_given_twice(monkeypatch, tmp_path, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=0, free=[980 * GB, 980 * GB])
    from llm.providers import omlx_settings
    answer = omlx_settings.get_settings

    async def replaced_meanwhile(cfg):
        _spawned(tmp_path, 5353, STARTED + 60)
        return await answer(cfg)

    monkeypatch.setattr(omlx_settings, "get_settings", replaced_meanwhile)
    assert await omlx_cache_loss.cache_out_of_reach("seat")
    assert ("process on record 4242 started 2026-01-01T00:00:00+00:00 before this check, "
            "5353 started 2026-01-01T00:01:00+00:00 after it; mounts") in caplog.text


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
    assert "mounts unknown (PermissionError(1, 'Operation not permitted'))" in caplog.text
    process = caplog.text.split("; process on record ")[1].split("; mounts ")[0]
    assert process.startswith("unknown (") and reason in process


async def test_a_cache_that_is_not_lost_logs_the_line_as_before(monkeypatch, caplog):
    _server_says(monkeypatch, listed=490 * GB, found=490 * GB, free=[980 * GB, 980 * GB])
    with caplog.at_level("INFO"):
        assert not await omlx_cache_loss.cache_out_of_reach("seat")
    assert "reuses little of its cache" in caplog.text and "mounts" not in caplog.text
