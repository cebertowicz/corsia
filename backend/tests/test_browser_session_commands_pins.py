"""These pin behaviour of the browser command path ahead of a refactor."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from host_access import (
    browser_cdp, browser_cli, browser_control, browser_dom_write, browser_field_values, browser_identity, browser_output_blanking,
    browser_page_watch, browser_pane_state, browser_saved_fills, browser_session_commands as commands, browser_step_lifecycle as lifecycle,
    browser_tab_script, browser_upload,
)
from host_access.browser_cdp import PasswordProbe
from host_access.browser_session_state import BrowserRuntime, BrowserSessionError, BrowserSessionRecord, BrowserSetupError
from tools.private_runtime_files import BROWSER_STAGING_DIR, private_runtime_path

THREAD = "thread-command-pins"
VISIT = "loader-visit"
LAUNCH_ENV = ("AGENT_BROWSER_INIT_SCRIPTS", "AGENT_BROWSER_EXTENSIONS", "AGENT_BROWSER_PLUGINS",
              "AGENT_BROWSER_ENABLE", "AGENT_BROWSER_RESTORE_CHECK_FN", "AGENT_BROWSER_ARGS")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    held = (lifecycle._steps, lifecycle._answers, lifecycle._sessions, lifecycle._probe_locks,
            browser_control._guarded_visits, browser_saved_fills._saved_fills)
    for each in held:
        each.clear()
    monkeypatch.setattr(browser_output_blanking, "saved_values", frozenset)
    for name in LAUNCH_ENV:
        monkeypatch.delenv(name, raising=False)
    yield
    for each in held:
        each.clear()


# --- _saved_command: the shapes a saved sign-in session refuses -------------------------------------------------

def _staged_shot(name: str) -> str:
    """A screenshot path in the private browser staging folder, where browser_screenshot has the browser write."""
    return str(private_runtime_path(BROWSER_STAGING_DIR) / "corsia-browser-screenshot-x" / name)


REFUSED_ON_A_SAVED_SESSION = [
    ("get", "html"), ("get", "value", "@e1"), ("get", "attr", "@e1", "value"), ("get", "title", "x"),
    ("snapshot", "-c"), ("snapshot", "-i", "-c"), ("snapshot", "#x"), ("snapshot", "-i", "x"),
    ("click",), ("click", "@e1", "@e2"), ("click", "-x"),
    ("wait",), ("wait", "--load", "load"), ("wait", "--text", "x"),
    ("fill", "@e1"), ("fill", "@e1", "a", "b"), ("fill", "-x", "v"),
    ("open",), ("open", "a", "b"), ("open", "javascript:alert(1)"), ("open", "java\nscript:alert(1)"),
    ("open", "JavaScript:alert(1)"),
    ("tab", "1", "2"),
    ("screenshot", _staged_shot("a.png"), _staged_shot("b.png")),
    ("screenshot", "--full", _staged_shot("a.png"), _staged_shot("b.png")),
    ("reload", "x"), ("eval", "1"), ("unknown",),
]


@pytest.mark.parametrize("args", REFUSED_ON_A_SAVED_SESSION)
def test_saved_session_refuses_page_content_reads_and_malformed_arity(args):
    assert commands._saved_command(args, pane=False) is False


@pytest.mark.parametrize("args", [
    ("open", "u", "--headers"), ("open", "u", "extra"), ("set", "viewport", "1", "2"), ("set", "media", "print"),
    ("set", "media", "dark", "x"), ("reload", "x"), ("get", "url", "x"), ("back", "x"), ("snapshot",),
    ("click", "@e1"), ("fill", "a", "b"), ("set", "viewport", "800", "600", "-1"),
])
def test_pane_refuses_every_other_shape(args):
    assert commands._saved_command(args, pane=True) is False


@pytest.mark.parametrize("args", [("fill", "-x", "v"), ("fill", "#a", "x", "y"), ("fill", "#a", "-p"),
                                  ("fill", "#a", "-pios"), ("fill", "#a", "-vq"), ("fill", "#a", "-qv"),
                                  ("fill", "#a", "--headers")])
def test_single_dash_fill_exemption_keeps_these_refusals(args):
    assert commands._saved_command(args, pane=False, single_dash_fill=True) is False


@pytest.mark.parametrize("text", ["-1", "-example"])
def test_single_dash_fill_exemption_admits_ordinary_dash_text_only_when_asked(text):
    args = ("fill", "#a", text)
    assert commands._saved_command(args, pane=False, single_dash_fill=True) is True
    assert commands._saved_command(args, pane=False) is False


# --- _validate ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("thread_id", ["", None])
def test_a_command_without_a_thread_identity_is_refused(thread_id):
    with pytest.raises(BrowserSessionError, match="browser command requires exact thread identity"):
        commands._validate(thread_id, ["open", "u"], 5, None, False)


@pytest.mark.parametrize("args, timeout, show_window", [
    ([], 5, None), (["open", ""], 5, None), (["open", 3], 5, None), (["open", "u"], 0, None),
    (["open", "u"], -1, None), (["open", "u"], 5, "yes"),
])
def test_a_malformed_command_is_refused_as_invalid(args, timeout, show_window):
    with pytest.raises(BrowserSessionError, match="^browser command is invalid$"):
        commands._validate("a", args, timeout, show_window, False)


@pytest.mark.parametrize("verb", ["close", "quit", "exit"])
def test_an_agent_cannot_end_the_browser_with_a_command(verb):
    with pytest.raises(BrowserSessionError, match="^browser close requires owned session teardown$"):
        commands._validate("a", [verb], 5, None, False)


@pytest.mark.parametrize("args", [["open", "about:blank", "--restore-save"], ["open", "about:blank", "--restore-save=x"]])
def test_the_restore_save_option_is_refused_as_a_saved_sign_in_read(args):
    with pytest.raises(BrowserSessionError, match=commands._SECRET_REFUSAL):
        commands._validate("a", args, 5, None, False)


# --- _script_config: launch hooks that refuse a saved session -----------------------------------------------

@pytest.mark.parametrize("key", ["initScripts", "init_scripts", "init-scripts", "initscript", "extensions",
                                 "extension", "plugins", "enable", "restoreCheckFn", "restore_check_fn", "args"])
def test_a_launch_hook_in_the_native_config_is_detected_under_any_key_spelling(key):
    assert commands._script_config({key: ["x"]}) is True


def test_an_empty_launch_hook_in_the_native_config_is_not_detected():
    assert commands._script_config({"plugins": [], "extensions": ""}) is False


@pytest.mark.parametrize("name", [name for name in LAUNCH_ENV if name != "AGENT_BROWSER_ARGS"])
def test_a_launch_hook_in_the_backend_environment_is_detected(monkeypatch, name):
    monkeypatch.setenv(name, "x")
    assert commands._script_config({}) is True


def test_a_load_extension_launch_argument_in_the_backend_environment_is_detected(monkeypatch):
    monkeypatch.setenv("AGENT_BROWSER_ARGS", "--Headless --LOAD-EXTENSION=/tmp/x")
    assert commands._script_config({}) is True
    monkeypatch.setenv("AGENT_BROWSER_ARGS", "--headless")
    assert commands._script_config({}) is False


# --- run and _run_action through the real command path ------------------------------------------------------

def _snapshot(text: str) -> browser_cli.CommandResult:
    return browser_cli.CommandResult(0, json.dumps({"success": True, "data": {"snapshot": text, "refs": {"e3": {"role": "textbox", "name": "Key"}}}}), "")


def _page(visit: str):
    async def probe(*_args):
        return PasswordProbe(visit, "example.com", frozenset(), "target-1", present_nodes=frozenset(), shown_nodes=frozenset())

    return probe


class Driver:
    """One owner and runtime; `go` runs an agent (or pane) command through `commands.run`."""

    def __init__(self, monkeypatch, *, session="session-1", profile=None, notice=None, binding=object(), page=None,
                 output="ok", pane_open=False, model_prefix=""):
        self.monkeypatch = monkeypatch
        self.ran: list[tuple[str, ...]] = []
        self.documents: list[str | None] = []  # the document each script was held to
        self.runtime = BrowserRuntime(BrowserSessionRecord(THREAD, session, binding=binding, profile=profile,
                                                           profile_notice=notice))
        runtime, ran = self.runtime, self.ran

        class Owner:
            _queued_actions = _active_commands = 0
            _native = SimpleNamespace(version="0.31.3")

            async def _pin_native(self):
                pass

            async def _admit(self, *_args, **_kwargs):
                return runtime

            def _assert_admitted(self, _runtime, _lease_id):
                pass

            async def _run_admitted(self, _runtime, command_args, **_kwargs):
                ran.append(tuple(command_args))
                if page is not None and tuple(command_args) == ("snapshot",):
                    return page, False
                return browser_cli.CommandResult(0, output, ""), False

            def _model_result(self, result, _record):
                return model_prefix + result.stdout

            def session_identity(self, _thread_id):
                return runtime.record.session

        self.owner = Owner()

        async def endpoint(_command):
            return "ws://page"

        async def finished(*_args):
            pass

        monkeypatch.setattr(browser_cli, "check_local_mode", lambda _args: {})
        async def no_pages(_runtime, _run):
            return frozenset()

        async def script(on_tab, text, document, _timeout):
            assert on_tab == "ws://page"
            ran.append(("eval", text))
            self.documents.append(document)
            return browser_cli.CommandResult(0, output, "")

        monkeypatch.setattr(browser_tab_script, "_evaluate", script)
        monkeypatch.setattr(browser_cdp, "page_endpoint", endpoint)
        monkeypatch.setattr(browser_page_watch, "pages_open", no_pages)
        monkeypatch.setattr(browser_cdp, "page_password_probe", lambda _endpoint, known: _page(VISIT)(known))
        monkeypatch.setattr(browser_pane_state, "has_pane", lambda _thread: pane_open)
        monkeypatch.setattr(browser_pane_state, "agent_acted", lambda _thread: None)
        monkeypatch.setattr(browser_pane_state, "page_command_starting", lambda *_args: None)
        monkeypatch.setattr(browser_pane_state, "page_command_finished", finished)

    async def go(self, args, *, pane=False, navigation_url=None, notice=True):
        return await commands.run(self.owner, THREAD, args, lease_id=None, timeout=5, show_window=None,
                                  session=self.runtime.record.session, pane=pane, navigation_url=navigation_url,
                                  notice=notice)


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_fill", [True, False])
async def test_a_snapshot_in_a_filled_field_visit_returns_its_values_hidden(monkeypatch, saved_fill):
    if saved_fill:
        browser_saved_fills.mark_saved_fill(THREAD, "session-1", VISIT)
    else:
        monkeypatch.setattr(lifecycle, "finished_visit", lambda _thread, visit: visit == VISIT)
    page = _snapshot('- heading "Form" [level=1]\n- textbox "Key" [ref=e3]: typedvalue-77')
    result = await Driver(monkeypatch, page=page).go(("snapshot",))
    assert "typedvalue-77" not in result
    assert json.loads(result)["data"]["snapshot"] == '- heading "Form" [level=1]\n- textbox "Key" [ref=e3]: [value hidden]'


@pytest.mark.asyncio
async def test_a_long_snapshots_values_are_hidden_off_the_event_loop(monkeypatch):
    monkeypatch.setattr(lifecycle, "finished_visit", lambda _thread, visit: visit == VISIT)
    threads, hide = [], browser_field_values.hidden_snapshot
    monkeypatch.setattr(browser_field_values, "hidden_snapshot", lambda result, **form: threads.append(
        (threading.current_thread(), form)) or hide(result, **form))
    for args in (("snapshot",), ("snapshot", "-i")):
        await Driver(monkeypatch, page=_snapshot('- textbox "Key" [ref=e3]: typedvalue-77')).go(args)
    assert [form for _, form in threads] == [{"interactive": False}, {"interactive": True}]
    assert threading.current_thread() not in [thread for thread, _ in threads]


@pytest.mark.asyncio
async def test_a_snapshot_outside_a_filled_field_visit_is_returned_as_the_page_gave_it(monkeypatch):
    page = _snapshot('- textbox "Key" [ref=e3]: plainvalue')
    assert await Driver(monkeypatch, page=page).go(("snapshot",)) == page.stdout


@pytest.mark.asyncio
async def test_a_fill_on_a_dropdown_in_an_unsaved_session_runs_as_a_select(monkeypatch):
    async def dropdown(_run, _endpoint, selector):
        return selector == "#size"

    monkeypatch.setattr(browser_dom_write, "is_dropdown", dropdown)
    driver = Driver(monkeypatch)
    await driver.go(("fill", "#size", "Large"))
    assert driver.ran == [("select", "#size", "Large")]


@pytest.mark.asyncio
async def test_a_fill_on_a_dropdown_in_a_saved_sign_in_session_is_refused_before_anything_runs(monkeypatch):
    async def dropdown(_run, _endpoint, _selector):
        return True

    monkeypatch.setattr(browser_dom_write, "is_dropdown", dropdown)
    driver = Driver(monkeypatch, profile="saved")
    with pytest.raises(BrowserSessionError, match="a fill can't choose a dropdown's option. Nothing was changed"):
        await driver.go(("fill", "#size", "Large"))
    assert driver.ran == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, says", [
    (browser_cli.CommandResult(1, '{"success": false, "error": "Element not found"}', ""), "so nothing was filled"),
    (browser_cli.CommandResult(1, "", "", timed_out=True), "busy with an earlier command"),
], ids=["failed", "no answer in time"])
async def test_a_fill_whose_target_cant_be_read_is_never_sent(monkeypatch, answer, says):
    driver = Driver(monkeypatch)

    async def run(_runtime, args, **_kwargs):
        driver.ran.append(tuple(args))
        return answer, False

    driver.owner._run_admitted = run
    with pytest.raises(BrowserSessionError, match=says) as failed:
        await driver.go(("fill", "#size", "Large"))
    assert (driver.ran, failed.value.may_have_run) == ([("get", "html", "#size")], False)


@pytest.mark.asyncio
async def test_an_upload_attaches_on_the_checked_page_and_returns_its_address(monkeypatch):
    attached = []

    async def attach(_command, endpoint, ref, paths, _timeout, thread_id):
        attached.append((endpoint, ref, tuple(paths), thread_id))
        return "https://after.example/"

    monkeypatch.setattr(browser_upload, "attach", attach)
    driver = Driver(monkeypatch, output="native-output", model_prefix="model:")
    result = await driver.go(("upload", "@e1", "/tmp/a.pdf", "/tmp/b.pdf"))
    assert result == "https://after.example/"
    assert attached == [("ws://page", "@e1", ("/tmp/a.pdf", "/tmp/b.pdf"), THREAD)]
    assert driver.ran == []


@pytest.mark.asyncio
async def test_an_upload_without_a_checked_page_is_refused(monkeypatch):
    driver = Driver(monkeypatch)
    with pytest.raises(BrowserSessionError, match="^there is no page open to upload to$"):
        await commands._run_action(driver.owner, driver.runtime, THREAD, ("upload", "@e1", "/tmp/a.pdf"), None, 5, True)
    assert driver.ran == []


@pytest.mark.asyncio
async def test_a_tab_switch_tells_the_pane_the_target_changed_but_a_tab_list_does_not(monkeypatch):
    changed = []
    monkeypatch.setattr(browser_pane_state, "target_changed", lambda thread: changed.append(thread))
    driver = Driver(monkeypatch)
    await driver.go(("tab", "list"))
    assert changed == []
    await driver.go(("tab", "t2"))
    assert changed == [THREAD]


@pytest.mark.asyncio
async def test_a_dom_write_with_the_pane_open_runs_in_the_page_and_never_through_the_native_cli(monkeypatch):
    seen = []

    async def counted(_command, endpoint, args, thread_id, _acted):
        seen.append((endpoint, tuple(args), thread_id))
        return "written"

    monkeypatch.setattr(browser_dom_write, "counted_shared_action", counted)
    driver = Driver(monkeypatch, pane_open=True)
    assert await driver.go(("click", "@e1")) == "written"
    assert seen == [("ws://page", ("click", "@e1"), THREAD)]
    assert driver.ran == []


@pytest.mark.asyncio
async def test_the_profile_notice_is_appended_once_and_only_to_an_agents_command_that_asks_for_it(monkeypatch):
    driver = Driver(monkeypatch, profile="saved", notice="PROFILE NOTICE")
    assert await driver.go(("get", "title"), notice=False) == "ok"
    assert await driver.go(("get", "title"), pane=True) == "ok"
    assert await driver.go(("get", "title")) == "ok\nPROFILE NOTICE"
    assert await driver.go(("get", "title")) == "ok"


@pytest.mark.asyncio
async def test_the_trusted_navigation_command_is_rewritten_to_the_normalised_address(monkeypatch):
    driver = Driver(monkeypatch)
    await driver.go(("eval", f"location.href = {json.dumps('example.com/x')}; 'navigating'"), navigation_url="example.com/x")
    assert driver.ran == [("eval", f"location.href = {json.dumps('https://example.com/x')}; 'navigating'")]
    assert driver.documents == [None]


@pytest.mark.asyncio
async def test_an_agents_script_is_held_to_the_document_that_was_checked(monkeypatch):
    driver = Driver(monkeypatch)
    await driver.go(("eval", "document.title"))
    assert (driver.ran, driver.documents) == ([("eval", "document.title")], [VISIT])


@pytest.mark.asyncio
async def test_a_browser_identity_failure_becomes_a_setup_error_with_the_same_text(monkeypatch):
    def refuse(_args):
        raise browser_identity.BrowserIdentityError("identity text")

    monkeypatch.setattr(browser_cli, "check_local_mode", refuse)
    with pytest.raises(BrowserSetupError) as raised:
        await commands.run(SimpleNamespace(), THREAD, ("get", "title"), lease_id=None, timeout=5, show_window=None,
                           session="session-1")
    assert str(raised.value) == "identity text"
