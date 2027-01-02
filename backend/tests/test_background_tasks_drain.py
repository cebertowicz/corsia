"""The background-task keeper's shutdown drain: cancel, join, repeat, no reraise."""

import asyncio
import threading

import pytest

from infra.background_tasks import background_tasks, drain, remaining, track_background_task
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained, warnings_logged  # noqa: F401  (fixtures)


def _forget(task: asyncio.Task) -> None:
    """Drop a task left pending on purpose, without asyncio logging its collection during a later test."""
    background_tasks.discard(task)
    task._log_destroy_pending = False  # asyncio offers no public way to say this


def _strand_on_a_closed_loop() -> asyncio.Task:
    """A tracked task suspended on a future of a loop that then closed."""
    earlier = asyncio.new_event_loop()
    task = earlier.create_task(asyncio.Event().wait(), name="stranded-on-closed-loop")
    track_background_task(task)
    earlier.run_until_complete(asyncio.sleep(0))
    earlier.close()
    return task


@pytest.mark.asyncio
async def test_a_reader_looping_over_the_keeper_survives_a_task_tracked_mid_loop(drained) -> None:
    """Another loop's thread can track a task between two steps of any reader's loop (#4452).

    Tracking one inside the loop body is that interleaving, made certain. A plain set
    raises "Set changed size during iteration" on the loop's next step.
    """
    first = asyncio.create_task(asyncio.Event().wait(), name="tracked-before-the-loop")
    track_background_task(first)
    late: list[asyncio.Task] = []
    seen = []
    for task in background_tasks:
        seen.append(task)
        if not late:
            late.append(asyncio.create_task(asyncio.Event().wait(), name="tracked-mid-loop"))
            track_background_task(late[0])
    assert first in seen
    assert late[0] not in seen, "the loop read the live set, not a snapshot"
    assert late[0] in background_tasks


@pytest.mark.asyncio
async def test_a_task_stranded_on_a_closed_loop_is_dropped_not_joined(drained, warnings_logged) -> None:
    """A pending task whose loop closed (an earlier test's) can never finish or be joined.

    Cancelling it would touch the closed loop, so the drain drops it, says so, and
    does not count it as residue.
    """
    stranded = await asyncio.to_thread(_strand_on_a_closed_loop)
    try:
        assert not stranded.done()
        assert remaining() == 0
        await drain()
        assert stranded not in background_tasks
        assert any("stranded-on-closed-loop" in line for line in warnings_logged)
    finally:
        _forget(stranded)


@pytest.mark.asyncio
async def test_a_task_on_another_open_loop_is_cancelled_there_not_joined(drained, warnings_logged) -> None:
    """A loop can join only its own tasks: one on another live loop is cancelled on that loop."""
    other = asyncio.new_event_loop()
    runner = threading.Thread(target=other.run_forever, daemon=True)
    runner.start()

    async def start_there() -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(asyncio.Event().wait(), name="on-another-loop")
        track_background_task(task)
        return task

    try:
        task = await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(start_there(), other))
        await drain()
        ended = asyncio.run_coroutine_threadsafe(asyncio.wait({task}), other)
        await asyncio.wait_for(asyncio.wrap_future(ended), timeout=_HANG_GUARD_SECONDS)
        assert task.cancelled()
        assert any("on-another-loop" in line for line in warnings_logged)
    finally:
        other.call_soon_threadsafe(other.stop)
        runner.join(timeout=_HANG_GUARD_SECONDS)
        other.close()


def _suspend_on_an_idle_loop() -> tuple[asyncio.AbstractEventLoop, asyncio.Task]:
    """A tracked task suspended on a future of an open loop that is not running."""
    idle = asyncio.new_event_loop()
    task = idle.create_task(asyncio.Event().wait(), name="loop-closed-mid-drain")
    track_background_task(task)
    idle.run_until_complete(asyncio.sleep(0))
    return idle, task


@pytest.mark.asyncio
async def test_a_loop_closing_mid_drain_still_lets_this_loop_join_its_own(
    drained, warnings_logged, monkeypatch
) -> None:
    """Another loop closing between the stranded check and its cancel must not skip this loop's join."""
    idle, foreign = await asyncio.to_thread(_suspend_on_an_idle_loop)

    def closed_since(*_args) -> None:
        raise RuntimeError("Event loop is closed")

    monkeypatch.setattr(idle, "call_soon_threadsafe", closed_since)
    own = asyncio.get_running_loop().create_task(asyncio.Event().wait(), name="own-loop")
    track_background_task(own)
    try:
        await drain()
        assert own.cancelled()
        assert foreign not in background_tasks
        assert any("loop-closed-mid-drain" in line and "stranded" in line for line in warnings_logged)
        assert not any("loop-closed-mid-drain" in line and "asked to cancel" in line for line in warnings_logged)
    finally:
        _forget(foreign)
        idle.close()


@pytest.mark.asyncio
async def test_drain_cancels_and_joins_a_running_tracked_task(drained) -> None:
    stopped = asyncio.Event()

    async def running() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    task = asyncio.create_task(running())
    track_background_task(task)
    await asyncio.sleep(0)  # let the task reach its first real await
    await drain()
    assert task.cancelled()
    assert stopped.is_set()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_three_document_editor_tasks(drained, monkeypatch, tmp_path) -> None:
    """Each document-editor start hands its detached task to the keeper, so drain cancels it.

    The three starts, exercised as production exercises them: the preview fragment feed,
    ``comment_turn._spawn`` and ``section_turn._spawn``.
    """
    from doceditor import agent_comment_writes
    from doceditor.live_preview import PreviewRoute
    from ws import comment_turn, section_turn

    blocked = asyncio.Event()

    async def blocking(*_args) -> None:
        blocked.set()
        await asyncio.Event().wait()

    already = {task for task in background_tasks if not task.done()}

    def new_tasks() -> set[asyncio.Task]:
        return {task for task in background_tasks if not task.done()} - already

    # live_preview: a complete fragment starts the call's resolve task.
    route = PreviewRoute()
    route.loop = asyncio.get_running_loop()
    monkeypatch.setattr(route, "_resolve", blocking)
    route.start("call-1", thread_id="thread-1", turn_id=None, tool="write_file", workspace=tmp_path)
    route.update("call-1", '{"path": "notes.md"}')
    assert route.calls["call-1"].resolving, "the fragment feed did not start a resolve"
    await asyncio.wait_for(blocked.wait(), timeout=_HANG_GUARD_SECONDS)
    await asyncio.sleep(0)
    preview = new_tasks()

    # comment_turn and section_turn: serving a freed hold is the spawned work.
    blocked.clear()
    monkeypatch.setattr(agent_comment_writes, "serve_freed", blocking)
    comment_turn._spawn(comment_turn._serve(["root-1"]))
    await asyncio.sleep(0)
    comment = new_tasks() - preview
    section_turn._spawn(["artifact-1:Section"])
    await asyncio.sleep(0)
    section = new_tasks() - preview - comment

    observed = {"live_preview": preview, "comment_turn": comment, "section_turn": section}
    await drain()
    missing = [name for name, tasks in observed.items() if not tasks]
    assert not missing, f"document-editor tasks the keeper does not track: {missing}"
    for name, tasks in observed.items():
        assert all(task.cancelled() for task in tasks), f"{name} survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_presence_socket_release(drained, monkeypatch) -> None:
    """The socket-close release hands its detached task to the keeper, so drain cancels it.

    Exercised as production exercises it: ``release_socket`` on a closing socket,
    with the release itself blocked on an ``asyncio.Event``.
    """
    from ws import presence_control

    blocked = asyncio.Event()

    async def blocking(_session: str) -> None:
        blocked.set()
        await asyncio.Event().wait()

    already = {task for task in background_tasks if not task.done()}

    monkeypatch.setattr(presence_control, "_release_socket", blocking)
    presence_control.release_socket(object())
    await asyncio.wait_for(blocked.wait(), timeout=_HANG_GUARD_SECONDS)
    released = {task for task in background_tasks if not task.done()} - already
    assert released, "the socket release is not in the keeper"
    assert remaining() >= len(released)
    await drain()
    assert all(task.cancelled() for task in released), "the socket release survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_mcp_sign_in_tasks(drained, monkeypatch) -> None:
    """Each MCP sign-in start hands its detached task to the keeper, so drain cancels it.

    The two starts, exercised as production exercises them: the report a rejected refresh
    spawns (``mcp_oauth_auth._spawn``) and the connect a completed sign-in starts
    (``mcp_oauth_flow._connect_in_background``).
    """
    import tools.connected_apps_runtime as runtime
    import tools.mcp_oauth_auth as mcp_oauth_auth
    import tools.mcp_oauth_flow as mcp_oauth_flow

    blocked = asyncio.Event()

    async def blocking(*_args) -> None:
        blocked.set()
        await asyncio.Event().wait()

    already = {task for task in background_tasks if not task.done()}

    def new_tasks() -> set[asyncio.Task]:
        return {task for task in background_tasks if not task.done()} - already

    # mcp_oauth_auth: a lost sign-in spawns the report that withdraws the app's tools.
    monkeypatch.setattr(mcp_oauth_auth, "_report_lost", blocking)
    mcp_oauth_auth._spawn(mcp_oauth_auth._report_lost("app-1"))
    await asyncio.sleep(0)
    report = new_tasks()

    # mcp_oauth_flow: a completed sign-in connects the app in the background.
    monkeypatch.setattr(runtime, "apply_connected_app_runtime", blocking)
    mcp_oauth_flow._connect_in_background("app-2")
    await asyncio.sleep(0)
    connect = new_tasks() - report

    observed = {"mcp_oauth_auth": report, "mcp_oauth_flow": connect}
    await drain()
    missing = [name for name, tasks in observed.items() if not tasks]
    assert not missing, f"MCP sign-in tasks the keeper does not track: {missing}"
    for name, tasks in observed.items():
        assert all(task.cancelled() for task in tasks), f"{name} survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_sign_in_shutdown_ends_a_connect_before_the_drain(drained, monkeypatch) -> None:
    """The connected-app sign-in shutdown owner still ends a sign-in's connect itself.

    It runs before the MCP sessions shut down; the keeper's drain runs after them, so a
    connect left for the drain could open a session the MCP shutdown already passed.
    """
    import tools.connected_apps_runtime as runtime
    import tools.mcp_oauth_flow as mcp_oauth_flow

    async def blocking(*_args) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "apply_connected_app_runtime", blocking)
    mcp_oauth_flow._connect_in_background("app-3")
    await asyncio.sleep(0)
    connects = [task for task in background_tasks if task.get_name() == "mcp_oauth_flow:connect"]
    assert connects
    await mcp_oauth_flow.stop_all()
    assert all(task.cancelled() for task in connects)


@pytest.mark.asyncio
async def test_drain_cancels_the_two_thread_title_tasks(drained, monkeypatch) -> None:
    """Each thread-title start hands its detached task to the keeper, so drain cancels it.

    The two starts, exercised as production exercises them: ``run_post_turn_tasks``'s
    placeholder-title replacement and ``_record_title_usage_detached``'s ledger write.
    """
    from core import thread_naming
    from ws import post_turn

    blocked = asyncio.Event()

    async def blocking(*_args) -> None:
        blocked.set()
        await asyncio.Event().wait()

    async def _ws_send(_msg: dict) -> None:
        return None

    already = {task for task in background_tasks if not task.done()}

    def new_tasks() -> set[asyncio.Task]:
        return {task for task in background_tasks if not task.done()} - already

    # post_turn: a completed turn starts the placeholder-title replacement.
    monkeypatch.setattr(post_turn, "ensure_thread_title", blocking)
    await post_turn.run_post_turn_tasks("thread-title-1", "content", _ws_send)
    await asyncio.wait_for(blocked.wait(), timeout=_HANG_GUARD_SECONDS)
    await asyncio.sleep(0)
    title = {task for task in new_tasks()
             if task.get_name() == "post_turn:ensure_thread_title"}

    # thread_naming: the title call's usage write starts in a task of its own.
    blocked.clear()
    monkeypatch.setattr(thread_naming, "_record_title_usage", blocking)
    thread_naming._record_title_usage_detached([object()], "thread-title-1")
    await asyncio.wait_for(blocked.wait(), timeout=_HANG_GUARD_SECONDS)
    await asyncio.sleep(0)
    usage = {task for task in new_tasks()
             if task.get_name() == "thread_naming:title_usage"}

    observed = {"post_turn": title, "thread_naming": usage}
    missing = [name for name, tasks in observed.items() if not tasks]
    assert not missing, f"thread-title tasks the keeper does not track: {missing}"
    assert remaining() >= 2
    await drain()
    for name, tasks in observed.items():
        assert all(task.cancelled() for task in tasks), f"{name} survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_first_use_image_check(drained, monkeypatch) -> None:
    """A successful reply's image check hands its task to the keeper, so drain cancels it.

    The check outlives the reply that triggered it and can hold an outbound request
    open, so shutdown has to end it before the storage teardown that follows.
    """
    from llm import external_image_input as image

    async def blocking(*_args) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(image, "_detect_first_use", blocking)
    image.schedule_first_use_detection("s1", "m1")
    await asyncio.sleep(0)
    loop = asyncio.get_running_loop()
    checks = [task for task in background_tasks
              if task.get_name() == "external_image_input:first_use:s1/m1"
              and task.get_loop() is loop]
    assert len(checks) == 1, f"first-use image checks the keeper tracks on this loop: {checks}"
    (check,) = checks
    await drain()
    assert check.cancelled(), "the image check survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_merged_pr_record(drained, monkeypatch) -> None:
    """The merged-PR record is the process keeper's task, so shutdown drains it.

    The record's body runs in a worker thread, so the drain cancels its task here and
    the thread is released afterwards to let it finish.
    """
    from infra import worktree_reaper_pr

    release = threading.Event()

    def blocking(_payload: dict) -> None:
        release.wait(_HANG_GUARD_SECONDS)

    monkeypatch.setattr(worktree_reaper_pr, "_record_merged_pr_safely", blocking)
    loop = asyncio.get_running_loop()
    try:
        worktree_reaper_pr.schedule_merged_pr_record({})
        await asyncio.sleep(0)
        records = [task for task in background_tasks
                 if task.get_name() == "worktree_reaper_pr:merged_pr_record"
                 and task.get_loop() is loop]
        assert len(records) == 1, f"the merged-PR record is not kept by the keeper: {records}"
        await drain()
        assert all(task.cancelled() for task in records), "the record survived the drain"
        assert remaining() == 0
    finally:
        release.set()


@pytest.mark.asyncio
async def test_drain_repeats_to_catch_a_task_started_during_a_pass(drained) -> None:
    child: asyncio.Task | None = None

    async def grandchild() -> None:
        await asyncio.Event().wait()

    async def parent() -> None:
        nonlocal child
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Entered the set while the drain's first pass was joining: only a
            # repeat drain finds it. Without the repeat, remaining() stays 1.
            child = asyncio.create_task(grandchild())
            track_background_task(child)
            raise

    task = asyncio.create_task(parent())
    track_background_task(task)
    await asyncio.sleep(0)  # let the parent reach its first real await
    await drain()
    assert child is not None
    assert child.cancelled()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_does_not_reraise_a_task_that_already_failed(drained) -> None:
    async def failing() -> None:
        raise RuntimeError("already logged by the observer")

    failed = asyncio.create_task(failing())
    track_background_task(failed)
    with pytest.raises(RuntimeError):
        await failed
    await asyncio.sleep(0)  # the observer discards and logs it

    async def running() -> None:
        await asyncio.Event().wait()

    runner = asyncio.create_task(running())
    track_background_task(runner)
    await drain()  # must not raise for the task that failed before the drain
    assert runner.cancelled()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_ends_the_login_check_a_shielded_waiter_awaits(drained, monkeypatch) -> None:
    from connections import harness_usage_check as checks

    async def control_read(provider: str, account_id: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(checks, "_CHECKS", {})
    monkeypatch.setattr(checks, "_check", control_read)
    read = checks._login_check_task("claude", "account-1")
    await asyncio.sleep(0)
    assert read in background_tasks
    await drain()
    assert read.cancelled()
    assert remaining() == 0


@pytest.mark.asyncio
async def test_a_stop_receipt_failure_is_logged_by_the_keeper(drained, monkeypatch) -> None:
    import infra.background_tasks as keeper
    import ws

    logged: list[str] = []

    class _Logger:
        def opt(self, **_kwargs):
            return self

        def error(self, message, *args) -> None:
            logged.append(message.format(*args))

    async def failing_receipt(_ws, _sid, action, _turn_id) -> None:
        action.close()
        raise RuntimeError("receipt send failed")

    monkeypatch.setattr(keeper, "logger", _Logger())
    monkeypatch.setattr(ws, "_send_stop_receipt", failing_receipt)
    ws._handle_stop({}, "thread-1", None)
    await asyncio.sleep(0)  # the receipt task runs and fails
    await asyncio.sleep(0)  # its done callbacks run
    assert any("failing_receipt" in line for line in logged)


async def _run_retire_after_stop(monkeypatch, *, cancel: bool) -> list[object]:
    from ws import stop_runtime

    driven: list[object] = []
    retiring = asyncio.Event()

    async def retire_owners(*_args) -> bool:
        retiring.set()
        await asyncio.Event().wait()
        return True

    async def broadcast_rows(*_args) -> None:
        return None

    async def drive(settlement) -> None:
        driven.append(settlement)

    monkeypatch.setattr(stop_runtime, "_retire_stop_owners", retire_owners)
    monkeypatch.setattr(stop_runtime, "_abandon_stop_owners", lambda *_args: None)
    monkeypatch.setattr("infra.send_broadcast.broadcast_message_rows", broadcast_rows)
    monkeypatch.setattr("core.turn_core.drive_turn_settlement", drive)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + (60.0 if cancel else 0.0)
    task = asyncio.create_task(stop_runtime.retire_after_stop(
        "thread-1", "turn-1", None, "settlement", (), deadline, None,
    ))
    track_background_task(task)
    if cancel:
        await retiring.wait()
        await drain()
        assert task.cancelled()
    else:
        await task
    return driven


@pytest.mark.asyncio
async def test_drain_cancelling_a_stop_settlement_starts_no_successor(drained, monkeypatch) -> None:
    assert await _run_retire_after_stop(monkeypatch, cancel=True) == []


@pytest.mark.asyncio
async def test_an_expired_stop_deadline_still_drives_the_successor(drained, monkeypatch) -> None:
    assert await _run_retire_after_stop(monkeypatch, cancel=False) == ["settlement"]
