"""A Chrome that a local test run starts on a Mac never opens a window (keep_chrome_hidden)."""
import asyncio
import subprocess
import sys

import pytest

from tests import keep_chrome_hidden
from tests.keep_chrome_hidden import HIDDEN, KEPT_HIDDEN, hidden_argv

APP = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PROFILE = "--user-data-dir=/tmp/profile"


@pytest.mark.parametrize("chrome", [APP, "/x/Google Chrome for Testing", "/usr/bin/Chromium"])
def test_a_window_start_gets_the_hidden_switch(chrome):
    assert hidden_argv([chrome, PROFILE, "about:blank"]) == [chrome, HIDDEN, PROFILE, "about:blank"]


@pytest.mark.parametrize("argv", [
    [APP, PROFILE, "--headless=new"],
    [APP, "--version"],
    [APP, PROFILE, "--type=renderer"],
    [sys.executable, "-c", "pass", PROFILE],
    "Google Chrome --user-data-dir=/tmp/profile",
    [],
])
def test_any_other_start_is_left_as_it_is(argv):
    assert hidden_argv(argv) is argv


@pytest.fixture
def installed(monkeypatch, tmp_path):
    """The hook put in afresh, as on a person's Mac, with a stand-in Chrome that prints its arguments."""
    monkeypatch.setattr(subprocess.Popen, "__init__", _plain_start())
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("CI", raising=False)
    chrome = tmp_path / "Google Chrome"
    chrome.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    chrome.chmod(0o700)
    return str(chrome)


def _plain_start():
    start = subprocess.Popen.__init__
    return getattr(start, "__wrapped__", start)


def test_a_direct_start_is_kept_hidden(installed):
    keep_chrome_hidden.install()
    with pytest.warns(UserWarning, match=KEPT_HIDDEN):
        out = subprocess.run([installed, PROFILE], capture_output=True, text=True, check=True).stdout
    assert out.split() == [HIDDEN, PROFILE]


async def test_an_asyncio_start_is_kept_hidden(installed):
    """The product starts Chrome this way."""
    keep_chrome_hidden.install()
    with pytest.warns(UserWarning, match=KEPT_HIDDEN):
        child = await asyncio.create_subprocess_exec(installed, PROFILE, stdout=asyncio.subprocess.PIPE)
        out, _ = await child.communicate()
    assert out.decode().split() == [HIDDEN, PROFILE]


@pytest.mark.parametrize(("platform", "ci"), [("linux", None), ("darwin", "true")])
def test_ci_and_linux_keep_their_windows(installed, monkeypatch, platform, ci):
    monkeypatch.setattr(sys, "platform", platform)
    if ci:
        monkeypatch.setenv("CI", ci)
    before = subprocess.Popen.__init__
    keep_chrome_hidden.install()
    assert subprocess.Popen.__init__ is before
