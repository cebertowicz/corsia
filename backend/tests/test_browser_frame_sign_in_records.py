"""A login filled in a frame before its site is recorded: the site counts as not watched until a clear completes."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from host_access import browser_grant_cleanup as cleanup, browser_grant_records as records
from host_access import browser_login_fill, browser_site_clear
from tests.test_browser_grant_cleanup import owner, runtime
from tests.test_browser_tab_history import DOMAIN, KEY, SITE, events, profile  # noqa: F401 - fixtures


async def fill_in_frame(profile: str, **form: object) -> None:
    async def call(_method, **_params):
        return {"storageKey": KEY}
    shown = SimpleNamespace(**{"top": False, "session": SimpleNamespace(call=call), "frame_id": "F", **form})
    await browser_login_fill._record_frame(profile, DOMAIN, shown)  # type: ignore[arg-type]


async def test_a_sign_in_after_the_site_is_recorded_leaves_it_watched(profile):
    records.arm(profile, SITE)
    await fill_in_frame(profile)
    records.end(profile, SITE)
    assert records.frames(profile, DOMAIN) == ((KEY,), True)


async def test_a_sign_in_under_an_approval_that_is_not_recorded_is_not_watched_when_it_ends(profile):
    await fill_in_frame(profile)
    records.end(profile, SITE, counted=False)
    assert records.frames(profile, DOMAIN)[1] is False


@pytest.mark.parametrize("form", [{}, {"session": None}, {"frame_id": None}])
async def test_a_sign_in_before_a_timed_approval_keeps_the_site_unwatched_until_a_clear_completes(profile, form):
    await fill_in_frame(profile, **form)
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


async def test_a_clear_that_completes_with_no_approval_left_ends_it_too(profile):
    await fill_in_frame(profile)
    records.arm(profile, SITE)
    assert records.complete(profile, DOMAIN, records.end(profile, SITE))
    records.arm(profile, SITE)
    assert records.frames(profile, DOMAIN)[1] is True


async def test_a_sign_in_in_the_top_page_or_with_no_profile_is_not_remembered(profile):
    await fill_in_frame(profile, top=True)
    await browser_login_fill._record_frame(None, DOMAIN, SimpleNamespace(top=False))  # type: ignore[arg-type]
    assert not records._signed_in_unrecorded


async def test_a_record_that_cannot_be_read_counts_as_not_recorded(profile):
    records.arm(profile, SITE)
    records._path(profile).write_text("{")
    await fill_in_frame(profile)
    assert records.frames(profile, DOMAIN)[1] is False


async def test_a_failed_clear_keeps_the_site_unwatched_for_the_next_one(profile, monkeypatch):
    await fill_in_frame(profile)
    records.arm(profile, SITE)
    records.end(profile, SITE)

    async def clear(_endpoint, _site, **_options):
        raise RuntimeError("the site is still open after clearing")
    monkeypatch.setattr(browser_site_clear, "clear", clear)
    item = runtime(profile)
    await cleanup.clear_running(owner(item), profile, DOMAIN, "revoked")
    assert (profile, DOMAIN) in records._signed_in_unrecorded
    assert records.pending(profile)
