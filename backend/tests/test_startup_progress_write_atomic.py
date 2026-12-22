"""The startup progress file is written atomically, flushed, and left clean on failure.

Pinning tests for ``startup_progress._write``: the bytes and the mode stay what
they are today, and a failed write leaves the previous file and no temporary
behind. Written against the unmodified module first, so the two cases that
describe the added durability fail before the change.
"""

from __future__ import annotations

import json
import os
import re
import stat

import pytest

import infra.fs_durability as fs_durability
import infra.startup_progress as startup_progress

# The update shell reads these three fields with this pattern; keep them first.
SHELL_PREFIX = re.compile(r'^\{"schema": 1, "pid": ([0-9]+), "seq": ([0-9]+), "phase": "([a-z_]+)"')


@pytest.fixture(autouse=True)
def stopped():
    """Publishing state is module-global; no test may leak it into the next."""
    startup_progress._state = None
    startup_progress._path = None
    startup_progress._last_write = 0.0
    yield
    startup_progress._state = None
    startup_progress._path = None
    startup_progress._last_write = 0.0


def publish(tmp_path) -> None:
    """Start publishing here and make one migration-count write."""
    startup_progress.begin(tmp_path)
    startup_progress.mark("migrating", done=1, total=2)


def test_a_write_publishes_the_same_bytes_at_the_same_mode(tmp_path):
    publish(tmp_path)
    target = startup_progress.path(tmp_path)
    text = target.read_text()
    assert SHELL_PREFIX.match(text), text
    # Exactly the bytes the module serializes, one trailing newline, no more.
    assert target.read_bytes() == (json.dumps(startup_progress._state) + "\n").encode("utf-8")
    assert text.endswith("}\n"), "the trailing newline the readers expect"
    # The mode is what an unqualified write_text gives under this umask.
    reference = tmp_path / "reference"
    reference.mkdir()
    (reference / "plain").write_text("x")
    assert stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE((reference / "plain").stat().st_mode)


def test_a_failed_write_keeps_the_previous_file_and_leaves_no_temporary(tmp_path, monkeypatch):
    publish(tmp_path)
    target = startup_progress.path(tmp_path)
    previous = target.read_bytes()
    assert previous, "the first write must have published something"

    def refuse(_source, _destination):
        raise OSError("rename refused")

    monkeypatch.setattr(os, "replace", refuse)
    startup_progress.mark("migrating", done=2, total=2)  # must not raise

    assert target.read_bytes() == previous, "a failed write changed the published file"
    assert startup_progress._state is None, "a failed write must stop publishing"
    leftovers = [entry.name for entry in tmp_path.iterdir() if entry.name != target.name]
    assert leftovers == [], f"a failed write left files behind: {leftovers}"


def test_one_write_flushes_the_file_and_its_folder(tmp_path, monkeypatch):
    startup_progress.begin(tmp_path)
    file_flushes: list[int] = []
    folder_flushes: list[int] = []
    # A folder flush is itself an ``os.fsync``, on a directory descriptor, so
    # the file-flush count has to exclude whatever runs inside one.
    inside_folder_flush = [False]
    real_fsync, real_fsync_directory = os.fsync, fs_durability.fsync_directory

    def counting_fsync(descriptor: int) -> None:
        if not inside_folder_flush[0]:
            file_flushes.append(descriptor)
        real_fsync(descriptor)

    def counting_directory_flush(path) -> None:
        folder_flushes.append(1)
        inside_folder_flush[0] = True
        try:
            real_fsync_directory(path)
        finally:
            inside_folder_flush[0] = False

    monkeypatch.setattr(os, "fsync", counting_fsync)
    monkeypatch.setattr(fs_durability, "fsync_directory", counting_directory_flush)

    startup_progress.mark("migrating", done=1, total=2)

    assert len(file_flushes) == 1, f"expected one file flush per write, saw {len(file_flushes)}"
    assert len(folder_flushes) == 1, f"expected one folder flush per write, saw {len(folder_flushes)}"