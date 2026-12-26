"""A login filled before its site is recorded: the site counts as not watched until a clear completes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records
from host_access import browser_login_fill, browser_site_clear
from tests.test_browser_frame_watch import World
from tests.test_browser_grant_cleanup import owner, runtime
from tests.test_browser_tab_history import DOMAIN, KEY, OUTER, SITE, events, profile, tab  # noqa: F401 - fixtures


async def fill(profile: str, **form: object) -> None:
    async def call(_method, **_params):
        return {"storageKey": KEY}
    shown = SimpleNamespace(**{"top": False, "session": SimpleNamespace(call=call), "frame_id": "F", **form})
    await browser_login_fill._record_sign_in(profile, DOMAIN, shown)  # type: ignore[arg-type]


@pytest.mark.parametrize(("top", "keys"), [(False, (KEY,)), (True, ())], ids=["in a frame", "in the top page"])
async def test_a_sign_in_after_the_site_is_recorded_leaves_it_watched(profile, top, keys):
    records.arm(profile, SITE)
    await fill(profile, top=top)
    records.end(profile, SITE)
    assert records.frames(profile, DOMAIN) == (keys, True)


async def test_a_sign_in_under_an_approval_that_is_not_recorded_is_not_watched_when_it_ends(profile):
    await fill(profile)
    records.end(profile, SITE, counted=False)
    assert records.frames(profile, DOMAIN)[1] is False


@pytest.mark.parametrize("form", [{}, {"session": None}, {"frame_id": None}, {"top": True}])
async def test_a_sign_in_before_a_timed_approval_keeps_the_site_unwatched_until_a_clear_completes(profile, form):
    await fill(profile, **form)
    records.arm(profile, SITE)
    generation = records.end(profile, SITE)
    assert records.frames(profile, DOMAIN)[1] is False
    newer = records.end(profile, SITE)
    assert not records.complete(profile, DOMAIN, generation)  # superseded
    records.arm(profile, SITE)
    assert records.frames(profile, DOMAIN)[1] is False
    assert records.complete(profile, DOMAIN, newer)
    records.end(profile, SITE)
    assert records.complete(profile, DOMAIN, records._generation[profile, DOMAIN])
    records.arm(profile, SITE)
    assert records.frames(profile, DOMAIN)[1] is True


@pytest.mark.parametrize("top", [False, True], ids=["in a frame", "in the top page"])
async def test_every_tab_forgets_when_one_framed_the_site_between_a_sign_in_and_its_record(profile, top):
    world = World(profile)
    await world.watch.start()
    world.watch.connected(world.cdp)  # type: ignore[arg-type]
    await fill(profile, top=top)
    await tab(world, "framed")
    await world.shows("framed", "FRAMED", OUTER)
    await world.shows("framed", "f", f"{SITE}/account", parent="FRAMED")
    await world.shows("framed", "FRAMED", "https://b.org/")
    records.arm(profile, SITE)
    await asyncio.sleep(0.1)  # the watch hears of the record on another thread, then asks each page what it shows
    await world.answer(tree={"frame": {"id": "FRAMED", "url": "https://b.org/"}})
    records.end(profile, SITE)
    item = runtime(profile)
    item.chrome.frames = world.watch
    assert await world.watch.written(DOMAIN)
    shown = await cleanup._tabs_shown(item, profile, DOMAIN)
    await world.watch.stop()
    assert shown is None


async def test_a_clear_that_completes_with_no_approval_left_ends_it_too(profile):
    await fill(profile)
    records.arm(profile, SITE)
    assert records.complete(profile, DOMAIN, records.end(profile, SITE))
    records.arm(profile, SITE)
    assert records.frames(profile, DOMAIN)[1] is True


@pytest.mark.parametrize("top", [False, True], ids=["in a frame", "in the top page"])
async def test_a_sign_in_with_no_profile_is_not_remembered(profile, top):
    await browser_login_fill._record_sign_in(None, DOMAIN, SimpleNamespace(top=top))  # type: ignore[arg-type]
    assert not records._signed_in_unrecorded


async def test_a_record_that_cannot_be_read_counts_as_not_recorded(profile):
    records.arm(profile, SITE)
    records._path(profile).write_text("{")
    await fill(profile)
    assert records.frames(profile, DOMAIN)[1] is False


async def test_a_failed_clear_keeps_the_site_unwatched_for_the_next_one(profile, monkeypatch):
    await fill(profile)
    records.arm(profile, SITE)
    records.end(profile, SITE)

    async def clear(_endpoint, _site, **_options):
        raise RuntimeError("the site is still open after clearing")
    monkeypatch.setattr(browser_site_clear, "clear", clear)
    item = runtime(profile)
    await cleanup.clear_running(owner(item), profile, DOMAIN, "revoked")
    assert (profile, DOMAIN) in records._signed_in_unrecorded
    assert records.pending(profile)
