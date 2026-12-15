"""browser_open leaving a page that shows a password field (#3817).

The agent's own open to a different address goes through with no task for the page it leaves, also from a page
the person declined (#3254); any other command there, an open to the same page and a page held for the person
still refuse.
"""
from __future__ import annotations

import json

import pytest

from host_access import browser_cdp, browser_control, browser_own_open, browser_pane_state, browser_steps
from host_access import browser_step_lifecycle as lifecycle
from tests.browser_process_fixture import synthetic_browser  # noqa: F401

THREAD = "thread-own-open"
LEFTOVER = "https://leftover.test/login"
REQUESTED = "https://requested.test/start"
FIELD = 7


def _clear() -> None:
    lifecycle._steps.clear()
    lifecycle._answers.clear()
    lifecycle._sessions.clear()
    lifecycle._probe_locks.clear()
    browser_control._guarded_visits.clear()
    browser_pane_state._panes.clear()
    browser_pane_state._pane_probes.clear()
    browser_pane_state._agent_seen.clear()


@pytest.fixture
def page(synthetic_browser, monkeypatch):
    """The browser tools on a synthetic browser whose page is the leftover sign-in page once `shows` is set.

    Records each person task opened (its site) and lets a test answer the open task's row.
    """
    from host_access import browser_launch, processes
    from host_access.processes import ProcessOwner
    from tools import browser_runtime

    _clear()
    monkeypatch.setattr(browser_launch, "_owner_key", lambda _: None)
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    process_owner = ProcessOwner.__new__(ProcessOwner)
    process_owner._browser_owner = synthetic_browser.owner
    monkeypatch.setattr(browser_runtime, "PROCESS_OWNER", process_owner)
    # browser_open asks this one whether the session exists, which decides its get url preflight.
    monkeypatch.setattr(processes, "PROCESS_OWNER", process_owner)
    state: dict = {"shows": False, "opened": [], "row": None}

    async def probe(endpoint, _known):
        if not state["shows"]:
            return browser_cdp.PasswordProbe("blank-visit", "", frozenset(), endpoint, present_nodes=frozenset(),
                                             shown_nodes=frozenset(), address=browser_own_open.document_address("about:blank"))
        nodes = frozenset({FIELD})
        return browser_cdp.PasswordProbe("leftover-visit", "leftover.test", nodes, endpoint, present_nodes=nodes,
                                         shown_nodes=nodes, address=browser_own_open.document_address(LEFTOVER))

    async def open_step(thread_id, step):
        step.node_id = f"step-{len(state['opened'])}"
        lifecycle._steps[thread_id] = step
        state["opened"].append(step.host)

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    monkeypatch.setattr(lifecycle, "_open_step", open_step)
    monkeypatch.setattr(lifecycle, "_settle_step", nothing)
    monkeypatch.setattr(lifecycle, "_emit", nothing)
    monkeypatch.setattr(lifecycle, "_step_row_state", lambda _node: state["row"])
    monkeypatch.setattr(browser_steps, "publish_password_page", lambda *_: None)
    yield state
    _clear()


async def _on_leftover_page(synthetic_browser, page) -> None:
    from tools import browser_runtime

    opened = await browser_runtime._run(["open", "about:blank"], thread_id=THREAD)
    assert opened.startswith("ok"), opened
    page["shows"] = True
    synthetic_browser.calls.clear()


def _navigation(url: str) -> str:
    return f"location.href = {json.dumps(url)}; 'navigating'"


async def _open(url: str) -> str:
    from tools.browser import BrowserOpenTool

    return await BrowserOpenTool().execute(url, wait_for_load=True, _thread_id=THREAD)


@pytest.mark.asyncio
async def test_the_agents_own_open_leaves_a_password_page_with_no_task(synthetic_browser, page):
    """Red on dev: the open was refused and a task named after the leftover site was opened."""
    try:
        await _on_leftover_page(synthetic_browser, page)
        result = await _open(REQUESTED)
        assert not result.startswith("Error"), result
        assert page["opened"] == []
        assert not lifecycle.has_step(THREAD)
        sent = [call for call in synthetic_browser.calls if "eval" in call]
        assert sent and sent[-1][-1] == _navigation(REQUESTED)
        # The page left is still read-guarded, so back and forward load it fresh (browser_control.reopen_held_page).
        assert "leftover-visit" in browser_control._guarded_visits[THREAD]
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [LEFTOVER, LEFTOVER + "#again"])
async def test_an_open_that_keeps_the_same_page_is_refused_and_names_that_page(synthetic_browser, page, url):
    try:
        await _on_leftover_page(synthetic_browser, page)
        result = await _open(url)
        assert result.startswith("Error") and "asks for a password" in result, result
        assert page["opened"] == ["leftover.test"]
        assert not [call for call in synthetic_browser.calls if "eval" in call]
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
async def test_the_same_navigation_text_sent_as_an_agents_eval_is_refused_with_a_task(synthetic_browser, page):
    from tools import browser_runtime

    try:
        await _on_leftover_page(synthetic_browser, page)
        result = await browser_runtime._run(["eval", _navigation(REQUESTED)], thread_id=THREAD)
        assert result.startswith("Error") and "asks for a password" in result, result
        assert page["opened"] == ["leftover.test"]
        assert not [call for call in synthetic_browser.calls if "eval" in call]
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
async def test_a_page_held_for_the_person_still_refuses_the_open(synthetic_browser, page):
    from tools import browser_runtime

    try:
        await _on_leftover_page(synthetic_browser, page)
        refused = await browser_runtime._run(["snapshot"], thread_id=THREAD)
        assert refused.startswith("Error") and page["opened"] == ["leftover.test"]
        synthetic_browser.calls.clear()
        result = await _open(REQUESTED)
        assert result.startswith("Error") and "asks for a password" in result, result
        assert page["opened"] == ["leftover.test"] and lifecycle.has_step(THREAD)
        assert not [call for call in synthetic_browser.calls if "eval" in call]
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
async def test_after_a_decline_the_agents_own_open_leaves_and_nothing_else_runs(synthetic_browser, page):
    """Red on dev: the open was refused, so the agent stayed on the declined page (#3254).

    The synthetic page never changes, as when a navigation doesn't leave (a 204 or a download): every command
    after the open is checked against the page still showing, so the declined page stays refused.
    """
    from tools import browser_runtime

    try:
        await _on_leftover_page(synthetic_browser, page)
        await browser_runtime._run(["snapshot"], thread_id=THREAD)
        page["row"] = "failed"
        synthetic_browser.calls.clear()
        result = await _open(REQUESTED)
        assert "declined" not in result, result
        sent = [call for call in synthetic_browser.calls if "eval" in call]
        assert sent and sent[-1][-1] == _navigation(REQUESTED)
        # Leaving opens no new task and ends none: the declined one was the only one.
        assert page["opened"] == ["leftover.test"] and not lifecycle.has_step(THREAD)
        synthetic_browser.calls.clear()
        for command in (["snapshot"], ["eval", "document.title"], ["back"], ["forward"], ["reload"], ["tab", "list"]):
            refused = await browser_runtime._run(command, thread_id=THREAD)
            assert refused.startswith("Error") and "declined" in refused, (command, refused)
        assert "declined" in await _open(LEFTOVER)
        assert page["opened"] == ["leftover.test"]
        assert not [call for call in synthetic_browser.calls if "eval" in call]
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
async def test_after_a_decline_close_runs_on_the_first_try(synthetic_browser, page):
    """Red on dev: the first close read the decline and was refused by it; only a second close ran."""
    from tools import browser_runtime

    try:
        await _on_leftover_page(synthetic_browser, page)
        await browser_runtime._run(["snapshot"], thread_id=THREAD)
        page["row"] = "failed"
        assert lifecycle.has_step(THREAD)
        assert await synthetic_browser.owner.close_thread(THREAD) == "Browser session closed."
        assert THREAD not in synthetic_browser.owner._sessions
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.asyncio
async def test_once_the_person_signed_in_the_open_runs_as_the_read_rule_lists_it(synthetic_browser, page):
    """Red on dev: the filled-field rule lists open, but browser_open's navigation was refused as a script."""
    from tools import browser_runtime

    try:
        await _on_leftover_page(synthetic_browser, page)
        await browser_runtime._run(["snapshot"], thread_id=THREAD)
        page["row"] = "accepted"
        refused = await browser_runtime._run(["eval", "document.title"], thread_id=THREAD)
        assert refused.startswith("Error"), refused
        synthetic_browser.calls.clear()
        result = await _open(LEFTOVER.replace("/login", "/home"))
        assert not result.startswith("Error"), result
        assert page["opened"] == ["leftover.test"]
        sent = [call for call in synthetic_browser.calls if "eval" in call]
        assert sent and sent[-1][-1] == _navigation(LEFTOVER.replace("/login", "/home"))
    finally:
        await synthetic_browser.owner.shutdown()


@pytest.mark.parametrize(("page_url", "requested", "leaves"), [
    (LEFTOVER, REQUESTED, True),
    (LEFTOVER, LEFTOVER, False),
    (LEFTOVER, LEFTOVER + "#top", False),
    ("https://Leftover.test/login", "https://leftover.test/login", False),
    ("https://leftover.test/", "https://leftover.test", False),
    (LEFTOVER, LEFTOVER + "?next=1", True),
    ("", REQUESTED, False),
])
def test_leaving_means_another_document_and_an_unknown_address_is_not_leaving(page_url, requested, leaves):
    address = browser_own_open.document_address(page_url)
    assert browser_own_open.leaves_page(address, requested) is leaves
    # The probe keeps a digest, never the address itself.
    assert page_url == "" or page_url not in address
