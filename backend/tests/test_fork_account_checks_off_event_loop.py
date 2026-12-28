"""A fork's account checks run on the database pool, and nothing reaches the model once it is stopped.

Each check opens its own connection and can wait on SQLite for seconds, so none may run on the thread
that drives the event loop. Moving one off the loop lets a cancel or a Stop arrive while it runs: these
cases hold the check, deliver one, release the check, and look at what the fork did next. The isolated
structured calls make the same checks before their own model input, and have no Stop event.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from connections import account_operation, fact_memo
from connections.account_policy import AccountAdmissionError
from core import checkpoint_runtime as runtime
from core import fork_account, fork_cc, fork_cc_io, fork_codex, fork_codex_control
from core.checkpoint_fork_kind import CHECKPOINT_KIND
from core.fork_types import ProviderForkResult
from llm import isolated_admission, isolated_structured
from native_checkpoint_fixtures import seed_vendor_checkpoint_thread
from test_checkpoint_external_adapters import WaitingProcess, _request, _target
from test_checkpoint_runtime import _checkpoint, _clean_runtime, _provider, _seed  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_db", "signed_in_defaults")
DISCOVERED_MODELS = {"claude-code": ("catalog-claude-code",), "codex": ("catalog-codex",)}
PAYLOAD = b"Write a checkpoint."


class Check:
    """One real account check: where each call ran, and a hold on the ``held``-th call."""

    def __init__(self, real) -> None:
        self.real, self.held, self.error = real, 0, None
        self.calls: list[tuple[bool, object]] = []
        self.entered, self.release = threading.Event(), threading.Event()

    def __call__(self, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        self.calls.append((on_loop, fact_memo._scope.answers))
        if len(self.calls) == self.held:
            self.entered.set()
            assert self.release.wait(5), "the check was never released"
        if self.error is not None:
            raise self.error
        return self.real(*args, **kwargs)

    async def reached(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, 5)


@pytest.fixture
def admit(monkeypatch) -> Check:
    check = Check(fork_account.admit_fork)
    monkeypatch.setattr(fork_account, "admit_fork", check)
    monkeypatch.setattr(fork_codex, "admit_fork", check)
    return check


@pytest.fixture
def write(monkeypatch) -> Check:
    check = Check(fork_account.require_fork_write)
    monkeypatch.setattr(fork_account, "require_fork_write", check)
    return check


class Process(WaitingProcess):
    """A Claude process that records what it is sent and ends its call once it has the input."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[bytes] = []
        self.dying, self.dies_at_once = asyncio.Event(), True

    def write(self, data) -> None:
        self.sent.append(data)

    def close(self) -> None:
        self._finish(0)

    def terminate(self) -> None:
        self.dying.set()
        if self.dies_at_once:
            self._finish(-15)


@pytest.fixture
def claude(monkeypatch):
    """A Claude fork whose process is ``process``; ``spawned`` counts the starts."""
    seed_vendor_checkpoint_thread([_target("claude-code")])
    state = SimpleNamespace(process=None, spawned=0)

    async def prepare(*_args):
        return PAYLOAD

    async def spawn(*_args, **_kwargs):
        state.spawned += 1
        state.process = Process()
        return state.process

    async def recorded(*_args):
        return None

    monkeypatch.setattr("core.fork_cc_cold.prepare_cold_payload", prepare)
    monkeypatch.setattr("core.fork_cc_limit.record_fork_limit", recorded)
    monkeypatch.setattr(fork_cc.fork_cc_commands, "cold_command", lambda *_args, **_kwargs: ["claude"])
    monkeypatch.setattr(fork_cc, "_fork_env", lambda *_args: {})
    monkeypatch.setattr(fork_cc, "_spawn_process", spawn)
    monkeypatch.setattr(fork_cc.fork_cc_result, "result_after_process",
                        lambda *_args, **_kwargs: ProviderForkResult("body", None))
    state.request = _request(_target("claude-code"), None, binary="unused")
    state.invoke = lambda stop: fork_cc.invoke_fork(state.request, stop, kind=CHECKPOINT_KIND)
    return state


@pytest.fixture
def codex(monkeypatch):
    """A Codex fork up to its app-server start; ``fitted`` and ``started`` count what it reached."""
    seed_vendor_checkpoint_thread([_target("codex")])
    state = SimpleNamespace(fitted=0, started=0)

    def fit(request, _cwd, *, kind):
        state.fitted += 1
        return request, SimpleNamespace(first_included_seq=1)

    async def start(*_args, **_kwargs):
        state.started += 1
        return ProviderForkResult("body", None)

    monkeypatch.setattr(fork_codex, "_fit_cold_request", fit)
    monkeypatch.setattr(fork_codex, "_run_app_server_fork", start)
    request = _request(_target("codex"), None, binary="unused")
    state.invoke = lambda stop: fork_codex.invoke_fork(request, stop, kind=CHECKPOINT_KIND)
    return state


@pytest.fixture
def checkpoint(monkeypatch):
    """A Claude checkpoint attempt up to its provider call; ``invoked`` counts the calls."""
    _seed("thread-1")
    state = SimpleNamespace(invoked=0)

    async def invoke(_request, _cancel):
        state.invoked += 1
        raise RuntimeError("provider failed")

    async def start():
        await runtime.request_checkpoint(
            replace(_checkpoint("thread-1", "cp"), writer_harness="claude-code", writer_model="catalog-claude-code"),
            replace(_provider("thread-1", "cp"), target=_target("claude-code")),
        )
        return runtime._tasks["cp"]

    monkeypatch.setattr(runtime, "_invoke", invoke)
    state.start = start
    return state


async def _admitted(request):
    return await asyncio.to_thread(fork_account.admit_fork, request)


def _exchange(process, request, stop):
    boundary = fork_cc_io._ToolBoundary(process, SimpleNamespace(observe=lambda _record: None), stop)
    return fork_cc_io._exchange(process, request, stop, None, boundary, bytearray(), bytearray(), 0.0)


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.005)


async def _cancel_during(check: Check, task: asyncio.Task) -> None:
    await check.reached()
    task.cancel()
    await _settle()
    assert not task.done(), "the cancelled fork left its running check behind"
    check.release.set()


# --- where the checks run -------------------------------------------------------------------------------------


async def test_the_check_before_the_model_input_is_written_runs_off_the_loop(claude, write):
    process = Process()
    await asyncio.wait_for(_exchange(process, await _admitted(claude.request), asyncio.Event()), 10)

    assert process.sent == [PAYLOAD]
    assert write.calls == [(False, None)]


async def test_a_claude_forks_checks_run_off_the_loop(claude, admit, write):
    result = await asyncio.wait_for(claude.invoke(asyncio.Event()), 10)

    assert (result.raw_body, claude.spawned, claude.process.sent) == ("body", 1, [PAYLOAD])
    assert admit.calls == [(False, None)]
    assert write.calls == [(False, None)] * 2  # before the process starts, and before its input


async def test_a_codex_forks_admission_runs_off_the_loop(codex, admit):
    result = await asyncio.wait_for(codex.invoke(asyncio.Event()), 10)

    assert (result.raw_body, codex.started) == ("body", 1)
    assert admit.calls == [(False, None)]


async def test_a_checkpoint_attempts_admission_runs_off_the_loop(checkpoint, admit):
    handle = await checkpoint.start()

    assert (await asyncio.wait_for(handle.task, 10)).error == "provider failed"
    assert checkpoint.invoked == 1
    assert admit.calls == [(False, None)]


# --- a refusal is the same refusal ---------------------------------------------------------------------------


async def test_a_refused_claude_admission_raises_the_same_error_and_starts_nothing(claude, admit):
    admit.error = AccountAdmissionError("usage_limited")

    with pytest.raises(AccountAdmissionError) as refused:
        await asyncio.wait_for(claude.invoke(asyncio.Event()), 10)
    assert refused.value is admit.error
    assert claude.spawned == 0


async def test_a_refused_codex_admission_raises_the_same_error_and_starts_nothing(codex, admit):
    admit.error = AccountAdmissionError("usage_limited")

    with pytest.raises(AccountAdmissionError) as refused:
        await asyncio.wait_for(codex.invoke(asyncio.Event()), 10)
    assert refused.value is admit.error
    assert (codex.fitted, codex.started) == (0, 0)


async def test_a_refused_write_check_sends_no_input(claude, write):
    process, request = Process(), await _admitted(claude.request)
    write.error = AccountAdmissionError("account_login_unverified")

    with pytest.raises(AccountAdmissionError) as refused:
        await asyncio.wait_for(_exchange(process, request, asyncio.Event()), 10)
    assert refused.value is write.error
    assert process.sent == []


async def test_a_refused_checkpoint_ends_failed_with_the_refusal(checkpoint, admit):
    admit.error = AccountAdmissionError("usage_limited")
    record = await asyncio.wait_for((await checkpoint.start()).task, 10)

    assert (record.status, record.error, checkpoint.invoked) == ("failed", str(admit.error), 0)


# --- the task is cancelled while the check runs --------------------------------------------------------------


async def test_a_cancel_during_the_write_check_sends_no_input(claude, write):
    process, request = Process(), await _admitted(claude.request)
    write.held = 1
    task = asyncio.create_task(_exchange(process, request, asyncio.Event()))
    await _cancel_during(write, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert process.sent == []


@pytest.mark.parametrize("held", ["admit", "write"])
async def test_a_cancel_during_a_claude_forks_checks_starts_no_process(claude, admit, write, held):
    check = {"admit": admit, "write": write}[held]
    check.held = 1
    task = asyncio.create_task(claude.invoke(asyncio.Event()))
    await _cancel_during(check, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert claude.spawned == 0


async def test_a_cancel_during_a_codex_forks_admission_starts_nothing(codex, admit):
    admit.held = 1
    task = asyncio.create_task(codex.invoke(asyncio.Event()))
    await _cancel_during(admit, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert (codex.fitted, codex.started) == (0, 0)


async def test_a_cancel_during_a_checkpoints_admission_still_ends_its_row(checkpoint, admit):
    admit.held = 1
    handle = await checkpoint.start()
    await _cancel_during(admit, handle.task)

    assert (await asyncio.wait_for(handle.task, 10)).status == "cancelled"
    assert (await runtime._read("cp")).status == "cancelled"
    assert checkpoint.invoked == 0


# --- Stop is pressed while the check runs --------------------------------------------------------------------


async def test_a_stop_during_the_write_check_sends_no_input_to_the_ending_process(claude, write):
    """The check can finish while the stopped process is still ending, before the exchange is cancelled."""
    process, request, stop = Process(), await _admitted(claude.request), asyncio.Event()
    process.dies_at_once = False
    write.held = 1
    task = asyncio.create_task(fork_cc_io.communicate_fork(process, request, stop, kind=CHECKPOINT_KIND, spawned_at=0.0))
    await write.reached()
    stop.set()
    await asyncio.wait_for(process.dying.wait(), 5)
    write.release.set()
    await _settle()
    process._finish(-15)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert process.sent == []


@pytest.mark.parametrize("pressed", ["before", "admit", "write"])
async def test_a_stop_during_a_claude_forks_checks_ends_as_a_stop_before_them(claude, admit, write, pressed):
    """A Claude fork stopped before its checks starts its process, sends it nothing and ends it."""
    stop = asyncio.Event()
    check = {"before": None, "admit": admit, "write": write}[pressed]
    if check is None:
        stop.set()
        task = asyncio.create_task(claude.invoke(stop))
    else:
        check.held = 1
        task = asyncio.create_task(claude.invoke(stop))
        await check.reached()
        stop.set()
        check.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert (claude.spawned, claude.process.sent, claude.process.returncode) == (1, [], -15)


async def test_a_stop_during_a_codex_forks_admission_starts_nothing(codex, admit):
    admit.held = 1
    stop = asyncio.Event()
    task = asyncio.create_task(codex.invoke(stop))
    await admit.reached()
    stop.set()
    admit.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert (codex.fitted, codex.started) == (0, 0)


async def test_a_stop_during_a_checkpoints_admission_ends_its_row_with_no_provider_call(checkpoint, admit):
    admit.held = 1
    handle = await checkpoint.start()
    await admit.reached()
    handle.cancel_event.set()
    admit.release.set()

    assert (await asyncio.wait_for(handle.task, 10)).status == "cancelled"
    assert checkpoint.invoked == 0


# --- the process exits by itself while the check runs --------------------------------------------------------


class ExitedProcess(Process):
    """A Claude process whose stdin is a broken pipe once it has exited."""

    def write(self, data) -> None:
        if self.returncode is not None:
            raise BrokenPipeError
        super().write(data)


async def _exit_during_the_write_check(claude, write, monkeypatch, stop):
    """A fork whose process exited during its held check, for longer than the exit limit."""
    process, request = ExitedProcess(), await _admitted(claude.request)
    write.held = 1
    limit = fork_cc_io._PROCESS_EXIT_TIMEOUT
    monkeypatch.setattr(fork_cc_io, "_PROCESS_EXIT_TIMEOUT", 0.01)
    task = asyncio.create_task(fork_cc_io.communicate_fork(process, request, stop, kind=CHECKPOINT_KIND, spawned_at=0.0))
    await write.reached()
    process._finish(1)
    await _settle()  # a limit started at the exit has run out by now
    monkeypatch.setattr(fork_cc_io, "_PROCESS_EXIT_TIMEOUT", limit)  # one started after the check has not
    assert not task.done()
    return process, task


async def test_an_exit_during_the_write_check_still_reports_the_processs_own_error(claude, write, monkeypatch):
    process, task = await _exit_during_the_write_check(claude, write, monkeypatch, asyncio.Event())
    write.release.set()

    output = await asyncio.wait_for(task, 10)
    assert (output.stderr, output.failure) == (b"provider stderr", None)
    assert output.input_note == "input write failed: BrokenPipeError"
    assert process.sent == []


async def test_an_exit_during_a_refused_write_check_still_raises_the_refusal(claude, write, monkeypatch):
    write.error = AccountAdmissionError("account_login_unverified")
    process, task = await _exit_during_the_write_check(claude, write, monkeypatch, asyncio.Event())
    write.release.set()

    with pytest.raises(AccountAdmissionError) as refused:
        await asyncio.wait_for(task, 10)
    assert refused.value is write.error
    assert process.sent == []


async def test_a_refusal_from_a_check_the_exit_limit_ran_out_on_is_still_raised(claude, write, monkeypatch):
    """The exit is seen while the input is still being prepared, so the limit is running when the check starts."""
    process, request, prepared = ExitedProcess(), await _admitted(claude.request), asyncio.Event()

    async def prepare(*_args):
        await prepared.wait()
        return PAYLOAD

    monkeypatch.setattr("core.fork_cc_cold.prepare_cold_payload", prepare)
    write.held, write.error = 1, AccountAdmissionError("account_login_unverified")
    monkeypatch.setattr(fork_cc_io, "_PROCESS_EXIT_TIMEOUT", 0.5)
    task = asyncio.create_task(fork_cc_io.communicate_fork(process, request, asyncio.Event(), kind=CHECKPOINT_KIND, spawned_at=0.0))
    await asyncio.sleep(0)
    process._finish(1)
    for _ in range(10):  # the exit is seen and its limit started, with no check running yet
        await asyncio.sleep(0)
    prepared.set()
    await write.reached()
    await asyncio.sleep(1.0)  # the limit has run out while the check is held
    assert not task.done()
    write.release.set()

    with pytest.raises(AccountAdmissionError) as refused:
        await asyncio.wait_for(task, 10)
    assert refused.value is write.error
    assert process.sent == []


@pytest.mark.parametrize("error", [None, AccountAdmissionError("account_login_unverified")], ids=["passes", "refuses"])
async def test_a_stop_after_an_exit_during_the_write_check_ends_as_a_stop(claude, write, monkeypatch, error):
    stop, write.error = asyncio.Event(), error
    process, task = await _exit_during_the_write_check(claude, write, monkeypatch, stop)
    stop.set()
    await _settle()
    write.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert process.sent == []


# --- the isolated structured calls make the same checks ------------------------------------------------------


@pytest.fixture
def structured(monkeypatch):
    """One structured call per harness; ``spawned``, ``dispatched``, ``sent`` and ``homes`` are what it reached."""
    seed_vendor_checkpoint_thread([_target("claude-code"), _target("codex")])
    state = SimpleNamespace(
        spawned=0, dispatched=0, sent=[], homes=0,
        admit=Check(isolated_admission.admit_structured), write=Check(isolated_admission.require_structured_write),
    )

    class CLI:
        returncode = 0

        async def communicate(self, prompt=None):
            if prompt is not None:
                state.sent.append(prompt)
            return b"", b""

    async def spawn(*_args, **_kwargs):
        state.spawned += 1
        return CLI()

    async def dispatched():
        state.dispatched += 1

    def home(*_args, **_kwargs):
        state.homes += 1
        raise RuntimeError("codex home reached")

    monkeypatch.setattr(isolated_admission, "admit_structured", state.admit)
    monkeypatch.setattr(isolated_admission, "require_structured_write", state.write)
    monkeypatch.setattr(isolated_structured.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr("connections.account_operation.operation_home", home)
    request = isolated_structured.IsolatedStructuredRequest(
        system_prompt="policy", user_prompt="input", output_schema={"type": "object"}, max_output_tokens=100,
        dispatch_observer=dispatched,
    )
    state.claude = lambda: isolated_structured._invoke_claude_code_structured(
        _target("claude-code"), request, binary="unused")
    state.codex = lambda: isolated_structured._invoke_codex_structured(_target("codex"), request, binary="unused")
    state.request = request
    return state


async def test_a_claude_structured_calls_checks_run_off_the_loop(structured):
    with pytest.raises(isolated_structured.IsolatedStructuredError):  # the fake CLI answers nothing
        await asyncio.wait_for(structured.claude(), 10)

    assert (structured.spawned, structured.dispatched, structured.sent) == (1, 1, [b"input"])
    assert structured.admit.calls == [(False, None)]
    assert structured.write.calls == [(False, None)] * 2


async def test_a_codex_structured_calls_admission_runs_off_the_loop(structured):
    with pytest.raises(RuntimeError, match="codex home reached"):
        await asyncio.wait_for(structured.codex(), 10)

    assert structured.admit.calls == [(False, None)]


@pytest.mark.parametrize(("check", "held", "spawned"), [("admit", 1, 0), ("write", 1, 0), ("write", 2, 1)])
async def test_a_cancel_during_a_claude_structured_calls_checks_sends_no_input(structured, check, held, spawned):
    held_check = getattr(structured, check)
    held_check.held = held
    task = asyncio.create_task(structured.claude())
    await _cancel_during(held_check, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert (structured.spawned, structured.sent) == (spawned, [])


async def test_a_cancel_during_a_codex_structured_calls_admission_makes_no_home(structured):
    structured.admit.held = 1
    task = asyncio.create_task(structured.codex())
    await _cancel_during(structured.admit, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert structured.homes == 0


# --- the Codex session builders run off the loop, where a bind already is -------------------------------------


_REAL_OPERATION_HOME = account_operation.operation_home
_REAL_RUN_SESSION = fork_codex_control.run_session


def _recording_home(roots):
    """The real ``operation_home``, recording each temporary root it entered."""

    @asynccontextmanager
    async def home(request, **kwargs):
        async with _REAL_OPERATION_HOME(request, **kwargs) as entered:
            roots.append(entered[1])
            yield entered

    return home


@pytest.fixture
def codex_build(monkeypatch):
    """A real Codex fork build, stopping at its session start; ``built`` counts the sessions run."""
    seed_vendor_checkpoint_thread([_target("codex")])
    state = SimpleNamespace(built=0, session=None)

    def fit(request, _cwd, *, kind):
        return request, SimpleNamespace(first_included_seq=1, input_tokens=10,
                                        as_prompt=lambda instruction: instruction)

    async def run_session(session, _capture, _item_limit, _stop):
        state.built += 1
        state.session = session
        return ProviderForkResult("body", None)

    monkeypatch.setattr(fork_codex, "_fit_cold_request", fit)
    monkeypatch.setattr(fork_codex, "_fork_tools", lambda *a, **k: (object(), ()))
    monkeypatch.setattr("core.fork_codex_control.run_session", run_session)
    request = _request(_target("codex"), None, binary="unused")
    state.invoke = lambda stop: fork_codex.invoke_fork(request, stop, kind=CHECKPOINT_KIND)
    return state


async def test_a_codex_forks_session_binds_off_the_loop(codex_build, monkeypatch):
    bind = Check(fork_codex.bind_fork_session)
    monkeypatch.setattr(fork_codex, "bind_fork_session", bind)
    result = await asyncio.wait_for(codex_build.invoke(asyncio.Event()), 10)

    assert (result.raw_body, codex_build.built) == ("body", 1)
    assert bind.calls == [(False, None)]
    assert codex_build.session.vendor_account_bound is True


async def test_a_cancel_during_a_codex_forks_bind_starts_nothing_and_retires_the_home(codex_build, monkeypatch):
    bind = Check(fork_codex.bind_fork_session)
    bind.held = 1
    monkeypatch.setattr(fork_codex, "bind_fork_session", bind)
    roots = []
    monkeypatch.setattr(account_operation, "operation_home", _recording_home(roots))
    task = asyncio.create_task(codex_build.invoke(asyncio.Event()))
    await _cancel_during(bind, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert codex_build.built == 0
    assert len(roots) == 1 and not roots[0].exists()


async def test_a_stop_during_a_codex_forks_bind_starts_nothing(codex_build, monkeypatch):
    """A stop landing during the bind is honored by the real run_session before any process starts."""
    bind = Check(fork_codex.bind_fork_session)
    bind.held = 1
    monkeypatch.setattr(fork_codex, "bind_fork_session", bind)
    started = []

    class Session:
        def __init__(self, **_kwargs):
            pass

        async def start(self):
            started.append(True)
            return False

        async def terminate(self):
            pass

    monkeypatch.setattr("subagents.codex_app_server.CodexAppServerSession", Session)
    monkeypatch.setattr("core.fork_codex_control.run_session", _REAL_RUN_SESSION)
    stop = asyncio.Event()
    task = asyncio.create_task(codex_build.invoke(stop))
    await bind.reached()
    stop.set()
    bind.release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert started == []


class RefusedSession:
    """A Codex session whose start is refused, so the call ends where a refused start ends."""

    def __init__(self) -> None:
        self.started, self.closed = 0, 0

    async def start(self) -> bool:
        self.started += 1
        return False

    async def close(self) -> None:
        self.closed += 1


async def test_a_codex_structured_session_binds_off_the_loop(structured, monkeypatch):
    bind = Check(account_operation.bind_operation_session)
    monkeypatch.setattr(account_operation, "bind_operation_session", bind)
    roots = []
    monkeypatch.setattr(account_operation, "operation_home", _recording_home(roots))
    session = RefusedSession()

    with pytest.raises(isolated_structured.IsolatedStructuredError):
        await asyncio.wait_for(
            isolated_structured._invoke_codex_structured(
                _target("codex"), structured.request, binary="unused",
                session_factory=lambda **_kwargs: session),
            10,
        )

    assert bind.calls == [(False, None)]
    assert (structured.dispatched, session.started, session.closed) == (0, 1, 1)
    assert len(roots) == 1 and not roots[0].exists()


async def test_a_cancel_during_a_codex_structured_bind_starts_nothing_and_retires_the_home(structured, monkeypatch):
    bind = Check(account_operation.bind_operation_session)
    bind.held = 1
    monkeypatch.setattr(account_operation, "bind_operation_session", bind)
    roots = []
    monkeypatch.setattr(account_operation, "operation_home", _recording_home(roots))
    session = RefusedSession()
    task = asyncio.create_task(isolated_structured._invoke_codex_structured(
        _target("codex"), structured.request, binary="unused",
        session_factory=lambda **_kwargs: session))
    await _cancel_during(bind, task)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert (session.started, structured.dispatched) == (0, 0)
    assert len(roots) == 1 and not roots[0].exists()
