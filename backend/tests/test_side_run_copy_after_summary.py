"""Whether a side run can copy a chat that was too large for its model, once a summary was installed mid-turn.

Per harness, on one held turn: (1) the full chat's copy is refused as over the window; (2) what the copy is straight
after the summary is installed and the turn has moved to it; (3) the copy once the next tool step has settled, and
whether it fits; (4) that step with two calls and one result still missing is in no copy.

The install, the swap, the copy, the files CORSIA writes and each harness's own size test are real. Only the provider
is stood in for: its process, the records it would append to its file (the shapes recorded for Claude Code 2.1.283 and
codex-cli 0.157.1 in ``test_checkpoint_external_adapters``), and the token counts it would report, which are CORSIA's
own estimate of the bytes it was handed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import fork_runtime
from core.fork_types import FORK_OUTPUT_TOKENS, FORK_TOOL_ROUND_TRIP_TOKENS, ProviderForkRequest, WarmForkUnusable
from core.turn_core import TurnIdentity
from codex_process_fixtures import bind_process_group
from test_checkpoint_external_adapters import FakeProcess, _cc_written_user, _codex_tool_step, _rollout_bytes
from test_checkpoint_hold_install_resume import (
    _HANG_GUARD_SECONDS, _default_account, _Process, _RPCProcess, _seed, _start_checkpoint,
)
from test_fork_last_send import _said
from tests.cc_runtime_fixtures import cc_target
from tests.vendor_account_fixtures import point_default_home, signed_in_default

pytestmark = pytest.mark.usefixtures("signed_in_defaults")  # a harness turn needs a signed-in Default: no ambient login
DISCOVERED_MODELS = {"claude-code": (cc_target().catalog_id,), "codex": ("codex/gpt-5-codex",)}

THREAD = "held-thread"
WINDOW = 100_000
RESERVE = FORK_OUTPUT_TOKENS + FORK_TOOL_ROUND_TRIP_TOKENS
OLD_HISTORY = "FOLDED_HISTORY " * 40_000  # over WINDOW on its own
INSTRUCTION = "Answer the comments on Design."


def _tokens(target, *contents) -> int:
    from core.token_estimation import measure_request

    return measure_request({"messages": [{"role": "user", "content": content} for content in contents]},
                           target=target).tokens


def _add_rows(*rows) -> None:
    """Save the turn's next rows the way its events do: (id, role, content, metadata)."""
    from infra.database import get_db

    db = get_db()
    try:
        for message_id, role, content, metadata in rows:
            seq = db.execute("SELECT next_message_seq FROM threads WHERE id=?", (THREAD,)).fetchone()[0]
            db.execute(
                "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) VALUES (?,?,?,?,?,'t',?)",
                (message_id, THREAD, role, content, json.dumps({"turn_id": "turn-current", **metadata}), seq))
            db.execute("UPDATE threads SET next_message_seq=? WHERE id=?", (seq + 1, THREAD))
        db.commit()
    finally:
        db.close()


def _call_row(row_id: str, call_id: str, provider: str | None = None):
    return (row_id, "assistant", "", {
        "llm_tool_calls": [{"id": call_id, "type": "function", "function": {"name": "test", "arguments": "{}"}}],
        **({"provider_message_id": provider} if provider else {})})


def _result_row(row_id: str, call_id: str, step: str):
    return (row_id, "tool", f"RESULT_OF_{call_id}", {"assistant_step_id": step, "tool_call_id": call_id})


async def _launch(target):
    """A side run's own start: its copy, its launch and its size test. Returns the copy it launched."""
    from core import fork_last_send
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND

    started = []
    request = ProviderForkRequest(fork_id="side-run", thread_id=THREAD, target=target, instruction=INSTRUCTION,
                                  reasoning_effort=None, working_dir="/", binary="unused")
    await asyncio.wait_for(fork_last_send.invoke(
        request, asyncio.Event(), COMMENT_SIDE_RUN_KIND, started=lambda mode, case="": started.append((mode, case)),
    ), _HANG_GUARD_SECONDS)
    assert started == [("warm", "")]


# ---- Claude Code ----

def _cc_record(kind: str, session: str, content, **message) -> dict:
    return {"type": kind, "message": {"role": kind, "content": content, **message},
            "uuid": f"claude-{kind}-{message.get('id') or content[0]['tool_use_id']}", "sessionId": session}


def _cc_call(session: str, message_id: str, call_id: str) -> dict:
    return _cc_record("assistant", session, [{"type": "tool_use", "id": call_id, "name": "test", "input": {}}],
                      id=message_id)


def _cc_result(session: str, call_id: str) -> dict:
    return _cc_record("user", session, [
        {"type": "tool_result", "tool_use_id": call_id, "content": f"RESULT_OF_{call_id}"}])


def _append(path: Path, *records) -> None:
    with path.open("ab") as stream:
        stream.write(_rollout_bytes(*records))


def _cc_file_tokens(target, path: Path) -> int:
    records = [json.loads(line) for line in path.read_text().splitlines()]
    return _tokens(target, *(record["message"]["content"] if isinstance(record["message"]["content"], str)
                             else json.dumps(record["message"]["content"]) for record in records))


class _CCFork(FakeProcess):
    """The copy's Claude process: it reports what it loaded, then answers the instruction and ends."""

    def __init__(self, loaded: int, model: str):
        done = {"type": "assistant", "message": {"content": [{"type": "text", "text": "answered"}]}}
        super().__init__(_rollout_bytes(done, {"type": "result", "result": "answered"}), stderr=b"")
        self.loaded, self.model, self.instructions = loaded, model, []

    def write(self, data):
        frame = json.loads(data)
        if frame["type"] != "control_request":
            self.instructions.append(frame["message"]["content"])
            return
        self.stdout.feed_data(_rollout_bytes({"type": "control_response", "response": {
            "subtype": "success", "request_id": frame["request_id"], "response": {
                "totalTokens": self.loaded, "maxTokens": WINDOW, "model": self.model,
                "categories": [{"name": "MCP tools", "kind": "used", "tokens": 50}]}}}))


@pytest.fixture
def cc_forks(monkeypatch):
    """Each side run launch: the file it was given and what its Claude process counted there."""
    from core import fork_cc

    seen = SimpleNamespace(copies=[], loaded=[], processes=[], fixed=0)

    async def spawn(argv, *, cwd, env):
        snapshot = next(Path(seen.root).glob(f"projects/*/{argv[argv.index('--resume') + 1]}.jsonl"))
        seen.copies.append(snapshot.read_bytes())
        seen.loaded.append(seen.fixed + _cc_file_tokens(seen.target, snapshot))
        seen.processes.append(_CCFork(seen.loaded[-1], seen.target.expected_reported_model))
        return seen.processes[-1]

    monkeypatch.setattr(fork_cc, "_spawn_process", spawn)
    return seen


@asynccontextmanager
async def _cc_full_chat(monkeypatch, tmp_path, forks):
    """A Claude Code turn whose chat is over the window, held at a settled step; ``summarize`` installs the summary."""
    from core import checkpoint_runtime as runtime
    from infra.database import get_db
    from registry.service import register_cc_session
    from subagents.cc_runtime_state import _LIVE, _Live, activate_bound_turn
    from subagents.cc_stream import CCStreamSession
    from subagents.harness_checkpoint_resume import maintain_external_tool_boundary
    from subagents.vendor_write_admission import prepare_session_launch

    target = replace(cc_target(), context_window=WINDOW)
    monkeypatch.setattr("llm.resolution.resolve_execution_target", lambda *_a, **_k: target)
    monkeypatch.setattr("subagents.codex_runtime_support.resolve_working_dir", lambda *_: str(tmp_path))
    root = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    point_default_home("claude-code", root)
    forks.root, forks.target = root, target
    db = get_db()
    _seed(db, target.catalog_id)
    db.execute("UPDATE messages SET content=? WHERE id='a6'", (OLD_HISTORY,))
    db.commit()
    register_cc_session(THREAD, "old-provider", checkpoint_generation_id="floor", db=db)
    db.commit()
    db.close()
    old_file = root / "projects" / "work" / "old-provider.jsonl"
    old_file.parent.mkdir(parents=True)
    _append(old_file, _cc_record("assistant", "old-provider", [{"type": "text", "text": OLD_HISTORY}], id="msg-old"),
            _cc_written_user("claude-made-up", "CURRENT_INPUT_RETAINED"),
            _cc_call("old-provider", "msg-current", "current-call"), _cc_result("old-provider", "current-call"))
    launch_files = {name: tmp_path / name for name in ("seed_file", "mcp_config")}
    for path in launch_files.values():
        path.write_text("{}")
    identity = TurnIdentity("turn-current", 0)
    old_session = CCStreamSession(binary="unused", session_id="old-provider", working_dir=str(tmp_path),
                                  claude_dir=str(root), corsia_thread_id=THREAD,
                                  **{name: str(path) for name, path in launch_files.items()})
    prepare_session_launch(old_session, "claude-code")  # the real start binds the account before it spawns
    old_session._proc = _Process()
    old = _Live(session=old_session, parent_thread_id=None, name="old", catalog_model_id=target.catalog_id,
                context_window=WINDOW, corsia_turn=identity,
                last_call_usage={"input_tokens": WINDOW, "output_tokens": 8})
    assert activate_bound_turn(old, identity)
    _LIVE.put(THREAD, old)
    sessions = [old_session]

    async def start(session):
        prepare_session_launch(session, "claude-code")
        session._proc = _Process()
        sessions.append(session)

    monkeypatch.setattr(CCStreamSession, "start", start)

    async def summarize(hook=None):
        """``hook``, when given, is the caller's own way to the boundary, handed the old handle."""
        release, _waiting, installed = await _start_checkpoint(monkeypatch, target, tmp_path, identity)
        release.set()
        if hook is not None:
            await asyncio.wait_for(hook(old), _HANG_GUARD_SECONDS)
        else:
            assert await asyncio.wait_for(maintain_external_tool_boundary(
                old, THREAD, "claude-code", complete_input_tokens=WINDOW + 20), _HANG_GUARD_SECONDS)
        assert (await installed("new-checkpoint")).status == "installed"
        live = _LIVE.get(THREAD)
        assert live is not old and live.corsia_turn == identity
        new_file = Path(live.session.reconstructed_transcript_path)
        # What Claude loads beside the file: its prompt, its tools and the seed with the summary, as CORSIA counts them.
        forks.fixed = live.session.tool_context.tokens - _cc_file_tokens(target, new_file)
        assert "NEW_CHECKPOINT_BODY" in Path(live.seed_file).read_text()
        (resumed,) = live.session._proc.stdin.frames
        return new_file, json.loads(resumed)["message"]["content"]

    try:
        yield SimpleNamespace(target=target, old_file=old_file, summarize=summarize)
    finally:
        await fork_runtime.shutdown_forks()
        await runtime.shutdown_checkpoint_wakes()
        for session in sessions:
            await session.terminate()
        _LIVE.reset()


async def _last_send(target):
    from core import fork_last_send

    return await fork_last_send.last_send(THREAD, target=target, binary="unused")


@pytest.mark.asyncio
async def test_a_claude_code_chat_too_full_to_copy_can_be_copied_after_its_summary(
    isolated_db, monkeypatch, tmp_path, cc_forks, record_property,
):
    async with _cc_full_chat(monkeypatch, tmp_path, cc_forks) as chat:
        needed = _tokens(chat.target, INSTRUCTION) + RESERVE

        # 1. The full chat has an exact copy, and it is refused for size alone, before any instruction is sent.
        assert (await _last_send(chat.target)).boundary.message_id == "r10"
        with pytest.raises(WarmForkUnusable) as refused:
            await _launch(chat.target)
        assert refused.value.reason == "warm_fork_over_window"
        assert cc_forks.processes[0].instructions == []

        # 2. Straight after the summary: the new file holds the turn's rows since the summary as rows of their own, so
        # there is an exact copy already. It ends at the step the summary was installed at, and it fits.
        file, resumed = await chat.summarize()
        rebuilt = file.read_bytes().splitlines(keepends=True)
        await _launch(chat.target)
        assert cc_forks.copies[1] == b"".join(rebuilt[:3])
        assert b"current-call" in rebuilt[2] and b"rebuilt up to here" in rebuilt[3] and len(rebuilt) == 4
        assert cc_forks.processes[1].instructions == [INSTRUCTION]

        # 3. The next step's result is saved before Claude is handed it, so when the step settles the file doesn't have
        # it yet and the copy still ends one step early.
        session = file.stem
        _append(file, _cc_written_user("claude-assigned", resumed), _cc_call(session, "msg-next", "next-call"))
        _add_rows(_call_row("a11", "next-call", "msg-next"), _result_row("r12", "next-call", "a11"))
        assert (await _last_send(chat.target)).boundary.message_id == "r10"
        # Once Claude has written it, the copy ends at that step, holds the whole new file and fits.
        _append(file, _cc_result(session, "next-call"))
        through_next = file.read_bytes()
        assert (await _last_send(chat.target)).boundary.message_id == "r12"
        await _launch(chat.target)
        assert cc_forks.copies[2] == through_next
        assert cc_forks.processes[2].instructions == [INSTRUCTION]

        # 4. A step of two calls is in no copy until both results are, in the history and in the file.
        _append(file, _cc_call(session, "msg-pair", "pair-1"), _cc_call(session, "msg-pair", "pair-2"),
                _cc_result(session, "pair-1"))
        _add_rows(_call_row("a13", "pair-1", "msg-pair"), _call_row("a14", "pair-2", "msg-pair"),
                  _result_row("r15", "pair-1", "a13"))
        for moment in ("one_result_saved", "both_saved_one_written"):
            waiting = await _last_send(chat.target)
            assert (waiting.boundary.message_id, waiting.transcript_bytes) == ("r12", len(through_next))
            if moment == "one_result_saved":
                _add_rows(_result_row("r16", "pair-2", "a14"))
        _append(file, _cc_result(session, "pair-2"))
        both = await _last_send(chat.target)
        assert (both.boundary.message_id, both.transcript_bytes) == ("r16", file.stat().st_size)

        full, after, settled = (loaded + needed for loaded in cc_forks.loaded)
        assert full > WINDOW and after < settled < WINDOW
        record_property("tokens", f"loaded={cc_forks.loaded} instruction+reserve={needed} window={WINDOW}")


# ---- Codex ----

OLD_CODEX, NEW_CODEX = "00000000-0000-7000-8000-000000000001", "00000000-0000-7000-8000-000000000002"


def _codex_step(thread: str, *calls: str, used: int, total: int) -> list[dict]:
    """One step's records in the order codex-cli wrote them (the calls, their usage, each call done, the outputs, the
    receipt), its receipts counting ``used`` tokens of input."""
    usage = {"input_tokens": used, "cached_input_tokens": 0, "output_tokens": 20, "reasoning_output_tokens": 0}
    spent = {**usage, "input_tokens": total}
    steps = {call: _codex_tool_step(call, f"provider-{call}") for call in calls}
    return [
        *(step[2] for step in steps.values()),
        {"type": "token_usage_record", "payload": {
            "thread_id": thread, "turn_id": "new-provider-turn", "response_id": f"response-{calls[0]}",
            "usage": usage, "thread_token_usage": spent}},
        *(step[4] for step in steps.values()),
        *({**step[5], "payload": {**step[5]["payload"], "output": f"RESULT_OF_{call}"}}
          for call, step in steps.items()),
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": usage, "total_token_usage": spent}}},
    ]


class _CodexProcess(_RPCProcess):
    """Names its thread the way Codex does; a file under any other kind of id is not taken for a rollout."""

    def write(self, frame):
        request = json.loads(frame)
        if request["method"] != "thread/start":
            return super().write(frame)
        self.requests.append(request)
        self.stdout.feed_data(_rollout_bytes({"id": request["id"], "result": {
            "thread": {"id": NEW_CODEX, "path": str(self.rollout_path)}}}))


NEXT_REPLY = {"type": "response_item", "payload": {"type": "reasoning", "id": "reason-later"}}


@asynccontextmanager
async def _codex_full_chat(monkeypatch, tmp_path):
    """A Codex turn whose chat is over the window, held at a settled step; ``summarize`` installs the summary."""
    from core import checkpoint_runtime as runtime
    from infra.database import get_db
    from llm.resolution import resolve_execution_target
    from registry.service import register_codex_thread
    from subagents.codex_app_server import CodexAppServerSession
    from subagents.codex_runtime_state import _APP_SESSIONS, _CODEX_THREADS, _LIVE, _LiveCodex
    from subagents.harness_checkpoint_resume import maintain_external_tool_boundary

    target = replace(resolve_execution_target("codex/gpt-5-codex"), context_window=WINDOW)
    monkeypatch.setattr("llm.resolution.resolve_execution_target", lambda *_a, **_k: target)
    monkeypatch.setattr("subagents.codex_runtime_support.resolve_working_dir", lambda *_: str(tmp_path))
    db = get_db()
    sessions = Path(signed_in_default("codex", db=db)["runtime_home"]) / "sessions" / "2026" / "12" / "25"
    _default_account(db, tmp_path, target.catalog_id)
    sessions.mkdir(parents=True)
    old_file, new_file = sessions / "rollout-old.jsonl", sessions / "rollout-new.jsonl"
    _seed(db, target.catalog_id)
    db.execute("UPDATE messages SET content=? WHERE id='a6'", (OLD_HISTORY,))
    db.commit()
    register_codex_thread(THREAD, OLD_CODEX, checkpoint_generation_id="floor", rollout_path=str(old_file), db=db)
    db.commit()
    db.close()
    _append(old_file, {"type": "session_meta", "payload": {"id": OLD_CODEX, "cwd": str(tmp_path)}},
            _said("assistant", OLD_HISTORY), _said("user", "CURRENT_INPUT_RETAINED"),
            *_codex_step(OLD_CODEX, "current-call", used=WINDOW, total=WINDOW), NEXT_REPLY)
    identity = TurnIdentity("turn-current", 0)
    old_session = CodexAppServerSession(binary="unused", task=None, working_dir=str(tmp_path))
    old_session._proc = _Process()
    old_session.thread_id = OLD_CODEX
    old = _LiveCodex(session=old_session, parent_thread_id=None, name="old", catalog_model_id=target.catalog_id,
                     context_window=WINDOW, corsia_turn=identity, codex_thread_id=OLD_CODEX)
    _LIVE.put(THREAD, old)
    _APP_SESSIONS[THREAD] = old_session
    _CODEX_THREADS[THREAD] = OLD_CODEX
    launches = []

    async def spawn(*_args, **_kwargs):
        launches.append(_CodexProcess(new_file))
        bind_process_group(monkeypatch, launches[-1])
        return launches[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    async def summarize(hook=None):
        """``hook``, when given, is the caller's own way to the boundary, handed the old handle."""
        release, _waiting, installed = await _start_checkpoint(monkeypatch, target, tmp_path, identity)
        release.set()
        if hook is not None:
            await asyncio.wait_for(hook(old), _HANG_GUARD_SECONDS)
        else:
            assert await asyncio.wait_for(maintain_external_tool_boundary(
                old, THREAD, "codex", complete_input_tokens=WINDOW + 20), _HANG_GUARD_SECONDS)
        assert (await installed("new-checkpoint")).status == "installed"
        live = _LIVE.get(THREAD)
        assert live is not old and live.corsia_turn == identity
        (process,) = launches
        params = {request["method"]: request.get("params") for request in process.requests}
        # The new session's file: the items CORSIA injected and the message that carried the turn on, as it sent them.
        said = "".join(part["text"] for part in params["turn/start"]["input"])
        _append(new_file, {"type": "session_meta", "payload": {"id": NEW_CODEX, "cwd": str(tmp_path)}},
                *({"type": "response_item", "payload": item} for item in params["thread/inject_items"]["items"]),
                {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "new-provider-turn"}},
                {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                    "type": "UserMessage", "id": "codex-user-1", "content": [{"type": "text", "text": said}]}}},
                _said("user", said))
        assert b"NEW_CHECKPOINT_BODY" in new_file.read_bytes()
        return new_file, live.session.tool_context.tokens

    try:
        yield SimpleNamespace(target=target, summarize=summarize)
    finally:
        await fork_runtime.shutdown_forks()
        await runtime.shutdown_checkpoint_wakes()
        for session in {old_session, _APP_SESSIONS.get(THREAD)} - {None}:
            session.set_callbacks(on_event=None, on_exit=None)
            await session.terminate()
        _LIVE.reset()
        _APP_SESSIONS.clear()
        _CODEX_THREADS.clear()


@pytest.fixture
def codex_forks(monkeypatch):
    """Each side run that passed Codex's size test, by the rollout it was given; its session never runs."""
    from core import fork_codex_control
    from core.fork_types import ProviderForkResult

    copies: list[bytes] = []

    async def run(session, *_args):
        (rollout,) = Path(session.codex_home).glob("sessions/**/*.jsonl")
        copies.append(rollout.read_bytes())
        return ProviderForkResult("answered", None)

    monkeypatch.setattr(fork_codex_control, "run_session", run)
    return copies


def _codex_counted(target, source) -> int:
    from core.fork_codex_context import frozen_context_tokens

    return frozen_context_tokens(Path(source.rollout_path), source.rollout_bytes, target=target, fallback_tokens=0)


@pytest.mark.asyncio
async def test_a_codex_chat_too_full_to_copy_can_be_copied_after_its_summary(
    isolated_db, monkeypatch, tmp_path, codex_forks, record_property,
):
    async with _codex_full_chat(monkeypatch, tmp_path) as chat:
        counted = []

        async def copy():
            source = await _last_send(chat.target)
            assert not isinstance(source, str), source
            counted.append(_codex_counted(chat.target, source))
            return source

        # 1. The full chat has an exact copy, and it is refused for size alone.
        assert (await copy()).boundary.message_id == "r10"
        with pytest.raises(WarmForkUnusable) as refused:
            await _launch(chat.target)
        assert refused.value.reason == "warm_fork_over_window" and codex_forks == []

        # 2. Straight after the summary the copy is the send that opened the new session, and it fits.
        file, first_send = await chat.summarize()
        opening = file.read_bytes()
        assert (await copy()).rollout_bytes == len(opening)
        await _launch(chat.target)
        assert codex_forks == [opening]

        # 3. The next step's result is saved before Codex is handed it, so when the step settles the copy is still the
        # opening send.
        step = _codex_step(NEW_CODEX, "next-call", used=first_send, total=WINDOW + first_send)
        _append(file, *step[:2])
        _add_rows(_call_row("a11", "next-call"), _result_row("r12", "next-call", "a11"))
        assert (await copy()).rollout_bytes == len(opening)
        # Codex has written the result and the receipt, and nothing after them yet: the opening send is answered, and
        # the last line isn't trusted, so for as long as the next reply takes to begin there is no copy at all.
        _append(file, *step[2:])
        through_next = file.read_bytes()
        assert await _last_send(chat.target) == "boundary_not_found:user,opening_send_answered"
        # Once the next reply's first record is there, the copy ends at that step and fits.
        _append(file, NEXT_REPLY)
        settled = await copy()
        assert (settled.boundary.message_id, settled.rollout_bytes) == ("r12", len(through_next))
        await _launch(chat.target)
        assert codex_forks == [opening, through_next]

        # 4. A step of two calls is in no copy until both results are, in the history and in the file.
        pair = _codex_step(NEW_CODEX, "pair-1", "pair-2", used=first_send + 100, total=WINDOW + 2 * first_send)
        _append(file, *pair[:4])
        _add_rows(("a13", "assistant", "", {"llm_tool_calls": [
            {"id": call, "type": "function", "function": {"name": "test", "arguments": "{}"}}
            for call in ("pair-1", "pair-2")]}), _result_row("r14", "pair-1", "a13"))
        assert (await _last_send(chat.target)).rollout_bytes == len(through_next)
        _add_rows(_result_row("r15", "pair-2", "a13"))
        _append(file, pair[4])
        assert (await _last_send(chat.target)).rollout_bytes == len(through_next)
        _append(file, *pair[5:])
        through_pair = file.read_bytes()
        # Only the opening send leaves a gap: after this step's receipt the copy is still the step before.
        assert (await _last_send(chat.target)).rollout_bytes == len(through_next)
        _append(file, NEXT_REPLY)
        both = await _last_send(chat.target)
        assert (both.boundary.message_id, both.rollout_bytes) == ("r15", len(through_pair))

        needed = _tokens(chat.target, INSTRUCTION) + RESERVE
        full, after, at_hook, settled_tokens = counted
        assert full + needed > WINDOW and after == at_hook and max(after, settled_tokens) + needed < WINDOW
        record_property("tokens", f"counted={counted} first_send={first_send} instruction+reserve={needed} "
                                  f"window={WINDOW}")


# ---- Native ----

async def _native_full_chat(monkeypatch, tmp_path, look) -> list[list[dict]]:
    """Run a native turn whose chat is over the window through its summary, a step of one call and a step of two.

    ``look(target, moment)`` is called with the full chat, at each send and while each tool runs. Returns the sends."""
    from core import checkpoint_runtime as runtime, native_last_send, turn_iteration
    from core._tool_result_delivery_support import ToolExecutionResult
    from core.checkpoint_resume import installed_replay
    from core.context_builder import ContextBuilder
    from core.destination_preflight import attach_native_provider_fit_ledger
    from core.native_context_prefix import build_real_send_prefix
    from core.native_turn_control import TurnCancelEvent
    from infra import state as runtime_state
    from infra.checkpoint_queries import current_installed
    from infra.database import get_db
    from llm.resolution import resolve_execution_target
    from llm.router import LLMResponse, ToolCallRequest

    target = replace(resolve_execution_target("openai/test-checkpoint"), context_window=WINDOW)
    monkeypatch.setattr("llm.resolution.resolve_execution_target", lambda *_a, **_k: target)
    db = get_db()
    _seed(db, target.catalog_id)
    db.execute("UPDATE messages SET content=? WHERE id='a6'", (OLD_HISTORY,))
    db.execute("UPDATE checkpoints SET source_harness='native',writer_harness='native'")
    db.commit()
    selection = installed_replay(current_installed(THREAD, db=db))
    db.close()

    async def execute(_name, arguments):
        await look(target, f"during_{arguments['call']}")
        return f"RESULT_OF_{arguments['call']}"

    agent = SimpleNamespace(
        context=ContextBuilder(tmp_path), temperature=0.7, max_iterations=3, _strip_think=lambda content: content,
        _tool_hint=lambda _calls: "", workspace=tmp_path,
        tools=SimpleNamespace(get_definitions=lambda: [], execute=execute))
    messages, _ = await build_real_send_prefix(
        agent=agent, thread_id=THREAD, turn_model=target.catalog_id, fresh_context=False, project_id=None,
        model_context_window=WINDOW, replay_selection=selection, tool_definitions=[],
        selected_model=target.catalog_id)
    fit = attach_native_provider_fit_ledger(
        model=target.catalog_id, target_catalog_id=target.catalog_id, proven_target_window_tokens=WINDOW,
        messages=messages, tools=[], input_identity="turn-current", current_input=messages[-1]).fit_ledger
    identity = TurnIdentity("turn-current", 0)
    cancel = TurnCancelEvent()
    cancel.bind_turn_identity(identity)
    monkeypatch.setitem(runtime_state._active_turns, THREAD, cancel)
    state = turn_iteration._IterationState(
        messages=messages, context_usage={"checkpoint_generation_id": "floor"}, tool_definitions=[],
        context_identity=None, fit_ledger=fit, fit_current_input=messages[-1],
        checkpoint_source_messages=list(messages), turn_model=target.catalog_id, provider_delivery_settled=True,
        last_measured_call_usage={"prompt_tokens": fit.rendered_input_tokens, "completion_tokens": 1},
        last_measured_rendered_input_tokens=fit.rendered_input_tokens)
    native_last_send.hold_results(state, THREAD, turn=cancel)  # the full chat's step has settled
    await look(target, "full")

    replies = iter([["next-call"], ["pair-1", "pair-2"], []])
    sent = []

    async def completion(messages, tools, **_kwargs):
        sent.append(deepcopy(messages))  # the loop goes on adding to its own list
        await look(target, f"send_{len(sent)}")
        calls = [ToolCallRequest(id=call, name="test", arguments={"call": call}) for call in next(replies)]
        return LLMResponse("done", tool_calls=calls, usage={
            "prompt_tokens": state.fit_ledger.rendered_input_tokens, "completion_tokens": 1})

    async def on_step(kind, payload):
        """Save the step's rows and hand each result's row back, as the turn's own event writer does."""
        if kind == "tool_calls_start":
            step = f"step-{payload['tool_call_dicts'][0]['id']}"
            _add_rows((step, "assistant", "", {"llm_tool_calls": payload["tool_call_dicts"]}))
            return step
        if kind == "tool_complete":
            call, result = payload["id"], payload["result"]
            step = "step-next-call" if call == "next-call" else "step-pair-1"
            _add_rows(_result_row(f"row-{call}", call, step))
            return ToolExecutionResult(
                message_id=f"row-{call}", assistant_step_id=step, invocation_id=call, provider_tool_call_id=call,
                name="test", content=result, content_sha256=hashlib.sha256(result.encode()).hexdigest(),
                content_byte_count=len(result.encode()), is_error=False)
        return None

    monkeypatch.setattr("llm.providers.openai.openai_completion", completion)
    release, _waiting, installed = await _start_checkpoint(monkeypatch, target, tmp_path, identity)
    release.set()
    try:
        await asyncio.wait_for(turn_iteration._run_loop(
            agent, state, THREAD, target.catalog_id, {}, cancel, on_step, None, None, None, identity, None,
        ), _HANG_GUARD_SECONDS)
        assert (await installed("new-checkpoint")).status == "installed"
    finally:
        await fork_runtime.shutdown_forks()
        await runtime.shutdown_checkpoint_wakes()
        native_last_send.forget_last_send(THREAD)
    return sent


@pytest.mark.asyncio
async def test_a_native_chat_too_full_to_copy_can_be_copied_from_the_first_reply_after_its_summary(
    isolated_db, monkeypatch, tmp_path, record_property,
):
    from core import fork_last_send
    from core.comment_side_run_kind import COMMENT_SIDE_RUN_KIND
    from core.fork_native_tools import input_room

    copies = {}

    async def look(target, moment: str) -> None:
        """What a side run started at this moment would get: its copy, and its size test's count or refusal."""
        request = ProviderForkRequest(fork_id="side-run", thread_id=THREAD, target=target, instruction=INSTRUCTION,
                                      reasoning_effort=None, working_dir=str(tmp_path))
        source = await fork_last_send.last_send(THREAD, target=target, binary=None)
        warm = replace(request, warm_source=source)
        room = input_room(warm, [*source.prefix_messages, {"role": "user", "content": INSTRUCTION}],
                          list(source.tool_definitions), FORK_TOOL_ROUND_TRIP_TOKENS)
        try:
            await fork_last_send.fork_request(request, COMMENT_SIDE_RUN_KIND)
            refused = None
        except WarmForkUnusable as refusal:
            refused = refusal.reason
        copies[moment] = SimpleNamespace(messages=list(source.prefix_messages), room=room, refused=refused)

    sent = await _native_full_chat(monkeypatch, tmp_path, look)
    # 1. The full chat has an exact copy, and it is refused for size alone.
    figures = {name: (copy.room.counted, copy.room.bound, copy.room.unusable, copy.refused, len(copy.messages))
               for name, copy in copies.items()}
    record_property("tokens", f"(counted, limit, unusable, refused, messages) {figures} window={WINDOW}")
    full, opening, settled, both = (copies[name] for name in ("full", "send_1", "send_2", "send_3"))
    assert full.refused == "warm_fork_over_window" and full.room.unusable is None
    assert full.room.counted > WINDOW and OLD_HISTORY in json.dumps(full.messages)

    # 2. Straight after the summary there is an exact copy, the send that opens the summarized chat. It is refused
    # until that send is answered, though it is small: the only measured count is still the full chat's.
    assert opening.messages == sent[0]
    assert "NEW_CHECKPOINT_BODY" in json.dumps(opening.messages) and OLD_HISTORY not in json.dumps(opening.messages)
    assert opening.room.counted < opening.room.bound
    assert (opening.room.unusable, opening.refused) == ("estimate_below_rendered_input", "warm_fork_over_window")
    # Its answer measures it, so from then on, with the next step's tool still running, the same copy fits.
    running = copies["during_next-call"]
    assert (running.messages, running.room.unusable, running.refused) == (opening.messages, None, None)

    # 3. Once the next step has settled the copy ends at that step, and fits.
    assert settled.messages == sent[1] and "RESULT_OF_next-call" in settled.messages[-1]["content"]
    assert (settled.room.unusable, settled.refused) == (None, None) and settled.room.counted < settled.room.bound

    # 4. A step of two calls is in no copy until both results are.
    assert copies["during_pair-1"].messages == copies["during_pair-2"].messages == settled.messages
    assert both.messages == sent[2] and both.refused is None
    assert [message["tool_call_id"] for message in both.messages[-2:]] == ["pair-1", "pair-2"]
