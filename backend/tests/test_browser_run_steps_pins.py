"""These pin behaviour of the guarded browser setup steps ahead of a refactor."""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from host_access import browser_cli, browser_control
from tools import browser_run_steps

DOMAINS = ["google.com"]
HOME = "https://console.cloud.google.com/home"
OFF_SITE = "https://evil.example/path"


def _file(*steps, **extra):
    return {"domains": list(DOMAINS), "steps": [dict(step) if isinstance(step, dict) else step for step in steps], **extra}


GOTO = {"id": "go", "says": "Open the console", "action": "goto", "url": HOME}
CLICK = {"id": "press", "says": "Press the button", "action": "click", "selector": "#go"}
TYPE = {"id": "enter", "says": "Type the name", "action": "type", "selector": "#name", "value": "x"}
WAIT_SELECTOR = {"id": "ready", "says": "Wait for it", "action": "wait_for", "selector": "#ready", "timeout": 5}
WAIT_MS = {"id": "pause", "says": "Wait a moment", "action": "wait_for", "ms": 500}


# --- _validate ----------------------------------------------------------------------------------------------

def test_a_well_formed_steps_file_is_accepted():
    data = _file(GOTO, {"id": "again", "says": "Reload", "action": "goto", "reload": True}, CLICK, TYPE, WAIT_SELECTOR,
                 WAIT_MS, note="a note")
    assert browser_run_steps._validate(data) is None


@pytest.mark.parametrize("data", [
    [], "text", {"domains": DOMAINS}, {"steps": []}, {"domains": DOMAINS, "steps": [GOTO], "extra": 1},
])
def test_a_steps_file_without_exactly_domains_and_steps_is_refused(data):
    assert browser_run_steps._validate(data) == "steps file must contain domains and steps"


@pytest.mark.parametrize("domains", [[], "google.com", [""], [3]])
def test_a_steps_file_needs_a_non_empty_list_of_domains(domains):
    assert browser_run_steps._validate({"domains": domains, "steps": [GOTO]}) == "domains must be a non-empty list"


@pytest.mark.parametrize("sequence", [[], "steps", {}])
def test_a_steps_file_needs_a_non_empty_list_of_steps(sequence):
    assert browser_run_steps._validate({"domains": DOMAINS, "steps": sequence}) == "steps must be a non-empty list"


@pytest.mark.parametrize("step", ["go", {"id": "a", "says": "s"}, {"id": "a", "action": "click"}, {"says": "s", "action": "click"}])
def test_every_step_needs_an_id_says_and_action(step):
    assert browser_run_steps._validate(_file(step)) == "each step needs id, says and action"


@pytest.mark.parametrize("identifier, says", [("", "s"), (3, "s"), ("a", ""), ("a", 3)])
def test_every_step_needs_a_non_empty_text_id_and_says(identifier, says):
    step = dict(CLICK, id=identifier, says=says)
    assert browser_run_steps._validate(_file(step)) == "each step needs a unique id and says"


def test_two_steps_cannot_share_an_id():
    assert browser_run_steps._validate(_file(CLICK, CLICK)) == "each step needs a unique id and says"


@pytest.mark.parametrize("action", ["eval", "script", "", 3])
def test_a_step_action_outside_the_four_known_ones_is_refused(action):
    assert browser_run_steps._validate(_file(dict(CLICK, action=action))) == "step action must be goto, click, type or wait_for"


@pytest.mark.parametrize("step", [
    {"action": "goto", "url": OFF_SITE},
    {"action": "goto", "url": "file:///etc/passwd"},
    {"action": "goto", "url": "ftp://console.cloud.google.com/x"},
    {"action": "goto", "url": 3},
    {"action": "goto", "reload": "yes"},
    {"action": "goto"},
])
def test_a_goto_must_use_an_http_url_on_a_listed_domain_or_reload(step):
    refusal = "goto must use an allowed http(s) URL or reload"
    assert browser_run_steps._validate(_file({"id": "a", "says": "s", **step})) == refusal


def test_a_click_needs_a_text_selector():
    assert browser_run_steps._validate(_file({"id": "a", "says": "s", "action": "click"})) == "click needs a selector"
    assert browser_run_steps._validate(_file({"id": "a", "says": "s", "action": "click", "selector": 3})) == "click needs a selector"


@pytest.mark.parametrize("extra", [{}, {"selector": "#a"}, {"value": "v"}, {"selector": 3, "value": "v"}, {"selector": "#a", "value": 3}])
def test_a_type_needs_a_text_selector_and_a_text_value(extra):
    assert browser_run_steps._validate(_file({"id": "a", "says": "s", "action": "type", **extra})) == "type needs selector and value"


@pytest.mark.parametrize("extra", [
    {}, {"selector": "#a"}, {"selector": "#a", "timeout": 0}, {"selector": "#a", "timeout": -1},
    {"selector": "#a", "timeout": "5"}, {"selector": "#a", "timeout": 5, "ms": 500}, {"timeout": 5},
    {"ms": 0}, {"ms": -5}, {"ms": "500"}, {"ms": 500, "timeout": 5}, {"selector": "#a", "ms": 500},
])
def test_a_wait_for_needs_a_selector_with_a_positive_timeout_or_a_positive_ms_alone(extra):
    refusal = "wait_for needs selector and positive timeout, or positive ms"
    assert browser_run_steps._validate(_file({"id": "a", "says": "s", "action": "wait_for", **extra})) == refusal


# --- _load --------------------------------------------------------------------------------------------------

def test_an_unreadable_or_malformed_steps_file_is_reported_as_unknown(tmp_path, monkeypatch):
    from tests.test_browser_run_steps import installed_skill

    steps = installed_skill(tmp_path, monkeypatch)
    (steps / "bad.json").write_text("{", encoding="utf-8")
    assert browser_run_steps._load("example/bad", "thread", None) == (None, "unknown steps file")
    assert browser_run_steps._load("example/none", "thread", None) == (None, "unknown steps file")


def test_a_steps_file_that_is_not_an_object_comes_back_with_its_shape_error(tmp_path, monkeypatch):
    from tests.test_browser_run_steps import installed_skill

    steps = installed_skill(tmp_path, monkeypatch)
    (steps / "list.json").write_text("[1]", encoding="utf-8")
    assert browser_run_steps._load("example/list", "thread", None) == ([1], "steps file must contain domains and steps")


# --- BrowserRunStepsTool._execute ---------------------------------------------------------------------------

class Page:
    """A fake guarded session: `wait` answers come from `waits`, a `get` reads the page, everything else is "ok"."""

    def __init__(self, monkeypatch, steps, *, url=HOME, title="Console", waits=(), title_answer=None):
        self.calls: list[list[str]] = []
        self.waits = list(waits)
        self.url, self.title, self.title_answer = url, title, title_answer
        monkeypatch.setattr(browser_run_steps, "_load", lambda *_args: (deepcopy(steps), None))
        monkeypatch.setattr(browser_run_steps, "_call", self.run)

        async def checked(args, *, trusted_check, **kwargs):
            value = await self.run(args, **kwargs)
            return value, trusted_check(value)

        monkeypatch.setattr(browser_run_steps, "_run_owned_checked", checked)

    async def run(self, args, **_kwargs):
        self.calls.append(list(args))
        if args[0] == "get":
            if args[1] == "title" and self.title_answer is not None:
                return self.title_answer
            return json.dumps({"title": self.title} if args[1] == "title" else {"url": self.url})
        if args[0] == "wait":
            assert len([call for call in self.calls if call[0] == "wait"]) <= 4, "wait retried without end"
            return self.waits.pop(0) if self.waits else "ok"
        return "ok"

    def commands(self):
        return [call for call in self.calls if call[0] != "get"]


async def _execute(**kwargs):
    return json.loads(await browser_run_steps.BrowserRunStepsTool().execute("example/steps", _thread_id="thread", **kwargs))


@pytest.mark.asyncio
async def test_a_start_at_that_names_no_step_is_refused(monkeypatch):
    Page(monkeypatch, _file(GOTO, CLICK))
    assert await _execute(start_at="nope") == {"ok": False, "error": "start_at must name a step"}


@pytest.mark.asyncio
async def test_a_guard_refusal_while_checking_the_page_before_a_click_stops_at_that_step(monkeypatch):
    page = Page(monkeypatch, _file(GOTO, CLICK), title_answer=f"Error: {browser_control.PASSWORD_PAGE}")
    result = await _execute(start_at="press")
    assert result == {"ok": False, "step": "press", "says": "Press the button",
                      "message": browser_control.PASSWORD_PAGE, "start_at": "press"}
    assert page.commands() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [GOTO, WAIT_MS])
async def test_a_goto_or_a_timed_wait_runs_without_first_checking_the_page(monkeypatch, first):
    page = Page(monkeypatch, _file(first), url=OFF_SITE)
    await _execute()
    assert page.calls[0] == (["open", HOME] if first is GOTO else ["wait", "500"])


@pytest.mark.asyncio
@pytest.mark.parametrize("step", [CLICK, TYPE])
async def test_a_click_or_a_type_checks_the_page_before_it_runs(monkeypatch, step):
    page = Page(monkeypatch, _file(step), url=OFF_SITE)
    result = await _execute()
    assert result["ok"] is False and result["step"] == step["id"]
    assert page.commands() == []
    assert [call[:2] for call in page.calls] == [["get", "title"], ["get", "url"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "\n" + browser_control.STEP_NOT_RECORDED], ids=["alone", "with-a-note"])
async def test_a_selector_wait_that_times_out_is_a_miss_that_reports_what_the_page_shows(monkeypatch, note):
    clock = iter([0, 100, 100, 100])
    monkeypatch.setattr(browser_run_steps, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    page = Page(monkeypatch, _file(WAIT_SELECTOR), waits=[browser_cli.WAIT_TIMED_OUT + note])
    result = await _execute()
    assert result == {"ok": False, "step": "ready", "says": "Wait for it",
                      "saw": {"title": "Console", "url_path": "/home", "missing": "#ready"}}
    assert [call for call in page.calls if call[0] == "wait"] == [["wait", "#ready"]]


@pytest.mark.asyncio
async def test_a_selector_wait_is_not_retried_after_a_guard_refusal(monkeypatch):
    monkeypatch.setattr(browser_run_steps, "time", SimpleNamespace(monotonic=lambda: 0))
    monkeypatch.setattr(browser_run_steps, "asyncio", SimpleNamespace(sleep=_no_sleep, to_thread=asyncio.to_thread))
    page = Page(monkeypatch, _file(WAIT_SELECTOR), waits=[f"Error: {browser_control.PASSWORD_PAGE}"])
    result = await _execute()
    assert result["message"] == browser_control.PASSWORD_PAGE and result["start_at"] == "ready"
    assert [call for call in page.calls if call[0] == "wait"] == [["wait", "#ready"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "\n" + browser_control.STEP_NOT_RECORDED], ids=["alone", "with-a-note"])
async def test_a_selector_wait_that_times_out_is_tried_again_before_its_deadline(monkeypatch, note):
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(browser_run_steps, "time", SimpleNamespace(monotonic=lambda: 0))
    monkeypatch.setattr(browser_run_steps, "asyncio", SimpleNamespace(sleep=sleep, to_thread=asyncio.to_thread))
    page = Page(monkeypatch, _file(WAIT_SELECTOR), waits=[browser_cli.WAIT_TIMED_OUT + note, "ok"])
    assert await _execute() == {"ok": True, "steps": ["ready"]}
    assert [call for call in page.calls if call[0] == "wait"] == [["wait", "#ready"]] * 2
    assert pauses == [browser_run_steps._RETRY_PAUSE_S]


async def _no_sleep(_seconds):
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "\n" + browser_control.STEP_NOT_RECORDED], ids=["alone", "with-a-note"])
async def test_a_wait_in_milliseconds_that_times_out_stops_the_run(monkeypatch, note):
    page = Page(monkeypatch, _file(WAIT_MS, CLICK), waits=[browser_cli.WAIT_TIMED_OUT + note])
    result = await _execute()
    assert result["ok"] is False and result["step"] == "pause"
    assert page.commands() == [["wait", "500"]]


@pytest.mark.asyncio
async def test_a_page_titled_like_a_timed_out_wait_does_not_stop_the_goto_that_opened_it(monkeypatch):
    Page(monkeypatch, _file(GOTO), title=browser_cli.WAIT_TIMED_OUT)

    async def opened(args, **_kwargs):
        return f"{browser_cli.WAIT_TIMED_OUT}\n{HOME}"

    monkeypatch.setattr(browser_run_steps, "_call", opened)
    assert await _execute() == {"ok": True, "steps": ["go"]}
