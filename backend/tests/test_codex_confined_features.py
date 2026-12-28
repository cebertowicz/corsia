"""A confined Codex agent starts only with the features and settings its version was checked with."""
from __future__ import annotations

import json
import sys
import traceback

import pytest

from subagents import codex_confinement as confinement
from subagents import vendor_write_admission
from subagents.cc_confinement import ConfinementRefused
from subagents.codex_app_server import CodexAppServerSession
from test_codex_confined_capture import definitions

REFUSED = (
    "Couldn’t start this read-only agent on Codex: "
    "it couldn’t be limited to reading files. Choose another model."
)
# Answers the app-server protocol and records every method it was sent.
FAKE = """#!{python}
import json, os, sys
if "--version" in sys.argv:
    print({version!r})
    raise SystemExit
for line in sys.stdin:
    message = json.loads(line)
    with open({log!r}, "a") as handle:
        handle.write(message["method"] + "\\n")
    if "id" not in message:
        continue
    if message["method"] == "config/read":
        assert message["params"]["cwd"] == os.getcwd()
    replies = {{"experimentalFeature/list": json.loads({features!r}),
               "config/read": json.loads({settings!r}),
               "thread/start": {{"result": {{"thread": {{"id": "provider-thread"}}}}}},
               "thread/resume": {{"result": {{"thread": {{"id": "provider-thread"}}}}}}}}
    reply = replies.get(message["method"], {{"result": {{}}}})
    if reply == "exits":
        raise SystemExit
    if reply == "never answers":
        continue
    print(json.dumps({{"id": message["id"], **reply}}), flush=True)
"""


DEFAULT_ON = {"shell_tool", "apps", "fast_mode"}


def rows(cursor=None, **changed):
    """Codex's reply: CORSIA's switches are off; of two it leaves alone, one is on by default."""
    states = {**dict.fromkeys(confinement.features_off(), False), "fast_mode": True, "new_tool": False, **changed}
    return {"result": {"nextCursor": cursor, "data": [
        {"name": name, "enabled": on, "defaultEnabled": name in DEFAULT_ON, "stage": "stable"}
        for name, on in states.items() if on is not None
    ]}}


def settings(tmp_path, **changed):
    """Codex's reply on a launch nobody else changed; None leaves a setting out."""
    own_list = tmp_path.resolve() / "home" / "corsia-confined-model-catalog.json"
    read = {"model_provider": "openai", "mcp_servers": {}, "notify": [], "model_catalog_json": str(own_list),
            "project_doc_max_bytes": 0, "web_search": "disabled", "orchestrator": {"skills": {"enabled": False}},
            "skills": {"include_instructions": False, "bundled": {"enabled": False}}, **changed}
    return {"result": {"origins": {}, "config": {name: value for name, value in read.items() if value is not None}}}


async def start(tmp_path, monkeypatch, features, provider_thread, confined=True, config_read=None):
    """Run the real start against the fake."""
    from infra import config

    log = tmp_path / "methods"
    binary = tmp_path / "fake-codex"
    binary.write_text(FAKE.format(python=sys.executable, log=str(log), features=json.dumps(features),
                                  settings=json.dumps(config_read or settings(tmp_path)),
                                  version=sorted(confinement.CAPTURED_CODEX_VERSIONS)[-1]))
    binary.chmod(0o700)
    monkeypatch.setattr(config, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(confinement, "confined_dirs", lambda *_args: ("/review",) if confined else None)
    monkeypatch.setattr(vendor_write_admission, "prepare_session_launch", lambda *_args: None)
    session = CodexAppServerSession(binary=str(binary), task=None, corsia_thread_id="worker",
                                    codex_thread_id=provider_thread, dynamic_tools=definitions(),
                                    codex_home=str(tmp_path / "home"))
    monkeypatch.setattr(session, "build_env", lambda: {"PATH": "/usr/bin:/bin"})
    monkeypatch.setattr("subagents.codex_launch_policy.build_cmd", lambda _session: [str(binary)])
    try:
        await session.start()
    finally:
        await session.terminate()


def sent(tmp_path):
    """The methods Codex received, in order."""
    return (tmp_path / "methods").read_text().split()


@pytest.fixture(params=[None, "provider-thread"], ids=["start", "resume"])
def provider_thread(request):
    return request.param


@pytest.mark.parametrize("features", [rows(), rows(fast_mode=False)], ids=["as-checked", "a-default-turned-off"])
@pytest.mark.asyncio
async def test_starts_with_the_checked_features(tmp_path, monkeypatch, provider_thread, features):
    await start(tmp_path, monkeypatch, features, provider_thread)
    opened = "thread/resume" if provider_thread else "thread/start"
    assert sent(tmp_path) == ["initialize", "initialized", "experimentalFeature/list", "config/read", opened]


@pytest.mark.parametrize("features", [
    rows(memories=True, shell_tool=True),
    rows(plugins=True),
    rows(view_image=None),
    rows(shell_tool="false"),
    rows(new_tool=True),
    rows(cursor="more"),
    {"result": {"data": []}},
    {"result": {}},
    {"result": None},
    {"result": {"data": ["shell_tool"]}},
    {"error": {"code": -32601, "message": "unknown method"}},
], ids=["two-on", "one-on", "one-unreported", "not-a-boolean",
        "on-beyond-the-defaults", "partial", "empty", "no-list", "null", "odd-rows", "error"])
@pytest.mark.asyncio
async def test_refuses_before_any_thread_opens(tmp_path, monkeypatch, provider_thread, features):
    with pytest.raises(ConfinementRefused) as error:
        await start(tmp_path, monkeypatch, features, provider_thread)
    assert str(error.value) == REFUSED
    assert sent(tmp_path) == ["initialize", "initialized", "experimentalFeature/list"]


@pytest.mark.asyncio
async def test_log_names_the_features_that_stopped_it(tmp_path, monkeypatch, caplog):
    with pytest.raises(ConfinementRefused):
        await start(tmp_path, monkeypatch, rows(shell_tool=True, memories=None, new_tool=True), None)
    assert "not as checked: memories, new_tool, shell_tool" in caplog.text


SERVER = {"org": {"command": "/private/ORG-VALUE"}}


@pytest.mark.parametrize("changed, logged", [
    ({"mcp_servers": SERVER}, "not as checked: mcp_servers"),
    ({"notify": ["/private/ORG-VALUE"]}, "not as checked: notify"),
    ({"model_catalog_json": "/private/ORG-VALUE"}, "not as checked: model_catalog_json"),
    ({"mcp_servers": SERVER, "notify": ["/private/ORG-VALUE"]}, "not as checked: mcp_servers, notify"),
    ({"project_doc_max_bytes": 32768}, "not as checked: project_doc_max_bytes"),
    ({"web_search": "live"}, "not as checked: web_search"),
    ({"orchestrator": {"skills": {"enabled": True}}}, "not as checked: orchestrator.skills.enabled"),
    ({"skills": {"include_instructions": True, "bundled": {"enabled": True}}},
     "not as checked: skills.bundled.enabled, skills.include_instructions"),
    ({"skills": {"include_instructions": False}}, "unreadable: KeyError"),
    ({"orchestrator": {"skills": None}}, "unreadable: TypeError"),
    ({"mcp_servers": None}, "unreadable: KeyError"),
    ({"notify": None}, "unreadable: KeyError"),
    ({"model_catalog_json": None}, "unreadable: KeyError"),
], ids=["tool-server", "command", "model-list", "two", "project-docs", "web-search", "orchestrator-skills", "skills",
        "part-of-skills", "null-skills", "no-servers", "no-command", "no-model-list"])
@pytest.mark.asyncio
async def test_refuses_a_setting_that_differs(tmp_path, monkeypatch, caplog, provider_thread, changed, logged):
    with pytest.raises(ConfinementRefused) as error:
        await start(tmp_path, monkeypatch, rows(), provider_thread, config_read=settings(tmp_path, **changed))
    assert str(error.value) == REFUSED
    assert sent(tmp_path) == ["initialize", "initialized", "experimentalFeature/list", "config/read"]
    assert logged in caplog.text


@pytest.mark.parametrize("reply", [
    {"error": {"code": -32603, "message": "bad value ORG-VALUE", "data": "ORG-VALUE"}},
    {"result": None}, {"result": {}}, {"result": {"config": None}}, {"result": {"config": ["ORG-VALUE"]}},
], ids=["error", "null", "no-config", "null-config", "odd-config"])
@pytest.mark.asyncio
async def test_refuses_when_settings_cannot_be_read(tmp_path, monkeypatch, caplog, provider_thread, reply):
    with pytest.raises(ConfinementRefused) as error:
        await start(tmp_path, monkeypatch, rows(), provider_thread, config_read=reply)
    assert str(error.value) == REFUSED
    assert sent(tmp_path)[-1] == "config/read"
    # An organization's own settings stay out of the log and out of any printed error.
    assert "ORG-VALUE" not in caplog.text + "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize("asked", ["experimentalFeature/list", "config/read"])
@pytest.mark.parametrize("happens", ["exits", "never answers"])
@pytest.mark.asyncio
async def test_refuses_when_codex_exits_or_never_answers(tmp_path, monkeypatch, provider_thread, asked, happens):
    real_request = CodexAppServerSession._request

    async def request(self, method, *args, **kwargs):
        # Only the silent request gets the short wait, so a slow process start can't fail this test.
        if (method, happens) == (asked, "never answers"):
            monkeypatch.setattr("subagents.codex_app_server.REQUEST_TIMEOUT", 0.5)
        return await real_request(self, method, *args, **kwargs)

    monkeypatch.setattr(CodexAppServerSession, "_request", request)
    features, read = (happens, None) if asked == "experimentalFeature/list" else (rows(), happens)
    with pytest.raises(ConfinementRefused) as error:
        await start(tmp_path, monkeypatch, features, provider_thread, config_read=read)
    assert str(error.value) == REFUSED
    assert sent(tmp_path)[-1] == asked


@pytest.mark.asyncio
async def test_an_ordinary_agent_is_not_asked(tmp_path, monkeypatch, provider_thread):
    await start(tmp_path, monkeypatch, rows(shell_tool=True), provider_thread, confined=False)
    opened = "thread/resume" if provider_thread else "thread/start"
    assert sent(tmp_path) == ["initialize", "initialized", opened]


def confined_cmd():
    session = CodexAppServerSession(binary="fake", task="review", dynamic_tools=definitions(), control_only=True)
    session.confined = True
    return session.build_cmd()


def test_every_setting_a_confined_launch_fixes_is_checked():
    cmd = confined_cmd()
    fixed = {cmd[at + 1].split("=")[0] for at, part in enumerate(cmd) if part == "-c"}
    fixed = {name for name in fixed if not name.startswith("features.")}
    assert confinement.launch_settings().keys() == fixed
    assert confinement.UNREPORTED_SETTINGS < fixed


def test_every_switch_a_confined_launch_turns_off_is_checked():
    cmd = confined_cmd()
    named = {cmd[at + 1] for at, part in enumerate(cmd) if part == "--disable"}
    named |= {part.split("=")[0].removeprefix("features.") for part in cmd if part.startswith("features.")}
    assert confinement.features_off() == named
    assert {"shell_tool", "memories", "multi_agent", "plugins", "apps"} <= named
