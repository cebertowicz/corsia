"""The device identity and API token writers flush the file and its folder before returning."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from infra.api_token_file import api_token_file, write_secret_file
from infra.devices_identity import ensure_host_key

pytestmark = pytest.mark.skipif(sys.platform.startswith("win"), reason="folders are not flushed on Windows")


@pytest.fixture
def flushed(monkeypatch) -> list[int]:
    """Record the inode of every descriptor passed to os.fsync."""
    inodes: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(descriptor: int) -> None:
        inodes.append(os.fstat(descriptor).st_ino)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    return inodes


def _flushed_with_folder(path: Path, inodes: list[int]) -> bool:
    return path.stat().st_ino in inodes and path.parent.stat().st_ino in inodes


def test_the_api_token_and_its_folder_are_flushed(tmp_path, flushed) -> None:
    target = api_token_file(tmp_path)

    write_secret_file(target, "value")

    assert target.read_text() == "value"
    assert _flushed_with_folder(target, flushed)


def test_a_new_host_key_and_certificate_and_their_folder_are_flushed(tmp_path, flushed) -> None:
    key_path, cert_path = ensure_host_key(tmp_path)

    assert _flushed_with_folder(key_path, flushed)
    assert _flushed_with_folder(cert_path, flushed)


def test_a_repaired_certificate_is_flushed(tmp_path, flushed) -> None:
    key_path, cert_path = ensure_host_key(tmp_path)
    cert_path.unlink()
    flushed.clear()

    ensure_host_key(tmp_path)

    assert key_path.exists() and _flushed_with_folder(cert_path, flushed)
