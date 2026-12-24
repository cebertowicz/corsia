"""A confined Codex agent starts only with the features its version was checked with."""
from __future__ import annotations

import json
import sys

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
import json, sys
if "--version" in sys.argv:
    print({version!r})
    raise SystemExit
for line in sys.stdin:
    message = json.loads(line)
    with open({log!r}, "a") as handle:
        handle.write(message["method"] + "\\n")
    if "id" not in message:
        continue
    replies = {{"experimentalFeature/list": json.loads({features!r}),
               "thread/start": {{"result": {{"thread": {{"id": "provider-thread"}}}}}},
               "thread/resume": {{"result": {{"thread": {{"id": "provider-thread"}}}}}}}}
    reply = replies.get(message["method"], {{"result": {{}}}})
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


async def start(tmp_path, monkeypatch, features, provider_thread, confined=True):
    """Run the real start against the fake."""
    from infra import config

    log = tmp_path / "methods"
    binary = tmp_path / "fake-codex"
    binary.write_text(FAKE.format(python=sys.executable, log=str(log), features=json.dumps(features),
                                  version=sorted(confinement.CAPTURED_CODEX_VERSIONS)[-1]))
    binary.chmod(0o700)
    monkeypatch.setattr(config, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr(confinement, "confined_dirs", lambda *_args: ("/review",) if confined else None)
    monkeypatch.setattr(vendor_write_admission, "prepare_session_launch", lambda *_args: None)
    session = CodexAppServerSession(binary=str(binary), task=None, corsia_thread_id="worker",
                                    codex_thread_id=provider_thread, dynamic_tools=definitions())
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
    assert sent(tmp_path) == ["initialize", "initialized", "experimentalFeature/list", opened]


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
    assert "features not as checked: memories, new_tool, shell_tool" in caplog.text


@pytest.mark.asyncio
async def test_an_ordinary_agent_is_not_asked(tmp_path, monkeypatch, provider_thread):
    await start(tmp_path, monkeypatch, rows(shell_tool=True), provider_thread, confined=False)
    opened = "thread/resume" if provider_thread else "thread/start"
    assert sent(tmp_path) == ["initialize", "initialized", opened]


def test_every_switch_a_confined_launch_turns_off_is_checked():
    session = CodexAppServerSession(binary="fake", task="review", dynamic_tools=definitions(), control_only=True)
    session.confined = True
    cmd = session.build_cmd()
    named = {cmd[at + 1] for at, part in enumerate(cmd) if part == "--disable"}
    named |= {part.split("=")[0].removeprefix("features.") for part in cmd if part.startswith("features.")}
    assert confinement.features_off() == named
    assert {"shell_tool", "memories", "multi_agent", "plugins", "apps"} <= named
