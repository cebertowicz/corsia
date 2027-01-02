"""Keys, dropdown choice, scrolling, hover and history on a saved sign-in: each verb is one fixed shape."""
import asyncio
import json

import pytest

from host_access import browser_agent_verbs as verbs
from host_access import browser_cdp, browser_control, browser_history, browser_launch, browser_step_lifecycle
from host_access import browser_session_commands as commands
from host_access.browser_session_state import BrowserSessionError
from tests.browser_process_fixture import synthetic_browser  # noqa: F401

ADMITTED = [
    *(["press", key] for key in verbs.KEYS),
    ["select", "@e5", "large"], ["select", "#size", "Large (L)"], ["select", "select[name=qty]", "2"],
    ["scroll", "down"], ["scroll", "up", "500"], ["scroll", "left", "40"], ["scroll", "right", "7680"],
    ["scrollintoview", "@e15"], ["scrollintoview", "#footer"],
    ["hover", "@e4"], ["hover", ".menu > li:first-child"],
    # '=' inside an attribute bracket, quoted values included, is plain CSS
    ["hover", 'a[title="x=y"]'], ["hover", "input[value='a]=b']"], ["hover", "a[href^=https][rel~=next]"],
    ["back"], ["forward"],
]
REFUSED = [
    # keys: anything off the list, modifiers, function keys, printable text, wrong case or spelling
    ["press", "Control+a"], ["press", "Meta+r"], ["press", "Control+Shift+Tab"], ["press", "Alt+ArrowLeft"],
    ["press", "F5"], ["press", "F12"], ["press", "a"], ["press", "hello"], ["press", " "], ["press", "enter"],
    ["press", "Page Up"], ["press", "Shift+a"], ["press", "Enter", "Enter"], ["press"], ["press", "-h"],
    # arguments that start with a dash
    ["select", "-x", "v"], ["select", "@e5", "--help"], ["hover", "--help"], ["scrollintoview", "-s"],
    ["scroll", "--selector", "#a"], ["scroll", "down", "-5"], ["scroll", "down", "-s", "#pane"],
    ["back", "--help"], ["forward", "-v"],
    # selector forms that run script, or a locator engine other than a ref or CSS
    ["hover", "javascript:alert(1)"], ["select", "text=Sign in", "v"], ["hover", "xpath=//a"],
    ["hover", "//a[@id='x']"], ["scrollintoview", "(//a)[1]"], ["hover", "js=document.title"],
    ["hover", "css=#a >> text=b"], ["scrollintoview", "#a >> nth=0"], ["hover", "a\nb"],
    ["select", "eval(1)", "v"],
    # Playwright's internal engines carry a colon in the prefix
    ["hover", "internal:text=Pay"], ["scrollintoview", "internal:control=enter-frame"],
    ["select", "internal:role=button", "v"], ["hover", "internal:attr=[id=a]"],
    # the parser trims parts and allows space before '='; a quoted selector is text, '..' is XPath
    ["hover", " text=Pay"], ["hover", "text =Pay"], ["hover", "xpath =//a"], ["hover", "#pay "],
    ["select", '"Sign in"', "v"], ["hover", "'Pay'"], ["scrollintoview", ".."], ["hover", "../a"],
    # any '=' outside an attribute bracket: engine names with a capture marker or other characters
    ["hover", "*text=Pay"], ["hover", "*css=#a"], ["hover", "te+xt=Pay"], ["hover", "#a=b"],
    ["hover", "[id=a"], ["hover", "a[title='x]"],
    # shape: several values, extra arguments, bad directions and amounts
    ["select", "@e5", "a", "b"], ["select", "@e5"], ["hover", "@e1", "@e2"], ["scrollintoview"],
    ["scroll"], ["scroll", "sideways"], ["scroll", "down", "lots"], ["scroll", "down", "0"],
    ["scroll", "down", "7681"], ["scroll", "down", "10", "extra"], ["scroll", "down", "1e3"],
]


@pytest.mark.parametrize("args", ADMITTED)
def test_each_admitted_shape_is_admitted_on_a_saved_session(args):
    assert commands._saved_command(args, pane=False)
    assert verbs.admitted(args)


@pytest.mark.parametrize("args", REFUSED)
def test_each_excluded_shape_stays_refused_on_a_saved_session(args):
    assert not commands._saved_command(args, pane=False)


def test_pane_commands_are_unchanged():
    for args in (["press", "Enter"], ["select", "@e1", "v"], ["scroll", "down"], ["hover", "@e1"]):
        assert commands._saved_command(args, pane=False)
        assert not commands._saved_command(args, pane=True)
    assert commands._saved_command(["back"], pane=True) and commands._saved_command(["forward"], pane=True)
    with pytest.raises(BrowserSessionError, match="only navigates"):
        commands._validate("a", ["press", "Enter"], 5, None, True)


@pytest.fixture
def saved(synthetic_browser, monkeypatch):
    monkeypatch.setattr(browser_launch, "_owner_key", lambda _: "owner")
    browser_control._guarded_visits.clear()
    browser_step_lifecycle._steps.clear()
    browser_step_lifecycle._answers.clear()
    yield synthetic_browser
    browser_control._guarded_visits.clear()
    browser_step_lifecycle._steps.clear()
    browser_step_lifecycle._answers.clear()


@pytest.mark.parametrize("args", [["press", "Enter"], ["select", "@e5", "large"], ["scroll", "down", "300"],
                                  ["scrollintoview", "@e9"], ["hover", "@e4"], ["back"], ["forward"]])
async def test_saved_session_runs_each_verb_and_returns_no_page_content(saved, args):
    saved.result = type(saved.result)(0, '{"success":true,"data":{"title":"Account 4417","url":"https://bank.test/a"}}', '')
    result = await saved.owner.run("a", args)
    assert result == verbs.ACKNOWLEDGED
    assert [call[-len(args):] for call in saved.calls if call[-len(args):] == tuple(args)]
    await saved.owner.shutdown()


@pytest.mark.parametrize("args", [["press", "F5"], ["press", "Control+a"], ["press", "x"]])
async def test_a_key_off_the_list_is_refused_with_the_allowed_keys(saved, args):
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", args)
    assert "Shift+Tab" in str(refused.value) and "PageDown" in str(refused.value) and "browser_fill" in str(refused.value)
    assert saved.calls == []
    await saved.owner.shutdown()


@pytest.mark.parametrize("args", [["open", "https://example.com"], ["click", "@e1"], ["snapshot"]])
async def test_any_command_refused_for_launch_scripts_names_that_cause_and_says_to_stop(saved, monkeypatch, args):
    """The saved-sign-in text blamed the sign-in and pointed back at the browser tools, which are all refused too."""
    monkeypatch.setenv("AGENT_BROWSER_INIT_SCRIPTS", "/tmp/init.js")
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", args)
    assert str(refused.value) == verbs.LAUNCH_SCRIPTS_REFUSAL
    assert "No browser command can run" in verbs.LAUNCH_SCRIPTS_REFUSAL and "Don't try other browser tools" in verbs.LAUNCH_SCRIPTS_REFUSAL
    assert saved.calls == []
    await saved.owner.shutdown()


async def test_a_listed_key_refused_for_launch_scripts_gets_the_script_refusal(saved, monkeypatch):
    """With init scripts configured every command is refused; the key-list message would name Enter as allowed."""
    monkeypatch.setenv("AGENT_BROWSER_INIT_SCRIPTS", "/tmp/init.js")
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", ["press", "Enter"])
    assert str(refused.value) == verbs.LAUNCH_SCRIPTS_REFUSAL
    assert saved.calls == []
    await saved.owner.shutdown()


async def test_an_eval_a_saved_sign_in_never_reviews_is_refused_with_the_tools_that_read_the_page(saved):
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", ["eval", "-1 + 2"])
    assert str(refused.value) == verbs.EVAL_REFUSAL
    for tool in ("browser_snapshot", "browser_screenshot", "browser_click", "browser_fill", "browser_input"):
        assert tool in verbs.EVAL_REFUSAL
    assert "its list_tabs option" in verbs.EVAL_REFUSAL
    assert saved.calls == []
    await saved.owner.shutdown()


async def test_eval_with_launch_scripts_names_no_tool_since_every_command_is_refused(saved, monkeypatch):
    monkeypatch.setenv("AGENT_BROWSER_INIT_SCRIPTS", "/tmp/init.js")
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", ["eval", "document.title"])
    assert str(refused.value) == verbs.LAUNCH_SCRIPTS_REFUSAL
    assert saved.calls == []
    await saved.owner.shutdown()


def test_the_eval_tool_tells_agents_not_to_plan_on_it():
    from tools.browser_actions import BrowserEvalTool
    description = BrowserEvalTool.description
    assert "don't plan on it" in description and "saved sign-in" in description and "only after a check" in description
    assert description.index("browser_snapshot") < description.index("Where it does run")


@pytest.mark.parametrize("args", [["select", "@e5", "a", "b"], ["hover", "text=Pay"], ["scroll", "down", "-s", "#x"]])
async def test_other_excluded_shapes_are_refused_before_any_command_runs(saved, args):
    with pytest.raises(BrowserSessionError, match="unavailable in a browser session with a saved sign-in"):
        await saved.owner.run("a", args)
    assert saved.calls == []
    await saved.owner.shutdown()


@pytest.mark.parametrize("args", [["press", "Enter"], ["select", "@e5", "large"], ["scroll", "down"],
                                  ["scrollintoview", "@e9"], ["hover", "@e4"], ["back"], ["forward"]])
async def test_the_page_access_guard_runs_before_each_verb(saved, monkeypatch, args):
    seen = []

    async def refuse(thread_id, _probe, command, **_kwargs):
        seen.append((thread_id, command))
        raise BrowserSessionError("This page asks for a password")

    monkeypatch.setattr(browser_control, "check_page_access", refuse)
    with pytest.raises(BrowserSessionError, match="asks for a password"):
        await saved.owner.run("a", args)
    assert seen == [("a", tuple(args))]
    assert not [call for call in saved.calls if call[-len(args):] == tuple(args)]
    await saved.owner.shutdown()


@pytest.mark.parametrize("held", ["guard", "open_step", "settled_step", "visible_password"])
@pytest.mark.parametrize("direction", ["back", "forward"])
async def test_history_after_a_held_page_loads_the_page_fresh(saved, monkeypatch, held, direction):
    reopened = []

    async def reopen_fresh(endpoint):
        reopened.append(endpoint)

    monkeypatch.setattr(browser_history, "reopen_fresh", reopen_fresh)
    visible = frozenset({7}) if held == "visible_password" else frozenset()

    async def probe(endpoint, _known):
        return browser_cdp.PasswordProbe("visit", "bank.test", visible, endpoint, present_nodes=visible, shown_nodes=visible)

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    # The open step would refuse the command first, so only the guard decision is set up for it.
    if held == "guard":
        browser_control._guarded_visits["a"] = {"earlier": browser_control.PasswordReadGuard("earlier", frozenset({7}))}
    elif held == "settled_step":
        browser_step_lifecycle._answers["a"] = {("person", "earlier"): browser_step_lifecycle.Answer(1)}
    elif held == "open_step":
        browser_step_lifecycle._steps["a"] = object()
        monkeypatch.setattr(browser_control, "check_page_access", _allow)
    if held == "visible_password":
        monkeypatch.setattr(browser_control, "check_page_access", _allow)
    assert await saved.owner.run("a", [direction]) == verbs.ACKNOWLEDGED
    assert reopened == ["ws://synthetic.test/devtools/page/1"]
    browser_step_lifecycle._steps.pop("a", None)
    await saved.owner.shutdown()


async def _allow(*_args, **_kwargs):
    return browser_control.PageAccess(None, False)


class _ScriptedCdp:
    """A CDP connection that answers Page.navigate from a script (None: never) and records each navigation."""

    def __init__(self, url, navigations):
        self.url, self.navigations, self.sent = url, list(navigations), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def call(self, method, **params):
        if method == "Page.getNavigationHistory":
            return {"currentIndex": 0, "entries": [{"url": self.url}]}
        if method == "Inspector.enable":
            return {}
        self.sent.append(params["url"])
        if (navigation := self.navigations.pop(0)) is None:
            await asyncio.Event().wait()
        return navigation


NEW_DOCUMENT = {"frameId": "f", "loaderId": "L2"}
SAME_DOCUMENT = {"frameId": "f"}


async def test_reopen_fresh_navigates_to_the_same_address_for_a_new_document(monkeypatch):
    cdp = _ScriptedCdp("https://bank.test/pay", [NEW_DOCUMENT])
    monkeypatch.setattr(browser_cdp, "CdpClient", lambda _endpoint: cdp)
    await browser_history.reopen_fresh("ws://page")
    assert cdp.sent == ["https://bank.test/pay"]


@pytest.mark.parametrize("navigations", [
    [SAME_DOCUMENT], [{"frameId": "f", "loaderId": "L2", "errorText": "net::ERR_ABORTED"}]])
async def test_reopen_fresh_raises_when_no_new_document_commits(monkeypatch, navigations):
    monkeypatch.setattr(browser_cdp, "CdpClient", lambda _endpoint: _ScriptedCdp("https://bank.test/pay", navigations))
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await browser_history.reopen_fresh("ws://page")


async def test_reopen_fresh_fails_a_navigation_that_never_commits_within_the_reload_window(monkeypatch):
    """A site that never answers can't hold the agent's command past the window; the caller then blanks the page."""
    monkeypatch.setattr(browser_cdp, "CdpClient", lambda _endpoint: _ScriptedCdp("https://bank.test/pay", [None]))
    monkeypatch.setattr(browser_history, "RELOAD_SECONDS", 0.05)
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await asyncio.wait_for(browser_history.reopen_fresh("ws://page"), 1)


class _Socket:
    """The messages Chrome sends on a reload, in order; recv waits forever once they run out."""

    def __init__(self, messages):
        self.messages = list(messages)

    async def recv(self):
        if not self.messages:
            await asyncio.Event().wait()
        return json.dumps(self.messages.pop(0))


RELOAD_ID, STOP_ID = 7, 8
LOADED = {"method": "Page.loadEventFired", "params": {}}


class _ReloadCdp:
    """A #fragment entry reloaded in place: scripted messages, loader ids read after, and one ordered log.

    ``on_stop`` is what Chrome sends after Page.stopLoading and before answering it, such as a pause it had not
    yet delivered; ``answers_stop`` False leaves the stop unanswered.
    """

    def __init__(self, messages, loaders, *, on_stop=(), answers_stop=True):
        self.socket, self.loaders = _Socket(messages), list(loaders)
        self.on_stop, self.answers_stop = list(on_stop), answers_stop
        self.log = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def call(self, method, **params):
        self.log.append((method, None))
        if method == "Page.getNavigationHistory":
            return {"currentIndex": 0, "entries": [{"url": "https://bank.test/#/pay"}]}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "main", "loaderId": self.loaders.pop(0) if self.loaders else "L1"}}}
        return {}

    async def send(self, method, **params):
        self.log.append((method, params.get("requestId")))
        if method == "Page.stopLoading":
            self.socket.messages += self.on_stop + ([{"id": STOP_ID, "result": {}}] if self.answers_stop else [])
            return STOP_ID
        return RELOAD_ID if method == "Page.reload" else 100 + len(self.log)

    def decisions(self):
        return [entry for entry in self.log if entry[0] in {"Fetch.continueRequest", "Fetch.failRequest"}]

    def before(self, first, second):
        """Whether ``first`` is logged, and before any ``second``."""
        methods = [entry[0] for entry in self.log]
        return first in methods and (second not in methods or methods.index(first) < methods.index(second))


def _paused(request_id, frame, method="GET"):
    return {"method": "Fetch.requestPaused", "params": {"requestId": request_id, "frameId": frame, "request": {"method": method}}}


def _reloading(monkeypatch, cdp):
    monkeypatch.setattr(browser_cdp, "CdpClient", lambda _endpoint: cdp)
    monkeypatch.setattr(browser_history, "RELOAD_SECONDS", 0.05)
    monkeypatch.setattr(browser_history, "STOP_SECONDS", 0.05)
    monkeypatch.setattr(browser_history, "COMMIT_READS", 2)
    monkeypatch.setattr(browser_history, "COMMIT_INTERVAL", 0)
    return cdp


async def test_a_fragment_entry_is_reloaded_in_place_and_its_gets_go_on(monkeypatch):
    """No navigation (that would add an entry); every frame's GET goes on, held until the page has loaded."""
    cdp = _reloading(monkeypatch, _ReloadCdp(
        [_paused("page", "main"), {"id": RELOAD_ID, "result": {}}, _paused("child", "frame-2"), LOADED], ["L1", "L2"]))
    await browser_history.reopen_fresh("ws://page")
    assert ("Page.navigate", None) not in cdp.log and ("Page.stopLoading", None) not in cdp.log
    assert cdp.decisions() == [("Fetch.continueRequest", "page"), ("Fetch.continueRequest", "child")]
    assert cdp.before("Fetch.continueRequest", "Fetch.disable")


@pytest.mark.parametrize("posted", ["page", "child"])
async def test_a_fragment_entry_a_form_posted_is_never_posted_again_in_any_frame(monkeypatch, posted):
    """Chrome's reload repeats a form's POST, a frame's included, without asking; each is stopped."""
    cdp = _reloading(monkeypatch, _ReloadCdp([
        _paused("page", "main", "POST" if posted == "page" else "GET"), {"id": RELOAD_ID, "result": {}},
        _paused("child", "frame-2", "POST" if posted == "child" else "GET"), LOADED], ["L1", "L2"]))
    await browser_history.reopen_fresh("ws://page")
    assert ("Fetch.failRequest", posted) in cdp.decisions()
    assert ("Fetch.continueRequest", posted) not in cdp.decisions()
    assert ("Fetch.disable", None) in cdp.log


@pytest.mark.parametrize("messages", [
    # The deadline passes with the page's pause still undelivered.
    [{"id": RELOAD_ID, "result": {}}],
    # The reload is refused before the pause is read.
    [{"id": RELOAD_ID, "error": {"code": -32000}}],
], ids=["deadline", "reload-error"])
async def test_a_post_held_when_the_reload_fails_is_stopped_before_holding_ends(monkeypatch, messages):
    """Fetch.disable lets held requests go, so the load is stopped and a late pause refused before it."""
    cdp = _reloading(monkeypatch, _ReloadCdp(messages, ["L1"], on_stop=[_paused("page", "main", "POST")]))
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await browser_history.reopen_fresh("ws://page")
    assert cdp.decisions() == [("Fetch.failRequest", "page")]
    assert cdp.before("Page.stopLoading", "Fetch.failRequest") and cdp.before("Fetch.failRequest", "Fetch.disable")


async def test_once_the_reload_fails_even_a_late_get_is_stopped(monkeypatch):
    cdp = _reloading(monkeypatch, _ReloadCdp([{"id": RELOAD_ID, "result": {}}], ["L1"], on_stop=[_paused("page", "main")]))
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await browser_history.reopen_fresh("ws://page")
    assert cdp.decisions() == [("Fetch.failRequest", "page")]


async def test_a_stop_chrome_never_answers_keeps_requests_held(monkeypatch):
    """Holding never ends unchecked: with no answer to the stop, Fetch.disable is not sent."""
    cdp = _reloading(monkeypatch, _ReloadCdp([{"id": RELOAD_ID, "result": {}}], ["L1"], answers_stop=False))
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await browser_history.reopen_fresh("ws://page")
    assert ("Fetch.disable", None) not in cdp.log and not cdp.decisions()


async def test_a_page_still_loading_at_the_deadline_is_stopped_and_counts_if_a_new_document_committed(monkeypatch):
    """A slow frame keeps the load event away; the new document stands, and the frame's late request is stopped."""
    cdp = _reloading(monkeypatch, _ReloadCdp(
        [_paused("page", "main"), {"id": RELOAD_ID, "result": {}}], ["L1", "L2"], on_stop=[_paused("child", "frame-2")]))
    await browser_history.reopen_fresh("ws://page")
    assert cdp.decisions() == [("Fetch.continueRequest", "page"), ("Fetch.failRequest", "child")]
    assert cdp.before("Page.stopLoading", "Fetch.disable")


async def test_a_fragment_entry_where_no_new_document_commits_raises(monkeypatch):
    cdp = _reloading(monkeypatch, _ReloadCdp([{"id": RELOAD_ID, "result": {}}, _paused("page", "main"), LOADED], ["L1"]))
    with pytest.raises(BrowserSessionError, match="couldn't be loaded again"):
        await browser_history.reopen_fresh("ws://page")
    assert ("Fetch.disable", None) in cdp.log


@pytest.mark.parametrize("owner_key", ["owner", None])
@pytest.mark.parametrize("args", [["press", "Enter"], ["hover", "@e4"], ["scroll", "down", "300"]])
async def test_with_the_pane_open_input_verbs_are_refused_before_anything_runs(
        synthetic_browser, monkeypatch, owner_key, args):
    from host_access import browser_pane_state

    monkeypatch.setattr(browser_launch, "_owner_key", lambda _: owner_key)
    monkeypatch.setattr(browser_pane_state, "has_pane", lambda _thread: True)
    monkeypatch.setattr(browser_control, "check_page_access", _allow)
    events = []
    monkeypatch.setattr(commands, "emit_product_event", lambda *a, **k: events.append((a, k["properties"])))
    with pytest.raises(BrowserSessionError, match="has this browser open"):
        await synthetic_browser.owner.run("a", args)
    assert not [call for call in synthetic_browser.calls if call[-len(args):] == tuple(args)]
    assert events == [(("browser_pane", "agent_write_refused"), {"command": args[0], "reason": "person_input"})]
    await synthetic_browser.owner.shutdown()


async def test_with_the_pane_open_scrolling_to_an_element_still_runs(saved, monkeypatch):
    from host_access import browser_pane_state

    monkeypatch.setattr(browser_pane_state, "has_pane", lambda _thread: True)
    monkeypatch.setattr(browser_control, "check_page_access", _allow)
    assert await saved.owner.run("a", ["scrollintoview", "@e9"]) == verbs.ACKNOWLEDGED
    await saved.owner.shutdown()


@pytest.mark.parametrize("direction", ["back", "forward"])
async def test_history_in_a_session_that_held_no_page_does_not_reload(saved, monkeypatch, direction):
    async def reopen_fresh(_endpoint):
        raise AssertionError("a page nobody held is not reloaded")

    monkeypatch.setattr(browser_history, "reopen_fresh", reopen_fresh)
    assert await saved.owner.run("a", [direction]) == verbs.ACKNOWLEDGED
    await saved.owner.shutdown()


async def test_a_failed_check_after_history_fails_closed(saved, monkeypatch):
    calls = {"count": 0}

    async def probe(endpoint, _known):
        calls["count"] += 1
        if calls["count"] > 1:  # the guard's own probe passes; the one after the history move fails
            raise RuntimeError("target gone")
        return browser_cdp.PasswordProbe("visit", "bank.test", frozenset(), endpoint, present_nodes=frozenset(), shown_nodes=frozenset())

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    with pytest.raises(BrowserSessionError, match="couldn't be checked") as failed:
        await saved.owner.run("a", ["back"])
    assert failed.value.may_have_run  # the page has already moved
    await saved.owner.shutdown()


async def test_a_command_refused_before_it_acts_says_it_cant_have_run(saved, monkeypatch):
    async def probe(_endpoint, _known):
        raise RuntimeError("target gone")

    monkeypatch.setattr(browser_cdp, "page_password_probe", probe)
    with pytest.raises(BrowserSessionError, match="couldn't be checked") as unchecked:
        await saved.owner.run("a", ["click", "@e1"])
    with pytest.raises(BrowserSessionError) as refused:
        await saved.owner.run("a", ["eval", "1"])
    with pytest.raises(BrowserSessionError, match="no longer open") as closed:
        await saved.owner.run("never-opened", ["click", "@e1"], session="existing")
    assert not (unchecked.value.may_have_run or refused.value.may_have_run or closed.value.may_have_run)
    assert not [call for call in saved.calls if "click" in call or "eval" in call]
    await saved.owner.shutdown()


async def test_a_click_that_fails_on_its_way_may_have_run(saved, monkeypatch):
    async def fails(*_args, **_kwargs):
        raise BrowserSessionError("the browser went away")

    monkeypatch.setattr(browser_control, "check_page_access", _allow)
    monkeypatch.setattr(commands.browser_wrapped_click, "click_or_run", fails)
    with pytest.raises(BrowserSessionError, match="went away") as failed:
        await saved.owner.run("a", ["click", "@e1"])
    assert failed.value.may_have_run
    await saved.owner.shutdown()


async def _held_page(saved, monkeypatch, reopened):
    """A session whose page the person held, with a reload that records the page it reloads."""
    async def reopen_fresh(endpoint):
        reopened.append(endpoint)

    monkeypatch.setattr(browser_history, "reopen_fresh", reopen_fresh)
    browser_step_lifecycle._answers["a"] = {("person", "earlier"): browser_step_lifecycle.Answer(1)}
    monkeypatch.setattr(browser_control, "check_page_access", _allow)


@pytest.mark.parametrize("outcome", ["error", "timeout", "raises"])
@pytest.mark.parametrize("direction", ["back", "forward"])
async def test_history_that_errors_or_times_out_still_loads_a_held_page_fresh(saved, monkeypatch, outcome, direction):
    reopened = []
    await _held_page(saved, monkeypatch, reopened)
    if outcome == "error":
        saved.result = type(saved.result)(1, "", "navigation failed")
    elif outcome == "timeout":
        saved.result = type(saved.result)(-1, "", "", timed_out=True, completion="interrupted")
    else:
        async def fail(*_args, **_kwargs):
            raise BrowserSessionError("cancelled")

        monkeypatch.setattr(saved.owner, "_run_admitted", fail)
    try:
        await saved.owner.run("a", [direction])
    except BrowserSessionError:
        pass
    assert reopened == ["ws://synthetic.test/devtools/page/1"]
    await saved.owner.shutdown()


def _fail_after(name, module, calls, passes):
    """Replace module.name so its first ``passes`` uses pass and every later one raises."""
    original = getattr(module, name)

    async def wrapper(*args, **kwargs):
        calls.append(name)
        if len(calls) > passes:
            raise RuntimeError("target gone")
        return await original(*args, **kwargs)

    return wrapper


@pytest.mark.parametrize("failing", ["page_endpoint", "page_password_probe", "reopen_fresh"])
@pytest.mark.parametrize("blank", ["works", "fails", "cancelled"])
async def test_a_history_failure_leaves_the_page_unreadable(saved, monkeypatch, failing, blank):
    """If the endpoint, the check or the reload fails, the restored page is blanked, or the session closed."""
    reopened = []
    await _held_page(saved, monkeypatch, reopened)
    calls = []
    if failing == "reopen_fresh":
        async def reopen_fresh(_endpoint):
            raise RuntimeError("target gone")

        monkeypatch.setattr(browser_history, "reopen_fresh", reopen_fresh)
    else:
        # The guard resolves the page once before the verb (the probe is skipped by _allow); the history check is next.
        monkeypatch.setattr(browser_cdp, failing, _fail_after(failing, browser_cdp, calls, 1 if failing == "page_endpoint" else 0))
    if blank != "works":
        real = saved.owner._run_admitted

        async def run_admitted(runtime, args, **kwargs):
            if tuple(args) == ("open", "about:blank"):
                raise asyncio.CancelledError() if blank == "cancelled" else BrowserSessionError("browser is gone")
            return await real(runtime, args, **kwargs)

        monkeypatch.setattr(saved.owner, "_run_admitted", run_admitted)
    expected = asyncio.CancelledError if blank == "cancelled" else (BrowserSessionError, RuntimeError)
    with pytest.raises(expected):
        await saved.owner.run("a", ["back"])
    blanked = [call for call in saved.calls if call[-2:] == ("open", "about:blank")]
    if blank == "works":
        assert len(blanked) == 1
    else:
        # Nothing could blank the page, so the session is gone and the next read has nothing to read.
        assert "a" not in saved.owner._sessions
        with pytest.raises(BrowserSessionError, match="no longer open"):
            await saved.owner.run("a", ["snapshot"], session="existing")
    await saved.owner.shutdown()


async def test_a_close_that_fails_after_a_failed_blank_is_recorded_and_the_next_command_starts_fresh(saved, monkeypatch, caplog):
    """The restored page may still be open, so the close failure is logged and the browser's leftovers are
    stopped; the session is dropped rather than blocked, and the next command gets a fresh browser."""
    from host_access.browser_sessions import BrowserSessionCleanupError
    await _held_page(saved, monkeypatch, [])
    seen = []

    async def reopen_fresh(_endpoint):
        raise RuntimeError("target gone")

    monkeypatch.setattr(browser_history, "reopen_fresh", reopen_fresh)
    real = saved.owner._run_admitted

    async def run_admitted(runtime, args, **kwargs):
        seen.append(runtime)
        if tuple(args) == ("open", "about:blank"):
            raise BrowserSessionError("browser is gone")
        return await real(runtime, args, **kwargs)

    real_end = commands.end_session
    failed = []

    async def end_session(*args, **kwargs):
        # Fails inside the real close once, so the close's own failure recording is what's under test.
        if not failed:
            failed.append(True)
            raise BrowserSessionCleanupError("browser client settlement is unresolved")
        await real_end(*args, **kwargs)

    monkeypatch.setattr(saved.owner, "_run_admitted", run_admitted)
    monkeypatch.setattr(commands, "end_session", end_session)
    with pytest.raises(RuntimeError, match="target gone"):
        await saved.owner.run("a", ["back"])
    assert "browser close not confirmed (BrowserSessionCleanupError)" in caplog.text
    before = seen[0]
    assert not before.leftover and "daemon=left" not in caplog.text
    assert before.record.terminal_state == "closed" and "a" not in saved.owner._sessions
    monkeypatch.setattr(saved.owner, "_run_admitted", real)
    result = await saved.owner.run("a", ["snapshot"])
    assert "browser restarted" in result and saved.owner._sessions["a"] is not before


COVER_TEXT = ("Element '#pay' is covered by <div class=\"modal\" data-account=\"4417\">Account 4417</div> at its click "
              "point, so the input would land on that element instead.")


@pytest.mark.parametrize("args", [["hover", "#pay"], ["select", "#pay", "Large"], ["scrollintoview", "#pay"]])
@pytest.mark.parametrize(("stderr", "expected"), [
    (COVER_TEXT, verbs.COVERED),
    ("no option labelled 'Large (L)' among: Small (S), Medium (M)", verbs.UNUSABLE),
    ("Element not found. Verify the selector is correct and the element exists in the DOM.", verbs.NOT_FOUND),
])
async def test_a_target_verbs_error_carries_nothing_from_the_page(saved, args, stderr, expected):
    saved.result = type(saved.result)(1, "", stderr)
    result = await saved.owner.run("t1", args)
    assert result == expected
    assert "4417" not in result and "<div" not in result and "Small" not in result
    await saved.owner.shutdown()


async def test_the_error_of_another_command_is_left_as_it_was(saved):
    saved.result = type(saved.result)(1, "", COVER_TEXT)
    assert "Account 4417" in await saved.owner.run("t1", ["click", "#pay"])
    await saved.owner.shutdown()


async def test_a_session_without_a_saved_sign_in_is_unchanged(synthetic_browser, monkeypatch):
    monkeypatch.setattr(browser_launch, "_owner_key", lambda _: None)
    await synthetic_browser.owner.run("a", ["open", "about:blank"])
    assert await synthetic_browser.owner.run("a", ["eval", "1+1"]) == "ok"
    assert await synthetic_browser.owner.run("a", ["press", "Control+a"]) == "ok"
    assert await synthetic_browser.owner.run("a", ["mouse", "wheel", "10"]) == "ok"
    await synthetic_browser.owner.shutdown()


def test_held_pages_reads_only_step_state():
    browser_step_lifecycle._steps.clear()
    browser_step_lifecycle._answers.clear()
    assert not browser_step_lifecycle.held_pages("a")
    browser_step_lifecycle._answers["a"] = {("password", "v"): browser_step_lifecycle.Answer(1)}
    assert browser_step_lifecycle.held_pages("a")
    assert not browser_step_lifecycle.held_pages("b")
    browser_step_lifecycle._answers.clear()


@pytest.mark.parametrize(("arguments", "expected"), [
    ({"action": "press", "key": "Enter"}, ["press", "Enter"]),
    ({"action": "press", "key": "Shift+Tab"}, ["press", "Shift+Tab"]),
    ({"action": "select", "selector": "@e5", "value": "large"}, ["select", "@e5", "large"]),
    ({"action": "scroll"}, ["scroll", "down"]),
    ({"action": "scroll", "direction": "up", "amount": 500}, ["scroll", "up", "500"]),
    ({"action": "scroll", "selector": "#footer"}, ["scrollintoview", "#footer"]),
    ({"action": "hover", "selector": "@e4"}, ["hover", "@e4"]),
    ({"action": "back"}, ["back"]),
    ({"action": "forward"}, ["forward"]),
])
async def test_the_tool_runs_one_fixed_shape_for_the_exact_thread(monkeypatch, arguments, expected):
    from tools import browser_input

    calls = []

    async def run(args, *, thread_id, **_options):
        calls.append((args, thread_id))
        return "ok"

    monkeypatch.setattr(browser_input, "_run", run)
    assert await browser_input.BrowserInputTool().execute(**arguments, _thread_id="authoritative-thread") == "ok"
    assert calls == [(expected, "authoritative-thread")]
    assert commands._saved_command(expected, pane=False)


@pytest.mark.parametrize("arguments", [
    {"action": "press", "key": "Control+a"}, {"action": "press", "key": "F5"}, {"action": "press"},
    {"action": "select", "selector": "@e1"}, {"action": "select", "value": "v"}, {"action": "hover"},
    {"action": "scroll", "direction": "sideways"}, {"action": "reload"},
])
async def test_the_tool_refuses_off_list_input_without_running_a_command(monkeypatch, arguments):
    from tools import browser_input

    async def run(*_args, **_options):
        raise AssertionError("no command should run")

    monkeypatch.setattr(browser_input, "_run", run)
    refused = await browser_input.BrowserInputTool().execute(**arguments, _thread_id="a")
    assert refused.startswith("Error:")
    if arguments.get("key") == "Control+a":
        assert "Shift+Tab" in refused and "browser_fill" in refused


def test_the_schema_holds_the_key_list_and_the_actions():
    from tools.browser_input import ACTIONS, BrowserInputTool

    properties = BrowserInputTool.parameters["properties"]
    assert properties["key"]["enum"] == list(verbs.KEYS)
    assert properties["action"]["enum"] == list(ACTIONS)
    assert BrowserInputTool.parameters["required"] == ["action"]


async def test_the_tool_requires_exact_backend_identity():
    from tools.browser_input import BrowserInputTool

    with pytest.raises(PermissionError, match="thread identity"):
        await BrowserInputTool().execute("back")


def test_the_tool_is_cataloged_in_the_browser_pack():
    from tools.catalog_entries import TOOL_CATALOG

    assert TOOL_CATALOG["browser_input"].category == "browser"
