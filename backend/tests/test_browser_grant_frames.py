"""A recorded site's frame keys: which are kept, how a clear gets them, and when they go."""
import asyncio
import json
import logging
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_frames as frames, browser_grant_records as records

SITE = "https://login.example.com"
KEY = "https://login.example.com/^0https://outer.org"
MEMORY = (records._states, records._grants, records._generation, records._fences, records._watched, records._listeners)


@pytest.fixture(autouse=True)
def events(monkeypatch):
    for rows in MEMORY:
        rows.clear()
    seen = []
    monkeypatch.setattr(cleanup, "emit_product_event", lambda *_args, **kwargs: seen.append(kwargs["properties"]))
    yield seen
    for rows in MEMORY:
        rows.clear()


@pytest.fixture
def profile(tmp_path):
    return str(tmp_path / "profile")


def test_a_recorded_sites_key_is_kept_once_in_a_private_file(profile):
    records.arm(profile, SITE)
    records.observe_frames(profile, [KEY])
    records.observe_frames(profile, [KEY])
    assert records.frames(profile, "example.com") == ((KEY,), True)
    path = frames._path(profile)
    assert json.loads(path.read_text()) == {"example.com": [KEY]}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("key", ["https://outer.org/^0https://login.example.com", "https://other.org/", "null", "", None])
def test_a_key_of_any_other_site_is_dropped(profile, key):
    """The recorded site as the page around another site's frame doesn't make that frame's data the site's."""
    records.arm(profile, SITE)
    records.observe_frames(profile, [key])
    assert records.frames(profile, "example.com") == ((), True)
    assert not frames._path(profile).exists()


def test_nothing_is_written_for_a_site_with_no_record(profile):
    records.observe_frames(profile, [KEY])
    records.frame_missed(profile, "example.com")
    assert not frames._path(profile).exists()


def test_the_site_record_keeps_the_fields_an_older_build_reads(profile):
    records.arm(profile, SITE)
    records.observe_frames(profile, [KEY])
    assert json.loads(records._path(profile).read_text()) == {"sites": [SITE]}


def test_a_record_from_an_older_build_counts_as_not_fully_watched(profile):
    records._path(profile).write_text(json.dumps({"sites": [SITE]}))
    assert records.frames(profile, "example.com") == ((), False)
    records.arm(profile, SITE)  # a second approval doesn't make up for the time before it
    records.observe_frames(profile, [KEY])
    assert records.frames(profile, "example.com") == ((KEY,), False)


def test_a_missed_frame_stays_noted_while_the_site_is_recorded(profile):
    records.arm(profile, SITE)
    records.frame_missed(profile, "example.com")
    records.observe_frames(profile, [KEY])
    records.arm(profile, SITE)
    assert records.frames(profile, "example.com") == ((KEY,), False)


def test_a_finished_clear_drops_the_keys_with_the_record(profile):
    records.arm(profile, SITE)
    records.arm(profile, "https://other.org")
    records.observe_frames(profile, [KEY, "https://other.org/^0https://outer.org"])
    assert records.complete(profile, "example.com", records.end(profile, SITE))
    assert json.loads(frames._path(profile).read_text()) == {"other.org": ["https://other.org/^0https://outer.org"]}
    assert records.frames(profile, "example.com") == ((), False)
    assert records.complete(profile, "other.org", records.end(profile, "https://other.org"))
    assert not frames._path(profile).exists()


def test_the_keys_stay_while_another_approval_is_active_and_go_with_the_last_one(profile):
    records.arm(profile, SITE)
    records.arm(profile, SITE)
    records.observe_frames(profile, [KEY])
    generation = records.end(profile, SITE)
    records.observe_frames(profile, [KEY])  # the frame is shown again while the clear runs
    assert records.complete(profile, "example.com", generation)
    assert records.frames(profile, "example.com") == ((KEY,), True)
    assert records.complete(profile, "example.com", records.end(profile, SITE))
    assert records.frames(profile, "example.com") == ((), False)


def test_a_key_recorded_after_the_end_makes_that_clear_run_again(profile):
    records.arm(profile, SITE)
    generation = records.end(profile, SITE)
    records.observe_frames(profile, [KEY])
    assert not records.complete(profile, "example.com", generation)
    assert records.frames(profile, "example.com") == ((KEY,), True)


@pytest.mark.parametrize("content", ["{", "[]", '{"example.com": {}}', '{"example.com": [1]}', '{"example.com": ["https://other.org/"]}'])
def test_a_damaged_file_only_means_not_fully_watched(profile, content):
    records.arm(profile, SITE)
    frames._path(profile).write_text(content)
    assert records.frames(profile, "example.com") == ((), False)
    records.observe_frames(profile, [KEY])
    assert records.frames(profile, "example.com") == ((KEY,), False)
    assert records.complete(profile, "example.com", records.end(profile, SITE))


BAD = "https://login.example.com.evil.org"  # reads like the site, and isn't


@pytest.mark.parametrize("order", [1, -1])
def test_an_address_of_another_site_among_good_ones_is_refused_with_every_key_it_has(profile, order):
    """Each address is checked once however many keys share it, so one bad address must refuse all of its keys."""
    pages = [f"^0https://outer{number}.org" for number in range(20)]
    good = [f"{origin}/{page}" for origin in (SITE, "https://www.example.com") for page in pages]
    mixed = [key for page in pages for key in (f"{SITE}/{page}", f"{BAD}/{page}", f"https://www.example.com/{page}")][::order]
    records.arm(profile, SITE)
    records.observe_frames(profile, mixed)
    assert records.frames(profile, "example.com") == (tuple(sorted(good)), True)
    # Found in the file, where only a damaged or changed one has it, it makes the whole file unreadable.
    frames._path(profile).write_text(json.dumps({"example.com": mixed}))
    with pytest.raises(ValueError):
        frames.load(profile)
    assert records.frames(profile, "example.com") == ((), False)


def test_a_failed_write_stops_no_approval_and_logs_only_the_recorded_domain(profile, monkeypatch, caplog):
    def fail(*_args):
        raise OSError(KEY)

    monkeypatch.setattr(frames, "save", fail)
    with caplog.at_level(logging.DEBUG):
        records.arm(profile, SITE)
        records.observe_frames(profile, [KEY])
    assert records._states[(profile, "example.com")] is records.SiteState.ARMED
    assert records.frames(profile, "example.com") == ((), False)
    assert "example.com (OSError)" in caplog.text
    assert "outer.org" not in caplog.text and "login." not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("at_launch", [False, True])
async def test_two_recorded_addresses_of_one_domain_are_cleared_together(profile, monkeypatch, events, at_launch):
    other = "https://www.example.com"
    records.arm(profile, SITE)
    records.arm(profile, other)
    records.observe_frames(profile, [KEY])
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test"),
                              action_lock=asyncio.Lock(), command_lock=asyncio.Lock(), attempt=None, leftover=False)
    if at_launch:
        records.end(profile, SITE)
        records.end(profile, other)
        await cleanup.recover_launch(runtime)
    else:
        assert await cleanup._clear_runtime(None, runtime, [SITE, other], (), (KEY,)) == (True, None)
    clear.assert_awaited_once_with("ws://test", SITE, recorded_origins=(other,), recorded_keys=(KEY,))


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [False, True])
async def test_a_clear_at_launch_gets_the_keys_and_says_whether_all_were_watched(profile, monkeypatch, events, caplog, restarted):
    records.arm(profile, SITE)
    records.observe_frames(profile, [KEY])
    if restarted:
        for rows in MEMORY:  # the browser may have run on after the server stopped, with nothing watching it
            rows.clear()
    else:
        records.end(profile, SITE)
    clear = AsyncMock()
    monkeypatch.setattr(cleanup.browser_site_clear, "clear", clear)
    runtime = SimpleNamespace(record=SimpleNamespace(profile=profile, show_window=True), chrome=SimpleNamespace(endpoint="ws://test"))
    with caplog.at_level(logging.WARNING):
        await cleanup.recover_launch(runtime)
    clear.assert_awaited_once_with("ws://test", SITE, recorded_keys=(KEY,))
    assert events == [{"outcome": "cleared", "cause": "launch", "frames": "partly_watched" if restarted else "watched"}]
    assert ("partial record of its frames" in caplog.text) is restarted
    assert "outer.org" not in caplog.text
    assert not frames._path(profile).exists()


def test_the_recorded_domains_are_told_now_and_at_each_change_until_unlistened(profile):
    records.arm(profile, "https://other.org")
    told = []
    records.listen(profile, told.append)
    records.arm(profile, SITE)
    records.complete(profile, "example.com", records.end(profile, SITE))
    assert told == [{"other.org"}, {"other.org", "example.com"}, {"other.org"}]
    records.unlisten(profile, told.append)
    records.arm(profile, SITE)
    assert len(told) == 3 and records._listeners == {}


def test_many_keys_are_written_at_once(profile, monkeypatch):
    records.arm(profile, SITE)
    writes = []
    save = frames.save
    monkeypatch.setattr(frames, "save", lambda *args: writes.append(1) or save(*args))
    keys = [f"https://a{index}.example.com/^0https://outer.org" for index in range(50)]
    records.observe_frames(profile, [*keys, "https://other.org/"])
    assert records.frames(profile, "example.com") == (tuple(sorted(keys)), True) and writes == [1]
