"""The shutdown drain ends the integration connectors' detached work.

Each test starts the work through the entry point production uses, holds its body
open, and requires the drain to find and cancel it.
"""

import asyncio

import pytest
from mailhost_helpers import add_account, authority, conductor, env, servers  # noqa: F401  (fixtures)

from infra.background_tasks import background_tasks, drain, remaining
from tests.background_tasks_helpers import _HANG_GUARD_SECONDS, drained  # noqa: F401  (fixtures)


def _tracked(name: str) -> list[asyncio.Task]:
    """The keeper's tasks of this exact name on this test's loop."""
    loop = asyncio.get_running_loop()
    return [task for task in background_tasks.copy() if task.get_name() == name and task.get_loop() is loop]


@pytest.mark.asyncio
async def test_drain_cancels_a_github_webhook_dispatch(drained, monkeypatch) -> None:
    from events import ingress
    from events.connectors.github_webhook import schedule_github_webhook

    async def blocking(internal_event: str, payload: dict, delivery_id: str | None = None) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(ingress, "route_leg", blocking)
    payload = {"action": "completed", "repository": {"full_name": "o/r"},
               "check_suite": {"head_sha": "abc", "conclusion": "success"}}
    assert schedule_github_webhook("check_suite", payload, delivery_id="drain-d1")
    await asyncio.sleep(0)
    dispatches = _tracked("github_webhook:dispatch:drain-d1")
    assert len(dispatches) == 1, f"webhook dispatches the keeper tracks on this loop: {dispatches}"
    (dispatch,) = dispatches
    await drain()
    assert dispatch.cancelled(), "the webhook dispatch survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_observed_and_the_rearmed_head_check(isolated_db, drained, monkeypatch) -> None:
    """A head's delayed read is started two ways: by a delivery, and again at backend start."""
    from events.connectors import github_head_checks as checks
    from events.connectors import github_head_pending as pending

    sleeping: asyncio.Queue[float] = asyncio.Queue()

    async def parked(delay: float) -> None:
        sleeping.put_nowait(delay)
        await asyncio.Event().wait()

    aggregator = checks.HeadCheckAggregator(lambda *_a, **_kw: None, checks.IntakeSink(), sleep=parked)
    monkeypatch.setattr(checks, "_default", aggregator)
    monkeypatch.setattr(pending, "_lock", asyncio.Lock())
    monkeypatch.setenv("CORSIA_TEST_MODE", "0")
    monkeypatch.setenv(checks.ENABLE_ENV, "1")

    payload = {"repository": {"full_name": "o/r"}, "check_suite": {"head_sha": "abc"}}
    checks.observe_admitted_check_suite(payload, {"number": 7})
    await asyncio.wait_for(sleeping.get(), _HANG_GUARD_SECONDS)
    await pending.remember("o/r", "def", None, None)
    assert await checks.rearm_pending_heads() == 2  # "abc" is already waiting; only "def" starts
    await asyncio.wait_for(sleeping.get(), _HANG_GUARD_SECONDS)

    observed = _tracked("github_head_checks:settle_head:o/r:abc")
    assert len(observed) == 1, f"observed head checks the keeper tracks on this loop: {observed}"
    rearmed = _tracked("github_head_checks:settle_head:o/r:def")
    assert len(rearmed) == 1, f"re-armed head checks the keeper tracks on this loop: {rearmed}"
    await drain()
    assert observed[0].cancelled(), "the observed head check survived the drain"
    assert rearmed[0].cancelled(), "the re-armed head check survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["head_check", "pr_facts"])
async def test_drain_joins_a_github_read_its_cancelled_caller_leaves_running(drained, monkeypatch, caller) -> None:
    """A GitHub read in flight outlives its cancelled caller; the drain joins it and the sent request is counted."""
    import threading

    from events.connectors import github_head_checks as checks
    from events.connectors import github_pr_facts as pr_facts
    from events.connectors import github_repo_activity as poller
    from infra.background_tasks import track_background_task

    saved: list[tuple[str, list[str]]] = []
    sent, release = threading.Event(), threading.Event()
    monkeypatch.setattr(poller, "_locks", {})
    monkeypatch.setattr(poller, "_repo_state", lambda _repo: {"reads": []})
    monkeypatch.setattr(poller, "_save_state", lambda repo, state: saved.append((repo, list(state["reads"]))))

    def in_flight(*_args, **_kwargs) -> None:  # the real read's worker thread, still waiting on GitHub
        sent.set()
        release.wait(_HANG_GUARD_SECONDS)
        raise poller.feed.FeedError("unavailable", "released after the test")

    async def instant(_delay: float) -> None:
        return None

    monkeypatch.setattr(poller.feed, "gh_get", in_flight)
    if caller == "head_check":  # the tracked head check, re-armed so it skips the restart record
        checks.HeadCheckAggregator(lambda *_a, **_kw: None, checks.IntakeSink(), sleep=instant).rearm(
            {"repo": "o/r", "head_sha": "abc"})
    else:  # a live PR-facts read, as a tracked webhook dispatch makes it
        track_background_task(asyncio.create_task(pr_facts._read(None, "o/r", "repos/o/r/pulls/7")))
    try:
        assert await asyncio.wait_for(asyncio.to_thread(sent.wait, _HANG_GUARD_SECONDS), _HANG_GUARD_SECONDS)
        reads = _tracked("github_repo_activity:gated_read:o/r")
        await drain()
    finally:
        release.set()
    assert len(saved) == 1, f"the read's budget writes when the drain returned: {saved}"
    (repo, counted), = saved
    assert repo == "o/r" and len(counted) == 1, f"the sent request is not counted in the saved budget: {counted}"
    assert len(reads) == 1, f"GitHub reads the keeper tracked on this loop: {reads}"
    assert reads[0].cancelled(), "the GitHub read survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_the_account_polls_a_cancelled_cycle_leaves_running(drained, monkeypatch) -> None:
    """Cancelling a cycle reaches only the poll it is awaiting; the drain ends the others."""
    from events.connectors import mail_poller as poller

    accounts = ("first", "second", "third")
    monkeypatch.delenv("CORSIA_TEST_MODE", raising=False)
    monkeypatch.delenv(poller.DISABLE_ENV, raising=False)
    for name in ("_accounts", "_inflight", "_due"):
        monkeypatch.setattr(poller, name, {})
    monkeypatch.setattr(poller, "_status", poller._fresh_status())
    monkeypatch.setattr(poller, "_account_states", lambda: {account: "connected" for account in accounts})
    started: asyncio.Queue[str] = asyncio.Queue()

    async def blocking(account_id: str) -> None:
        started.put_nowait(account_id)
        await asyncio.Event().wait()

    monkeypatch.setattr(poller, "poll_once", blocking)
    cycle = asyncio.create_task(poller.run_cycle())
    for _ in accounts:
        await asyncio.wait_for(started.get(), _HANG_GUARD_SECONDS)
    polls = _tracked("mail_poller:poll_account")
    assert len(polls) == 3, f"account polls the keeper tracks on this loop: {polls}"
    awaited = poller._inflight["first"]
    siblings = [poll for poll in polls if poll is not awaited]

    cycle.cancel()
    await asyncio.gather(cycle, return_exceptions=True)
    assert cycle.cancelled() and awaited.cancelled()
    assert len(siblings) == 2 and not any(poll.done() for poll in siblings)

    await drain()
    assert all(poll.cancelled() for poll in siblings), "a sibling account poll survived the drain"
    assert remaining() == 0


@pytest.mark.asyncio
async def test_drain_cancels_a_mail_host_check(conductor, servers, drained, monkeypatch) -> None:
    from connections.mailhost import check

    account_id = add_account(servers(), conductor)["account_id"]

    async def blocking(account_id: str, endpoints: object, token: str) -> str:
        await asyncio.Event().wait()
        return ""

    monkeypatch.setattr(check, "run_check", blocking)
    assert await check.start_check(account_id)
    await asyncio.sleep(0)
    checks = _tracked("mailhost.check:run_check")
    assert len(checks) == 1, f"mail-host checks the keeper tracks on this loop: {checks}"
    (running,) = checks
    await drain()
    assert running.cancelled(), "the mail-host check survived the drain"
    assert remaining() == 0
