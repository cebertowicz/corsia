from __future__ import annotations

import subprocess
import threading
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _real_install_environment(monkeypatch):
    """Keep production-path tests independent of the suite-wide test-mode default."""
    monkeypatch.delenv("CORSIA_TEST_MODE", raising=False)


def _status(monkeypatch, replies, fetch_error=None):
    from infra import update_status as mod

    mod.invalidate_cache()

    def fake_git(args, timeout=30):
        key = tuple(args)
        if fetch_error is not None and key[0] == "fetch":
            raise fetch_error
        if key not in replies:
            raise RuntimeError(f"unexpected git call: {key}")
        return replies[key]

    monkeypatch.setattr(mod, "_git", fake_git)
    return mod


_ON_BRANCH = {
    ("symbolic-ref", "--quiet", "HEAD"): "refs/heads/dev",
    ("rev-parse", "HEAD"): "a" * 40,
    ("fetch", "--quiet", "origin", "refs/heads/dev"): "",
    ("rev-parse", "origin/dev"): "b" * 40,
    ("rev-list", "--left-right", "--count", "HEAD...origin/dev"): "0\t3",
}


def test_reports_available_when_remote_is_ahead(monkeypatch):
    mod = _status(monkeypatch, _ON_BRANCH)
    status = mod.update_status(force=True)

    assert status.available is True
    assert status.commits_behind == 3
    assert status.branch == "dev"
    assert status.error is None


def test_reports_up_to_date_when_shas_match(monkeypatch):
    replies = dict(_ON_BRANCH)
    replies[("rev-parse", "origin/dev")] = "a" * 40
    replies[("rev-list", "--left-right", "--count", "HEAD...origin/dev")] = "0\t0"
    mod = _status(monkeypatch, replies)

    status = mod.update_status(force=True)

    assert status.available is False
    assert status.commits_behind == 0


def test_unreachable_remote_is_unknown_not_up_to_date(monkeypatch):
    # A failed fetch must never render as "up to date" — that would hide a real
    # update behind a network blip.
    mod = _status(monkeypatch, _ON_BRANCH, fetch_error=RuntimeError("offline"))

    status = mod.update_status(force=True)

    assert status.available is None
    assert "offline" in status.error
    assert status.checked_at is not None


def test_fetch_timeout_is_unknown(monkeypatch):
    mod = _status(
        monkeypatch,
        _ON_BRANCH,
        fetch_error=subprocess.TimeoutExpired(cmd="git fetch", timeout=30),
    )

    status = mod.update_status(force=True)

    assert status.available is None
    assert "timed out" in status.error


def test_detached_head_is_unknown(monkeypatch):
    from infra import update_status as mod

    mod.invalidate_cache()

    def fake_git(args, timeout=30):
        raise RuntimeError("not a symbolic ref")

    monkeypatch.setattr(mod, "_git", fake_git)
    status = mod.update_status(force=True)

    assert status.available is None
    assert "detached" in status.error.lower()


def test_cache_prevents_repeated_remote_calls(monkeypatch):
    # Poll frequency in the browser must not drive how often the remote is hit.
    from infra import update_status as mod

    mod.invalidate_cache()
    calls = {"n": 0}

    def counting_git(args, timeout=30):
        if args[0] == "fetch":
            calls["n"] += 1
        return _ON_BRANCH[tuple(args)]

    monkeypatch.setattr(mod, "_git", counting_git)

    for _ in range(10):
        mod.update_status()

    assert calls["n"] == 1

    mod.update_status(force=True)
    assert calls["n"] == 2


def test_concurrent_cache_misses_share_one_probe(monkeypatch):
    from infra import update_status as mod

    mod.invalidate_cache()
    started = threading.Event()
    release = threading.Event()
    calls = 0
    results = []

    def slow_probe():
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=5), "test did not release the update probe"
        return mod._unknown("offline")

    monkeypatch.setattr(mod, "_probe", slow_probe)
    first = threading.Thread(target=lambda: results.append(mod.update_status()))
    second = threading.Thread(target=lambda: results.append(mod.update_status()))
    first.start()
    assert started.wait(timeout=5), "probe did not start"
    second.start()
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert calls == 1
    assert len(results) == 2


def test_locally_ahead_branch_is_not_an_update(monkeypatch):
    # Local commits not yet pushed make HEAD differ from the remote ref, but
    # there is nothing to pull. This must not offer an update.
    replies = dict(_ON_BRANCH)
    replies[("rev-list", "--left-right", "--count", "HEAD...origin/dev")] = "2\t0"
    mod = _status(monkeypatch, replies)

    status = mod.update_status(force=True)

    assert status.available is False
    assert status.commits_behind == 0
    assert status.current_sha != status.remote_sha


def test_diverged_branch_with_remote_commits_is_an_update(monkeypatch):
    # Ahead *and* behind: there are still remote commits to pull.
    replies = dict(_ON_BRANCH)
    replies[("rev-list", "--left-right", "--count", "HEAD...origin/dev")] = "2\t5"
    mod = _status(monkeypatch, replies)

    status = mod.update_status(force=True)

    assert status.available is True
    assert status.commits_behind == 5


def test_unusable_behind_count_is_unknown(monkeypatch):
    # Without a usable count we cannot tell ahead from behind, so neither
    # "update available" nor "up to date" may be claimed.
    replies = dict(_ON_BRANCH)
    replies[("rev-list", "--left-right", "--count", "HEAD...origin/dev")] = "garbage"
    mod = _status(monkeypatch, replies)

    status = mod.update_status(force=True)

    assert status.available is None
    assert status.commits_behind is None
    assert "how far behind" in status.error


class _ManifestResponse:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self.body


def _packaged_status(monkeypatch, tmp_path, *, current_version="1.0.0", manifest=None):
    import json

    from infra import update_status as mod

    bundle = tmp_path / "CORSIA.app"
    resource = bundle / "Contents" / "Resources" / "updater-endpoint.json"
    resource.parent.mkdir(parents=True)
    resource.write_text(json.dumps({"endpoint": "https://updates.example.test/latest.json"}))
    manifest_data = {"version": "1.1.0", "platforms": {"darwin-aarch64": {}}}
    if isinstance(manifest, dict):
        manifest_data.update(manifest)
    body = manifest if isinstance(manifest, bytes) else json.dumps(manifest_data).encode()
    mod.invalidate_cache()
    monkeypatch.setattr(mod.platform_paths, "app_bundle_root", lambda: bundle)
    monkeypatch.setattr(mod, "_tauri_platform_key", lambda: "darwin-aarch64")
    monkeypatch.setattr(mod, "_git", lambda *_args, **_kwargs: pytest.fail("packaged check must not call git"))
    monkeypatch.setattr(mod, "_bundle_current_version", lambda: current_version)
    monkeypatch.setattr(mod, "urlopen", lambda _endpoint, **_kwargs: _ManifestResponse(body))
    return mod.update_status(force=True)


def test_packaged_app_reports_newer_manifest_version(monkeypatch, tmp_path):
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": "1.1.0"})

    assert status.available is True
    assert status.current_version == "1.0.0"
    assert status.target_version == "1.1.0"
    assert status.changes is None


@pytest.mark.parametrize("target_version", ["1.0.0", "0.9.0"])
def test_packaged_app_reports_equal_or_older_version_as_up_to_date(monkeypatch, tmp_path, target_version):
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": target_version})

    assert status.available is False
    assert status.target_version == target_version


def test_packaged_app_newer_version_without_current_platform_is_not_available(monkeypatch, tmp_path):
    status = _packaged_status(
        monkeypatch,
        tmp_path,
        manifest={"version": "1.1.0", "platforms": {"linux-x86_64": {}}},
    )

    assert status.available is False
    assert status.target_version == "1.1.0"


def test_packaged_app_unreachable_manifest_is_unknown(monkeypatch, tmp_path):
    from urllib.error import URLError

    from infra import update_status as mod

    bundle = tmp_path / "CORSIA.app"
    resource = bundle / "Contents" / "Resources" / "updater-endpoint.json"
    resource.parent.mkdir(parents=True)
    resource.write_text('{"endpoint": "https://updates.example.test/latest.json"}')
    mod.invalidate_cache()
    monkeypatch.setattr(mod.platform_paths, "app_bundle_root", lambda: bundle)
    monkeypatch.setattr(mod, "_git", lambda *_args, **_kwargs: pytest.fail("packaged check must not call git"))
    monkeypatch.setattr(mod, "_bundle_current_version", lambda: "1.0.0")
    monkeypatch.setattr(mod, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(URLError("offline")))

    status = mod.update_status(force=True)

    assert status.available is None
    assert "offline" in status.error


@pytest.mark.parametrize(
    "manifest",
    [b"{not-json", {"version": "not-semver"}],
    ids=["malformed-json", "non-semver"],
)
def test_packaged_app_malformed_or_non_semver_manifest_is_unknown(monkeypatch, tmp_path, manifest):
    status = _packaged_status(monkeypatch, tmp_path, manifest=manifest)

    assert status.available is None
    assert status.error


def test_packaged_manifest_notes_cap_and_count_more(monkeypatch, tmp_path):
    notes = "\n".join(f"- Change {index}" for index in range(52))
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": "1.1.0", "notes": notes})

    assert status.changes == {
        "kind": "changelog",
        "headline": None,
        "items": [f"Change {index}" for index in range(50)],
        "more": 2,
    }


def test_packaged_manifest_full_list_line_becomes_link_not_item(monkeypatch, tmp_path):
    url = "https://github.com/cebertowicz/corsia/blob/v1.1.0/CHANGELOG.md"
    notes = f"- Faster search\n- Calmer updates\nFull list: {url}"
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": "1.1.0", "notes": notes})

    assert status.changes == {
        "kind": "changelog",
        "headline": None,
        "items": ["Faster search", "Calmer updates"],
        "more": 0,
        "full_list_url": url,
    }


def test_packaged_manifest_non_https_full_list_line_stays_an_item(monkeypatch, tmp_path):
    notes = "- Faster search\nFull list: http://example.com/changes\nFull list: javascript:alert(1)"
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": "1.1.0", "notes": notes})

    assert status.changes == {
        "kind": "changelog",
        "headline": None,
        "items": ["Faster search", "Full list: http://example.com/changes", "Full list: javascript:alert(1)"],
        "more": 0,
    }


def test_packaged_manifest_empty_notes_are_absent(monkeypatch, tmp_path):
    status = _packaged_status(monkeypatch, tmp_path, manifest={"version": "1.1.0", "notes": " \n\n "})

    assert status.changes is None


def test_source_checkout_still_uses_git(monkeypatch):
    from infra import update_status as mod

    mod.invalidate_cache()
    calls = []

    def fake_git(args, timeout=30):
        calls.append(tuple(args))
        return _ON_BRANCH[tuple(args)]

    monkeypatch.setattr(mod.platform_paths, "app_bundle_root", lambda: None)
    monkeypatch.setattr(mod, "_git", fake_git)
    assert mod.update_status(force=True).available is True
    assert ("fetch", "--quiet", "origin", "refs/heads/dev") in calls


def test_e2e_test_mode_never_contacts_git_or_updater_manifest(monkeypatch):
    from infra import update_status as mod

    mod.invalidate_cache()
    monkeypatch.delenv("CORSIA_E2E_MOCK", raising=False)
    monkeypatch.setenv("CORSIA_TEST_MODE", "1")
    monkeypatch.setattr(mod.platform_paths, "app_bundle_root", lambda: pytest.fail("E2E test mode must not inspect app bundles"))
    monkeypatch.setattr(mod, "_git", lambda *_args, **_kwargs: pytest.fail("E2E test mode must not run git"))
    monkeypatch.setattr(mod, "urlopen", lambda *_args, **_kwargs: pytest.fail("E2E test mode must not fetch manifests"))

    status = mod.update_status(force=True)

    assert status.available is None
    assert status.error == "Update checks are disabled in test mode."


def _failing_git(monkeypatch, stderr):
    from infra import update_status as mod

    failed = subprocess.CompletedProcess(["git"], 128, stdout="", stderr=stderr)
    monkeypatch.setattr(mod.subprocess, "run", lambda *_args, **_kwargs: failed)
    with pytest.raises(RuntimeError) as raised:
        mod._git(["fetch"])
    return str(raised.value)


def test_a_git_failure_keeps_its_whole_message(monkeypatch):
    message = "warning: " + "x" * 600 + "\nfatal: the cause"
    assert _failing_git(monkeypatch, message + "\n") == message


def test_a_very_long_git_failure_keeps_its_end_and_marks_the_cut(monkeypatch):
    from infra.git_failure_text import CUT_MARK, GIT_FAILURE_CHARS

    text = _failing_git(monkeypatch, "noise\n" * 5000 + "fatal: the cause\n")
    assert text.startswith(CUT_MARK) and text.endswith("fatal: the cause")
    assert len(text) == len(CUT_MARK) + GIT_FAILURE_CHARS
