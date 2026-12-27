"""On a Mac, only the list CORSIA gives curl and git decides; listed in ``macos_only_tests.txt``.

Apple's curl and git can also accept what macOS's own trust does. The throwaway servers of the other tests
can't show that, because macOS doesn't trust them either. So these tests ask github.com, which macOS trusts,
with a list that doesn't cover it, and need the network. Nothing is downloaded: each connection is refused.
"""

from __future__ import annotations

import os

import pytest
from test_git_settings import (  # noqa: F401 - shared fixtures
    _behind_notice,
    _git,
    clone_from,
    every_command,
    own_home,
    shipped,
)
from test_https_context import _omlx_download, _vendor_script

from infra import https_context

GITHUB = "https://github.com"


@pytest.fixture(autouse=True)
def macos_trust_can_answer() -> None:
    if os.environ.get("CORSIA_THREAD_ID"):
        pytest.skip("an agent shell's sandbox blocks macOS's trust service, so every refusal here would be its doing")


@pytest.fixture
def github(shipped, clone_from):  # noqa: F811
    """A clone whose remote is on github.com, with a shipped list that doesn't cover it."""
    clone = clone_from(shipped)
    _git(clone, "remote", "set-url", "origin", f"{GITHUB}/cebertowicz/corsia.git")
    return clone


@every_command
def test_git_refuses_a_server_only_macos_trusts(reaches, github, tmp_path, monkeypatch):
    assert not reaches(github, tmp_path, monkeypatch)


def test_a_repository_that_asks_for_the_keychain_is_refused_too(github, tmp_path, monkeypatch):
    _git(github, "config", "http.sslBackend", "secure-transport")
    assert not _behind_notice(github, tmp_path, monkeypatch)


@pytest.mark.parametrize("trusts", [_vendor_script, _omlx_download])
def test_curl_refuses_a_server_only_macos_trusts(trusts, shipped, tmp_path, monkeypatch):  # noqa: F811
    assert not trusts(GITHUB, tmp_path, monkeypatch)


def test_macos_trust_would_have_accepted_it(github, tmp_path, monkeypatch):
    """The control: without the setting that turns macOS's own trust off, the same list lets both through."""
    monkeypatch.setattr(https_context, "_ONLY_THE_LIST", {})
    assert _behind_notice(github, tmp_path, monkeypatch)
    assert _omlx_download(GITHUB, tmp_path, monkeypatch)
