"""A site clear also deletes the file of the Chrome store that CORSIA keeps off, in every browser CORSIA started."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from host_access import browser_chrome, browser_grant_cleanup as cleanup, browser_grant_records as records, browser_launch
from tests.test_browser_grant_cleanup import outcomes, owner, reset_records, runtime  # noqa: F401 - fixture

SITE = "https://example.com"
NAMES = [f"declarative_performance_observer.db{suffix}" for suffix in ("", "-journal", "-wal", "-shm")]


def _saved(profile) -> Path:
    folder = Path(profile) / "Default"
    folder.mkdir(parents=True)
    for name in (*NAMES, "Cookies", "declarative_performance_observer.db.bak"):
        (folder / name).write_text("saved")
    return folder


def _left(folder: Path) -> set[str]:
    return {path.name for path in folder.iterdir()}


def test_only_the_stores_own_files_are_deleted(tmp_path):
    folder = _saved(tmp_path)
    browser_launch.delete_page_reports(tmp_path)
    assert _left(folder) == {"Cookies", "declarative_performance_observer.db.bak"}
    browser_launch.delete_page_reports(str(tmp_path))  # Nothing there is a success, and so is no folder at all.
    browser_launch.delete_page_reports(tmp_path / "never used")


def test_a_link_is_removed_and_what_it_points_to_stays(tmp_path):
    kept = tmp_path / "elsewhere"
    kept.write_text("kept")
    folder = tmp_path / "profile" / "Default"
    folder.mkdir(parents=True)
    (folder / NAMES[0]).symlink_to(kept)
    browser_launch.delete_page_reports(tmp_path / "profile")
    assert not (folder / NAMES[0]).is_symlink() and kept.read_text() == "kept"


def test_a_linked_profile_folder_is_refused(tmp_path):
    elsewhere = _saved(tmp_path / "other")
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "Default").symlink_to(elsewhere)
    with pytest.raises(RuntimeError, match="is a link"):
        browser_launch.delete_page_reports(profile)
    assert set(NAMES) <= _left(elsewhere)


@pytest.mark.parametrize("inherited", ["", "--disable-features=Other", "-disable-features=Other", "--lang=de\n--disable-features=Other"])
def test_chrome_gets_one_list_of_disabled_features_with_the_store_in_it(tmp_path, monkeypatch, inherited):
    monkeypatch.setenv("AGENT_BROWSER_ARGS", inherited)
    argv = browser_chrome.chrome_argv("chrome", 39400, tmp_path, headless=True, ua=None)
    [only] = [arg for arg in argv if "disable-features" in arg]
    assert only == "--disable-features=Translate,DeclarativePerformanceObserver" + (",Other" if inherited else "")
    assert ("--lang=de" in argv) is ("--lang=de" in inherited)


@pytest.mark.parametrize("how", ["running", "at launch"])
async def test_the_file_is_gone_before_the_site_counts_as_cleared(tmp_path, monkeypatch, reset_records, how):  # noqa: F811
    profile = str(tmp_path / "profile")
    folder = _saved(profile)
    records.end(profile, SITE)
    seen = []

    async def clear(_endpoint, _site):
        seen.append(NAMES[0] in _left(folder))

    complete = records.complete

    def completed(*args):
        seen.append(NAMES[0] in _left(folder))
        return complete(*args)

    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    monkeypatch.setattr(records, "complete", completed)
    item = runtime(profile)
    if how == "running":
        await cleanup.clear_running(owner(item), profile, "example.com", "revoked")
    else:
        await cleanup.recover_launch(item)
    assert seen == [True, False]
    assert not records.pending(profile) and outcomes(reset_records) == ["cleared"]


@pytest.mark.parametrize("how", ["running", "at launch"])
async def test_a_file_that_cannot_be_deleted_fails_the_clear(tmp_path, monkeypatch, reset_records, how):  # noqa: F811
    profile = str(tmp_path / "profile")
    (Path(profile) / "Default" / NAMES[0]).mkdir(parents=True)  # A folder at that name can't be unlinked.
    records.end(profile, SITE)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock())
    item = runtime(profile)
    if how == "running":
        parent = owner(item)
        await cleanup.clear_running(parent, profile, "example.com", "revoked")
        parent._close_one.assert_awaited_once()
        assert outcomes(reset_records) == ["clear_failed", "browser_closed"]
    else:
        with pytest.raises(cleanup.PendingClearError):
            await cleanup.recover_launch(item)
        assert outcomes(reset_records) == ["clear_failed"]
    assert "example.com" in records.pending(profile)


async def test_a_throwaway_browsers_own_folder_is_the_one_cleaned(tmp_path, monkeypatch):
    profile = str(tmp_path / "profile")
    saved, own = _saved(profile), _saved(tmp_path / "throwaway")
    records.end(profile, SITE)
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", AsyncMock())
    item = runtime(profile)
    item.record.profile = None
    item.chrome = SimpleNamespace(endpoint="ws://test", closed=False, frames=None, temporary_profile=tmp_path / "throwaway")
    await cleanup.clear_running(owner(item), profile, "example.com", "revoked")
    assert not set(NAMES) & _left(own)
    assert set(NAMES) <= _left(saved)  # No browser runs on the saved profile here: its own clear is a later one.


async def test_a_browser_corsia_did_not_start_keeps_its_file(tmp_path, monkeypatch):
    """There the store is on and Chrome has the file open; the site clear has Chrome delete the site's rows itself."""
    profile = str(tmp_path / "profile")
    folder = _saved(profile)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    item = runtime(profile)
    item.chrome = None
    monkeypatch.setattr(cleanup, "_endpoint", AsyncMock(return_value="ws://daemon"))
    assert await cleanup._clear_runtime(None, item, [SITE], ())
    clear.assert_awaited_once_with("ws://daemon", SITE)
    assert set(NAMES) <= _left(folder)
