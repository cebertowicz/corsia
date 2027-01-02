from __future__ import annotations

import asyncio
import json

import pytest

from host_access import browser_agent_verbs, browser_cli, browser_control, browser_dom_write, browser_output_blanking
from host_access.browser_sessions import BrowserSessionCleanupError, BrowserSessionError, BrowserSetupError
from tests.skill_sidecar_helpers import POINTER
from tools import browser_run_steps, browser_runtime

NOT_FOUND = browser_agent_verbs.NOT_FOUND


@pytest.fixture
def tool():
    return browser_run_steps.BrowserRunStepsTool()


def mock_call(monkeypatch, fake_run):
    monkeypatch.setattr(browser_run_steps, "_call", fake_run)

    async def checked(args, *, trusted_check, **kwargs):
        value = await fake_run(args, **kwargs)
        return value, trusted_check(value)

    monkeypatch.setattr(browser_run_steps, "_run_owned_checked", checked)


async def invoke(tool, monkeypatch, responses, **kwargs):
    calls = []

    async def fake_run(args, **run_kwargs):
        calls.append((args, run_kwargs))
        return responses.pop(0)

    mock_call(monkeypatch, fake_run)
    result = await tool.execute("google-setup/console-project", _thread_id="thread", **kwargs)
    return json.loads(result), calls


def page_at(url, calls):
    async def fake_run(args, **_run_kwargs):
        calls.append(args)
        # The session renders a `get` as agent-browser's data object, as it does on a real page.
        return "ok" if args[0] != "get" else json.dumps({"title": "Console"} if args[1] == "title" else {"url": url})

    return fake_run


@pytest.mark.asyncio
async def test_site_check_uses_real_url_but_only_returns_hidden_output(monkeypatch):
    from host_access import browser_output_blanking

    secret = "12345678"
    address = f"https://{secret}.example.com/path/{secret}"
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    monkeypatch.setattr(browser_output_blanking, "saved_values", lambda: frozenset({secret}))
    monkeypatch.setattr(browser_run_steps, "registrable_domain", lambda host: "example.com" if host.endswith(".example.com") else "")

    async def run_browser(_thread_id, args, **_kwargs):
        return json.dumps({"title": "Console"}) if args == ["get", "title"] else json.dumps({"url": address})

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    saw, allowed, refusal = await browser_run_steps._saw("thread", "action", {"example.com"})
    assert allowed and refusal is None
    assert saw["url_path"] == ""  # the hidden host is not a parseable URL
    assert address not in str(saw) and secret not in str(saw)
    assert not browser_run_steps._allowed("https://[hidden].example.com/", {"example.com"})
    def invalid_domain(_host):
        raise ValueError(address)
    monkeypatch.setattr(browser_run_steps, "registrable_domain", invalid_domain)
    assert not browser_run_steps._allowed(address, {"example.com"})
    saw, allowed, refusal = await browser_run_steps._saw("thread", "action", {"example.com"})
    assert not allowed and refusal is None
    assert address not in str(saw) and secret not in str(saw)

    async def error(_thread_id, args, **_kwargs):
        if args == ["get", "title"]:
            return "Console"
        raise BrowserSessionError(f"bad URL {address}")

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", error)
    with pytest.raises(browser_runtime.BrowserOwnerError) as exc:
        await browser_run_steps._saw("thread", "action", {"example.com"})
    assert address not in str(exc.value) and secret not in str(exc.value)


@pytest.mark.asyncio
async def test_runs_a_server_owned_file_successfully(tool, monkeypatch):
    calls = []
    mock_call(monkeypatch, page_at("https://console.cloud.google.com/one", calls))

    result = json.loads(await tool.execute("google-setup/console-project", _thread_id="thread"))

    assert result == {"ok": True, "steps": ["project-page", "project-name", "project-create", "project-ready"]}
    assert calls[0] == ["open", "https://console.cloud.google.com/projectcreate"]


@pytest.mark.asyncio
async def test_project_resume_stops_before_api_enablement(tool, monkeypatch):
    calls = []
    mock_call(monkeypatch, page_at("https://console.cloud.google.com/home", calls))

    result = json.loads(await tool.execute("google-setup/console-project", start_at="project-ready", _thread_id="thread"))

    assert result == {"ok": True, "steps": ["project-ready"]}
    assert not any(args[0] == "open" or args[0] == "click" for args in calls)


@pytest.mark.asyncio
async def test_off_domain_page_never_receives_a_type_or_click(tool, monkeypatch):
    calls = []
    mock_call(monkeypatch, page_at("https://evil.example.test/login", calls))

    result = json.loads(await tool.execute("google-setup/console-client", start_at="client-name", _thread_id="thread"))

    assert result == {"ok": False, "steps": [], "step": "client-name", "says": "Name the client CORSIA.",
                      "saw": {"title": "Console", "url_path": "/login", "missing": 'role=textbox[name="Name"]'}}
    assert all(args[0] == "get" for args in calls)


@pytest.mark.asyncio
async def test_miss_returns_only_safe_shape_without_page_text(tool, monkeypatch):
    secret = "client_secret_should_not_escape"
    result, _calls = await invoke(tool, monkeypatch, [NOT_FOUND, "Console", "https://console.cloud.google.com/projectcreate"])

    assert result == {"ok": False, "step": "project-page", "says": "Open Google Cloud's project page.",
                      "saw": {"title": "Console", "url_path": "/projectcreate", "missing": "action"}}
    assert secret not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("error,message", [
    (BrowserSetupError("agent-browser is missing"), BrowserSetupError("agent-browser is missing").tool_message),
    (BrowserSessionCleanupError("unverified"), BrowserSessionCleanupError("unverified").tool_message),
    (BrowserSessionCleanupError("pending", recovery="pending"), BrowserSessionCleanupError("pending", recovery="pending").tool_message),
    (BrowserSessionError("the browser is no longer open"), "Error: the browser is no longer open"),
    (Exception("failure"), f"Error: {browser_runtime.COMMAND_FAILED}"),
])
@pytest.mark.parametrize("before,start_at,ran,step,may_have_run", [
    ([], None, [], "project-page", True),  # the step's own command
    (["ok"], None, ["project-page"], "project-name", False),  # the look after it: the step has run
    (["ok", "Console"], None, ["project-page"], "project-name", False),
    ([NOT_FOUND], None, [], "project-page", False),  # the look after a step that couldn't be done
    ([NOT_FOUND, "Console"], None, [], "project-page", False),
    ([], "project-ready", [], "project-ready", True),
    ([], "project-name", [], "project-name", False),  # the look before the step
    (["Console"], "project-name", [], "project-name", False),
    (["ok"], "project-ready", ["project-ready"], None, False),  # the look after the last step: none is left
])
async def test_owner_error_names_the_step_to_go_on_from(tool, monkeypatch, error, message, before, start_at, ran, step,
                                                         may_have_run):
    responses = list(before)
    calls = []
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    async def run_browser(thread_id, args, **kwargs):
        calls.append(args)
        if responses:
            return responses.pop(0)
        raise error
    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = json.loads(await tool.execute("google-setup/console-project", start_at=start_at, _thread_id="thread"))
    assert (result["ok"], result["error"], result["steps"]) == (False, message.removeprefix("Error: "), ran)
    may_have_run = may_have_run and not isinstance(error, BrowserSetupError)  # raised before anything starts
    assert (result.get("step"), result.get("may_have_run", False)) == (step, may_have_run)
    assert ("says" in result) is (step is not None)
    assert "start_at" not in result  # a skill reads it as "this page is the person's"
    assert len(calls) == len(before) + 1


@pytest.mark.asyncio
async def test_wait_does_not_retry_browser_session_error(tool, monkeypatch):
    calls = []
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    async def run_browser(thread_id, args, **kwargs):
        calls.append(args)
        raise BrowserSessionError("the browser is no longer open")
    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = json.loads(await tool.execute("google-setup/console-project", start_at="project-ready", _thread_id="thread"))
    assert result["error"] == "the browser is no longer open" and result["step"] == "project-ready"
    assert len(calls) == 1 and calls[0][0] == "wait"


def _before_it_acts(error):
    error.may_have_run = False
    return error


CREATE = ["click", 'role=button[name="Create"s]']


async def _create_ends(tool, monkeypatch, ending):
    """The run from the client's name on, with ``ending`` raised or answered at the click that creates the client."""
    calls = []
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def run_browser(thread_id, args, **kwargs):
        calls.append(args)
        if args == CREATE:
            if isinstance(ending, Exception):
                raise ending
            return ending
        if args[0] == "get":
            return json.dumps({"title": "Console"} if args[1] == "title" else {"url": "https://console.cloud.google.com/auth/clients"})
        return "ok"

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    return json.loads(await tool.execute("google-setup/console-client", start_at="client-name", _thread_id="thread")), calls


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "\nThe step couldn't be recorded."])
async def test_a_click_that_timed_out_may_have_run(tool, monkeypatch, note):
    """Its client gave up and the browser may still be doing it. The answer comes back as text, not as an error raised."""
    timed_out = browser_cli.render_model_result(browser_cli.CommandResult(-1, "", "", timed_out=True), redactions={})
    result, calls = await _create_ends(tool, monkeypatch, timed_out + note)
    assert result == {"ok": False, "error": (timed_out + note).removeprefix("Error: "), "steps": ["client-name"],
                      "step": "client-create", "says": result["says"], "may_have_run": True}
    assert calls[-1] == CREATE  # the page isn't looked at: the browser is busy, and what the click opened may show a secret


def _answered(text):
    return browser_cli.render_model_result(browser_cli.CommandResult(1, json.dumps({"success": False, "error": text}), ""),
                                           redactions={})


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,says", [
    (_answered("Operation timed out. The page may still be loading or the element may not exist."), browser_runtime.COMMAND_FAILED),
    (_answered("CDP command timed out: Input.dispatchMouseEvent"), browser_runtime.COMMAND_FAILED),
    (_answered("CDP response channel closed"), browser_runtime.COMMAND_FAILED),
    (_answered("Evaluation error: Account 4417"), browser_runtime.COMMAND_FAILED),  # it can quote the page
    (_answered(""), browser_runtime.COMMAND_FAILED),
    # the click may have worked: only its answer was withheld
    (browser_output_blanking.UNCHECKED, browser_output_blanking.UNCHECKED.removeprefix("Error: ")),
])
async def test_a_click_answered_with_an_error_may_have_run(tool, monkeypatch, answer, says):
    result, calls = await _create_ends(tool, monkeypatch, answer)
    assert result == {"ok": False, "error": says, "steps": ["client-name"],
                      "step": "client-create", "says": result["says"], "may_have_run": True}
    assert calls[-1] == CREATE


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "Element not found. Verify the selector is correct and the element exists in the DOM.",
    "Element not found: role=button",
    "Element exists but is not visible. Wait for it to become visible or scroll it into view.",
    "Element '#create' is covered by <div>Account 4417</div> at its click point, so the input would land on that element instead.",
])
async def test_a_click_with_no_target_to_act_on_is_a_miss(tool, monkeypatch, text):
    """agent-browser says so before it presses, and what covers the target can hold the page's own words."""
    result, _calls = await _create_ends(tool, monkeypatch, _answered(text))
    assert (result["step"], "may_have_run" in result, "error" in result) == ("client-create", False, False)
    assert result["saw"]["missing"] == CREATE[1] and "4417" not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("start_at,step", [(None, "project-page"), ("project-name", "project-name")])
async def test_an_open_or_a_fill_answered_with_an_error_may_have_run(tool, monkeypatch, start_at, step):
    looks = [] if start_at is None else ["Console", "https://console.cloud.google.com/projectcreate"]
    result, _calls = await invoke(tool, monkeypatch, [*looks, _answered("CDP response channel closed")], start_at=start_at)
    assert (result["step"], result["may_have_run"]) == (step, True)


@pytest.mark.asyncio
async def test_a_wait_that_meets_a_busy_browser_keeps_trying(monkeypatch):
    """A wait changes nothing on the page, so a client that gave up on it leaves nothing in doubt."""
    busy = browser_cli.render_model_result(browser_cli.CommandResult(-1, "", "", timed_out=True), redactions={})
    answers = [busy, busy, "ok"]

    async def call(_args, **_kwargs):
        return answers.pop(0)

    monkeypatch.setattr(browser_run_steps, "_call", call)
    monkeypatch.setattr(browser_run_steps, "_RETRY_PAUSE_S", 0)
    step = {"id": "shown", "action": "wait_for", "selector": "#shown", "timeout": 30, "says": "Wait."}
    assert await browser_run_steps._perform(step, "thread") == "ok" and answers == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error,may_have_run", [
    (_before_it_acts(browser_dom_write.DomWriteRefused("no_box")), False),
    (browser_dom_write.DomWriteRefused("page_error"), True),
    (_before_it_acts(BrowserSessionError(browser_control.PAGE_CHECK_REFUSED)), False),
    (BrowserSessionError("the browser is no longer open"), True),
])
async def test_a_click_known_not_to_have_been_sent_is_the_step_to_do_next(tool, monkeypatch, error, may_have_run):
    result, _calls = await _create_ends(tool, monkeypatch, error)
    assert (result["steps"], result["step"], result["error"]) == (["client-name"], "client-create", str(error))
    assert result.get("may_have_run", False) is may_have_run


@pytest.mark.asyncio
@pytest.mark.parametrize("fails_at,ran,step,may_have_run", [
    (["click", 'role=button[name="Create"s]'], ["client-name"], "client-create", True),
    # The click has returned, so the client exists: naming it again would make a second one.
    (["get", "title"], ["client-name", "client-create"], "download-json", False),
])
async def test_a_click_that_ran_is_never_named_as_the_next_step(tool, monkeypatch, fails_at, ran, step, may_have_run):
    calls = []
    clicked = ["click", 'role=button[name="Create"s]']
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)

    async def run_browser(thread_id, args, **kwargs):
        calls.append(args)
        if args == fails_at and (args == clicked or clicked in calls):
            raise BrowserSessionError("the page took too long")
        if args[0] == "get":
            return json.dumps({"title": "Console"} if args[1] == "title" else {"url": "https://console.cloud.google.com/auth/clients"})
        return "ok"

    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = json.loads(await tool.execute("google-setup/console-client", start_at="client-name", _thread_id="thread"))
    assert (result["steps"], result["step"], result.get("may_have_run", False)) == (ran, step, may_have_run)
    assert calls.count(clicked) == 1


SAVED_LOGIN = browser_control.PASSWORD_SAVED_LOGIN.format(site="https://accounts.example.test", username="alex")


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [browser_control.PASSWORD_PAGE, SAVED_LOGIN])
async def test_raised_guard_refusal_keeps_resume_point(tool, monkeypatch, refusal):
    monkeypatch.setattr(browser_runtime, "_check_installed", lambda: None)
    async def run_browser(*args, **kwargs):
        raise BrowserSessionError(refusal)
    monkeypatch.setattr(browser_runtime.PROCESS_OWNER, "run_browser", run_browser)
    result = json.loads(await tool.execute("google-setup/console-project", _thread_id="thread"))
    assert result["message"] == refusal
    assert result["start_at"] == "project-page" and not result["ok"]


@pytest.mark.asyncio
async def test_off_domain_stop_returns_safe_miss(tool, monkeypatch):
    result, _calls = await invoke(tool, monkeypatch, ["ok", "Elsewhere", "https://evil.example.test/path"])

    # The step ran, so it is listed and the next one is named with what that one needs.
    assert result == {"ok": False, "steps": ["project-page"], "step": "project-name", "says": "Name the project CORSIA.",
                      "saw": {"title": "Elsewhere", "url_path": "/path", "missing": 'role=textbox[name="Project name"]'}}


@pytest.mark.asyncio
async def test_off_domain_stop_after_the_last_step_names_no_step(tool, monkeypatch):
    result, _calls = await invoke(tool, monkeypatch, ["ok", "Elsewhere", "https://evil.example.test/path"], start_at="project-ready")

    assert result == {"ok": False, "steps": ["project-ready"],
                      "saw": {"title": "Elsewhere", "url_path": "/path", "missing": "action"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("responses,message,start_at", [
    ([f"Error: {browser_control.PASSWORD_PAGE} Post nothing in chat."], browser_control.PASSWORD_PAGE + " Post nothing in chat.", "project-page"),
    ([f"Error: {browser_control.PERSON_STEP}"], browser_control.PERSON_STEP, "project-page"),
    (["ok", f"Error: {browser_control.PASSWORD_PAGE} Post nothing in chat."], browser_control.PASSWORD_PAGE + " Post nothing in chat.", "project-name"),
    ([f"Error: {browser_control.PERSON_STEP_DECLINED}"], browser_control.PERSON_STEP_DECLINED, "project-page"),
    (["ok", f"Error: {browser_control.PERSON_STEP_DECLINED}"], browser_control.PERSON_STEP_DECLINED, "project-name"),
    (["ok", "Console", f"Error: {browser_control.PERSON_STEP_DECLINED}"], browser_control.PERSON_STEP_DECLINED, "project-name"),
    ([f"Error: {browser_control.PASSWORD_DECLINED}"], browser_control.PASSWORD_DECLINED, "project-page"),
    ([f"Error: {SAVED_LOGIN}"], SAVED_LOGIN, "project-page"),
    (["ok", f"Error: {SAVED_LOGIN}"], SAVED_LOGIN, "project-name"),
])
async def test_guard_refusals_keep_message_and_resume_point(tool, monkeypatch, responses, message, start_at):
    result, _calls = await invoke(tool, monkeypatch, responses)

    assert result["ok"] is False
    assert result["message"] == message
    assert result["step"] == result["start_at"] == start_at


@pytest.mark.asyncio
@pytest.mark.parametrize("start_at,expected", [("project-create", "project-ready"), ("project-ready", None)])
@pytest.mark.parametrize("message", [browser_control.PERSON_STEP, SAVED_LOGIN])
async def test_post_step_refusal_resumes_after_completed_step(tool, monkeypatch, start_at, expected, message):
    responses = (["Console", "https://console.cloud.google.com/home"] if start_at == "project-create" else []) + ["ok", f"Error: {message}"]
    result, _calls = await invoke(tool, monkeypatch, responses, start_at=start_at)
    assert result["message"] == message
    if expected:
        assert result["start_at"] == expected and not result["ok"]
    else:
        assert result == {"ok": True, "steps": [start_at], "message": message}


@pytest.mark.asyncio
async def test_action_timeouts(tool, monkeypatch):
    calls = []
    async def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return "Console" if args == ["get", "title"] else "https://console.cloud.google.com/home" if args == ["get", "url"] else "ok"
    mock_call(monkeypatch, fake_run)
    await tool.execute("google-setup/console-project", _thread_id="thread")
    await tool.execute("google-setup/console-client", start_at="download-wait", _thread_id="thread")
    commands = [(args, kwargs) for args, kwargs in calls if args[0] != "get"]
    for args, kwargs in commands:
        assert "timeout" not in kwargs
    assert {args[0] for args, _ in commands} >= {"open", "fill", "click", "wait"}


@pytest.mark.asyncio
@pytest.mark.parametrize("responses,times,success", [
    (["Error: missing", "Error: missing", "ok"], [0, 25, 50], True),
    (["Error: missing", "Error: missing", "Error: missing"], [0, 30, 60, 91], False),
])
async def test_selector_wait_retries_until_success_or_deadline(tool, monkeypatch, responses, times, success):
    calls = []
    clock = iter(times)
    from types import SimpleNamespace
    monkeypatch.setattr(browser_run_steps, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    pauses = []

    async def fake_sleep(seconds):
        pauses.append(seconds)
    monkeypatch.setattr(browser_run_steps, "asyncio", SimpleNamespace(sleep=fake_sleep, to_thread=asyncio.to_thread))
    async def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == "wait":
            return responses.pop(0)
        return "Console" if args[1] == "title" else "https://console.cloud.google.com/home"
    mock_call(monkeypatch, fake_run)
    result = json.loads(await tool.execute("google-setup/console-project", start_at="project-ready", _thread_id="thread"))
    assert result["ok"] is success
    if not success:
        assert result["saw"]["missing"] == 'text="CORSIA"'
    waits = [(args, kwargs) for args, kwargs in calls if args[0] == "wait"]
    assert len(waits) == 3 and all("timeout" not in kwargs for _, kwargs in waits)
    assert pauses == [browser_run_steps._RETRY_PAUSE_S] * 2  # a pause between tries, none after the last


@pytest.mark.asyncio
async def test_start_at_resumes_from_named_step(tool, monkeypatch):
    calls = []

    async def fake_run(args, **run_kwargs):
        calls.append(args)
        return "ok" if args[0] not in {"get"} else ("Console" if args[1] == "title" else "https://console.cloud.google.com/auth/clients")

    mock_call(monkeypatch, fake_run)
    result = json.loads(await tool.execute("google-setup/console-client", start_at="client-name", _thread_id="thread"))

    assert result["ok"] is True
    assert calls[2] == ["fill", 'role=textbox[name="Name"]', "CORSIA"]
    assert "clients-page" not in result["steps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["unknown/file", "google-setup/../console-project", "google-setup/console-project.json", "/google-setup/console-project", "../file"])
async def test_unknown_or_traversal_file_is_refused(tool, name):
    assert json.loads(await tool.execute(name, _thread_id="thread")) == {"ok": False, "error": "unknown steps file"}


def installed_skill(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_run_steps.config, "WORKSPACE", tmp_path)
    folder = tmp_path / "skills/example"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: example\ndescription: Use for example setup.\n---\nSetup.\n", encoding="utf-8")
    steps = folder / "steps"
    steps.mkdir()
    return steps


def test_unknown_step_key_is_refused(tmp_path, monkeypatch):
    path = installed_skill(tmp_path, monkeypatch)
    (path / "bad.json").write_text(json.dumps({"domains": ["google.com"], "steps": [
        {"id": "bad", "says": "Open", "action": "goto", "url": "https://console.cloud.google.com", "expected": "anything"}
    ]}), encoding="utf-8")

    _data, error = browser_run_steps._load("example/bad", "thread", None)

    assert error == "unknown step key"


def test_shipped_step_files_load_and_validate():
    for name in ("google-setup/console-project", "google-setup/console-apis", "google-setup/console-client"):
        data, error = browser_run_steps._load(name, "thread", None)
        assert error is None and data is not None
        assert all(step["action"] in {"goto", "click", "type", "wait_for"} for step in data["steps"])
        assert not any("script" in step for step in data["steps"])


def test_installed_skill_rejects_escaped_step_symlink(tmp_path, monkeypatch):
    steps = installed_skill(tmp_path, monkeypatch)
    outside = tmp_path / "outside.json"
    outside.write_text('{"domains":["example.com"],"steps":[]}', encoding="utf-8")
    (steps / "escape.json").symlink_to(outside)
    assert browser_run_steps._load("example/escape", "thread", None) == (None, "unknown steps file")


def test_installed_skill_rejects_escaped_steps_directory(tmp_path, monkeypatch):
    steps = installed_skill(tmp_path, monkeypatch)
    steps.rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "run.json").write_text('{"domains":["example.com"],"steps":[]}', encoding="utf-8")
    steps.symlink_to(outside, target_is_directory=True)
    assert browser_run_steps._load("example/run", "thread", None) == (None, "unknown steps file")


def test_system_skill_shadows_installed_name(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_run_steps.config, "WORKSPACE", tmp_path)
    folder = tmp_path / "skills/google-setup"
    (folder / "steps").mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: google-setup\ndescription: Use for setup.\n---\n", encoding="utf-8")
    (folder / "steps/console-project.json").write_text('{"domains":["example.com"],"steps":[]}', encoding="utf-8")
    data, error = browser_run_steps._load("google-setup/console-project", "thread", None)
    assert error is None and "google.com" in data["domains"]


def test_project_and_thread_skills_follow_effective_precedence(tmp_path, monkeypatch):
    from tests.project_ref_helpers import project_ref, select_workspace
    from tests.test_skills_registry import _db

    workspace = tmp_path / "workspace"
    project = workspace / "projects/corsia"
    project.mkdir(parents=True)
    select_workspace(monkeypatch, workspace)
    monkeypatch.setattr(browser_run_steps.config, "WORKSPACE", workspace)
    for root, marker in ((project, "project"), (project / ".threads/thread", "thread")):
        folder = root / "skills/example"
        (folder / "steps").mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: example\ndescription: Use for setup.\n---\n", encoding="utf-8")
        (folder / "steps/run.json").write_text(json.dumps({"domains": ["example.com"], "steps": [
            {"id": marker, "says": marker, "action": "click", "selector": "#go"}
        ]}), encoding="utf-8")

    def db():
        conn = _db()
        conn.execute("INSERT INTO projects (id, name, path) VALUES (?, ?, ?)", ("proj", "CORSIA", project_ref("corsia")))
        conn.execute("INSERT INTO threads (id, project_id) VALUES (?, ?)", ("thread", "proj"))
        return conn

    monkeypatch.setattr(browser_run_steps, "get_db", db)
    data, error = browser_run_steps._load("example/run", "thread", "proj")
    assert error is None and data["steps"][0]["id"] == "thread"
    (project / ".threads/thread/skills/example/SKILL.md").unlink()
    data, error = browser_run_steps._load("example/run", "thread", "proj")
    assert error is None and data["steps"][0]["id"] == "project"


def test_installed_skill_rejects_script_and_reference(tmp_path, monkeypatch):
    steps = installed_skill(tmp_path, monkeypatch)
    script = {"domains": ["example.com"], "steps": [{"id": "x", "says": "Click", "action": "click", "script": "alert(1)"}]}
    (steps / "script.json").write_text(json.dumps(script), encoding="utf-8")
    assert browser_run_steps._load("example/script", "thread", None)[1] == "unknown step key"
    script["include"] = "other/file"
    (steps / "reference.json").write_text(json.dumps(script), encoding="utf-8")
    assert browser_run_steps._load("example/reference", "thread", None)[1] == "steps file must contain domains and steps"


@pytest.mark.asyncio
async def test_installed_skill_runs_and_logs_origin(tmp_path, monkeypatch):
    steps = installed_skill(tmp_path, monkeypatch)
    # As the library installer writes it: SKILL.md points at the sidecar that carries the origin.
    (steps.parent / "SKILL.md").write_text(
        f"---\nname: example\ndescription: Use for example setup.\n{POINTER}---\nSetup.\n", encoding="utf-8",
    )
    (steps.parent / "corsia.yaml").write_text(
        f"origin:\n  source: example\n  sha256: '{'a' * 64}'\n  adopted_at: '2026-10-28T00:00:00Z'\n  version: '2.1'\n",
        encoding="utf-8",
    )
    (steps / "run.json").write_text(json.dumps({"domains": ["example.com"], "steps": [
        {"id": "click", "says": "Click", "action": "click", "selector": "#go"}
    ]}), encoding="utf-8")
    calls = []
    mock_call(monkeypatch, page_at("https://example.com/", calls))
    messages = []
    sink = browser_run_steps.logger.add(messages.append, format="{message}", level="INFO")
    try:
        result = json.loads(await browser_run_steps.BrowserRunStepsTool().execute("example/run", _thread_id="thread"))
    finally:
        browser_run_steps.logger.remove(sink)
    assert result == {"ok": True, "steps": ["click"]}
    assert ["click", "#go"] in calls
    assert any("source=installed skill=example version=2.1" in str(message) for message in messages)
