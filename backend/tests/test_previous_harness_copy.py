"""An app update that moves a CLI's pin keeps the older verified copy running until the new one is here (#4902)."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import threading
import urllib.request

import pytest

from connections import PINNED_HARNESSES, pinned_harness, source_state
from tools import managed_runtime, previous_runtime

OLD, NEW = "2.1.9", "2.1.10"  # 9 sorts after 10 as text, so a text comparison would fail these
real_vendor_in_use = pinned_harness.vendor_in_use
ROOTED = ((managed_runtime, "installed_runtime_path"), (managed_runtime, "pinned_executable_path"),
          (managed_runtime, "remove_other_versions"), (managed_runtime, "ensure_runtime"),
          (previous_runtime, "usable_runtime_path"))


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def _archive(version: str) -> bytes:
    body = f"#!/bin/sh\necho {version}\n".encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        entry = tarfile.TarInfo("package/cli")
        entry.mode, entry.size = 0o755, len(body)
        archive.addfile(entry, io.BytesIO(body))
    return buffer.getvalue()


class Machine:
    """One computer's runtime folder, whose app build pins a version and whose network can fail."""

    def __init__(self, monkeypatch, root):
        self.root, self._monkeypatch, self.error = root, monkeypatch, None
        self.online = threading.Event()  # a download waits for this
        self.online.set()
        self._archives: dict[str, bytes] = {}
        monkeypatch.setattr(managed_runtime, "machine_key", lambda: "arm64")
        monkeypatch.setattr(managed_runtime, "macos_arch", lambda: "arm64")
        monkeypatch.setattr(urllib.request, "urlopen", self._open)
        for module, name in ROOTED:
            real = getattr(module, name)
            monkeypatch.setattr(module, name,
                                lambda kind, _real=real, **kwargs: _real(kind, **{**kwargs, "root": root}))

    def _open(self, request, *_args, **_kwargs):
        assert self.online.wait(timeout=10)
        if self.error is not None:
            raise self.error
        url = request if isinstance(request, str) else request.full_url
        return _Response(self._archives[url])

    def pin(self, vendor: str, version: str) -> None:
        """The app build now running wants this version."""
        payload = _archive(version)
        url = "https:" + f"//registry.test/{vendor}-{version}.tgz"
        self._archives[url] = payload
        pin = managed_runtime.RuntimePin(version, url, "", "tar.gz", "package/cli", hashlib.sha512(payload).hexdigest())
        self._monkeypatch.setitem(managed_runtime.RUNTIME_PINS, vendor, {"arm64": pin})

    def install(self, vendor: str, version: str):
        self.pin(vendor, version)
        return managed_runtime.ensure_runtime(vendor)

    def versions(self, vendor: str) -> list[str]:
        return sorted(entry.name for entry in (self.root / vendor).iterdir() if not entry.name.startswith("."))


@pytest.fixture
def machine(monkeypatch, tmp_path):
    return Machine(monkeypatch, tmp_path / "runtimes")


def _row(vendor: str) -> tuple[str, str]:
    from connections.models import get_connection

    row = get_connection(vendor)
    return row["status"], row["config"]["binary"]


@pytest.fixture
def updated(machine, monkeypatch, request, isolated_db):
    """An install that ran the old copy, just started on a build that pins the new one."""
    vendor = request.param
    old = machine.install(vendor, OLD)
    for other in PINNED_HARNESSES:
        if other != vendor:
            machine.install(other, OLD)
    source_state.record_install(vendor)
    machine.pin(vendor, NEW)
    refreshed: list[str] = []

    async def refresh(provider, **kwargs):
        refreshed.append(kwargs["binary"])

    monkeypatch.setattr("connections.harness_models.refresh_provider", refresh)
    monkeypatch.setattr("infra.state.ws.schedule_models_changed", lambda: None)
    monkeypatch.setattr("infra.unavailable_model_recovery.schedule_unavailable_model_recovery", lambda: None)
    monkeypatch.setattr(pinned_harness, "vendor_in_use", lambda *_a, **_k: True)
    monkeypatch.setattr(pinned_harness, "_installs", {})
    return machine, vendor, old, refreshed


both_vendors = pytest.mark.parametrize("updated", PINNED_HARNESSES, indirect=True)


@both_vendors
def test_a_timed_out_download_leaves_the_old_copy_running(updated):
    machine, vendor, old, _refreshed = updated
    machine.error = TimeoutError("timed out")

    source_state.record_install(vendor)  # what startup records before any download
    assert _row(vendor) == ("available", str(old))
    asyncio.run(pinned_harness.install_used_harnesses())

    assert managed_runtime.installed_runtime_path(vendor) is None
    assert _row(vendor) == ("available", str(old))
    assert old.is_file()


@both_vendors
def test_a_later_recheck_fetches_the_new_copy_and_moves_to_it(updated):
    machine, vendor, old, refreshed = updated
    machine.error = TimeoutError("timed out")
    asyncio.run(pinned_harness.install_used_harnesses())
    machine.error = None
    machine.online.clear()

    async def recheck():
        await source_state.check_harness_source(vendor)
        assert refreshed == [str(old)] and _row(vendor) == ("available", str(old))  # still downloading
        machine.online.set()
        await pinned_harness._installs[vendor]

    asyncio.run(recheck())

    new = managed_runtime.installed_runtime_path(vendor)
    assert new is not None and _row(vendor) == ("available", str(new))
    assert refreshed[-1] == str(new)


class _ExitedLogin:
    returncode = 0

    def __init__(self):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_eof()

    async def wait(self):
        return 0


@both_vendors
def test_signing_in_after_the_update_fetches_the_new_copy(updated, monkeypatch):
    """Nothing is fetched for a signed-out vendor, so the sign-in that puts it back in use has to start it."""
    from connections import account_controls
    from connections.vendor_accounts import add_account, get_account

    machine, vendor, old, refreshed = updated
    monkeypatch.setattr(pinned_harness, "vendor_in_use", real_vendor_in_use)
    monkeypatch.setattr("cli_location.service_binary", lambda *_a, **_k: None)

    async def signed_in(*_args):
        identity = {"account_fp": "synthetic"} if vendor == "codex" else {"email": "person@example.test", "org_id": "org"}
        return True, identity, None

    monkeypatch.setattr(account_controls, "_vendor_status", signed_in)
    account = add_account(vendor, "Work")
    asyncio.run(pinned_harness.install_used_harnesses())
    assert managed_runtime.installed_runtime_path(vendor) is None and _row(vendor) == ("available", str(old))

    async def sign_in():
        operation = account_controls.SignIn(account["id"], vendor, account["revision"], process=_ExitedLogin())
        await account_controls._hold(operation, account["source_home"], str(old))
        assert operation.status == "completed"
        await pinned_harness._installs[vendor]

    asyncio.run(sign_in())

    new = managed_runtime.installed_runtime_path(vendor)
    assert get_account(account["id"])["state"] == "signed_in"
    assert new is not None and _row(vendor) == ("available", str(new))
    assert refreshed == [str(old), str(new)]


@both_vendors
def test_the_old_copy_outlives_the_switch_until_the_next_start(updated):
    """A chat that began on the old copy resumes on its path, so nothing may delete it mid-run."""
    machine, vendor, old, _refreshed = updated

    asyncio.run(pinned_harness.install_used_harnesses())
    new = managed_runtime.installed_runtime_path(vendor)
    assert _row(vendor) == ("available", str(new))
    assert old.is_file()

    asyncio.run(pinned_harness.install_used_harnesses())  # the next start
    assert machine.versions(vendor) == [NEW] and new.is_file()


def test_the_newest_older_copy_is_the_one_used(machine):
    machine.install("claude-code", "2.0.30")
    previous = machine.install("claude-code", OLD)
    machine.pin("claude-code", NEW)
    assert previous_runtime.usable_runtime_path("claude-code") == previous


def test_a_newer_copy_is_not_used_after_the_pin_moves_back(machine):
    machine.install("claude-code", NEW)
    machine.pin("claude-code", OLD)
    assert previous_runtime.usable_runtime_path("claude-code") is None


def test_a_fresh_install_has_nothing_to_run_until_the_download_lands(machine):
    machine.pin("claude-code", NEW)
    assert previous_runtime.usable_runtime_path("claude-code") is None
    assert managed_runtime.ensure_runtime("claude-code") == previous_runtime.usable_runtime_path("claude-code")


def _edit_marker(install, **changes) -> None:
    marker = install / ".corsia-runtime.json"
    record = {**json.loads(marker.read_text()), **changes}
    install.chmod(0o755)
    marker.chmod(0o644)
    marker.write_text(json.dumps(record))


@pytest.mark.parametrize("damage", [
    lambda install: _edit_marker(install, version="2.1.8"),
    lambda install: _edit_marker(install, arch="x86_64"),
    lambda install: _edit_marker(install, kind="codex"),
    lambda install: _edit_marker(install, sha512=""),
    lambda install: _edit_marker(install, executable="../../../elsewhere"),
    lambda install: _edit_marker(install, executable=7),
    lambda install: _edit_marker(install, surprise="x"),
    lambda install: (install.chmod(0o755), (install / ".corsia-runtime.json").unlink()),
    lambda install: ((install / "package").chmod(0o755), (install / "package" / "cli").unlink()),
])
def test_an_older_copy_corsia_cannot_vouch_for_is_never_run(machine, damage):
    old = machine.install("claude-code", OLD)
    machine.pin("claude-code", NEW)
    assert previous_runtime.usable_runtime_path("claude-code") == old
    damage(old.parents[1])
    assert previous_runtime.usable_runtime_path("claude-code") is None
