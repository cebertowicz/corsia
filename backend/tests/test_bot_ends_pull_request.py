"""A pull request a bot merges or closes reaches its owner like a person's does.

A merge queue or a stale bot ends the pull request an agent is waiting on. What a
bot writes there (a comment, a push) still wakes nobody, and neither does anything
an account listed in ``event_routing.self_authors`` does, its merges included.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from loguru import logger

from events import dead_letter
from events.connectors.github_admission import admit_github_delivery_async
from events.identity import pr_external_id
from events.router import RouteOutcome
from infra import drain
from infra.settings import set_setting
from tests.event_routing_helpers import pr_payload, register_pr, route
from tests.test_event_rules_2a import (  # noqa: F401 (fixtures)
    MERGED, P, REPO, _agent, _comment, _decisions, _no_analytics, _project, _rows, _tool, _wakes,
    _watch, resolved, sent,
)

CLOSED = "webhook.github.pr_closed"
QUEUE = {"login": "github-merge-queue[bot]", "type": "Bot"}


def _ended(number: int, *, merged: bool, sender: dict = QUEUE) -> dict:
    payload = pr_payload(REPO, number, action="closed")
    payload["pull_request"]["merged"] = merged
    payload["pull_request"]["user"] = {"login": "alice", "type": "User"}
    payload["sender"] = dict(sender)
    return payload


async def _receive(event_type: str, payload: dict, delivery_id: str) -> str:
    """One GitHub delivery through the real intake; returns once its routing has settled."""
    outcome = await admit_github_delivery_async(event_type, payload, delivery_id)
    for _attempt in range(500):
        if drain._active_work_counts()["turnAdmissions"] == 0:
            return outcome.content["status"]
        await asyncio.sleep(0.01)
    raise AssertionError("the delivery's routing never settled")


@pytest.fixture
def errors():
    records: list[dict] = []
    sink = logger.add(lambda message: records.append(message.record), level="ERROR")
    yield records
    logger.remove(sink)


@pytest.mark.asyncio
@pytest.mark.parametrize("merged", [True, False], ids=["merged", "closed"])
async def test_a_bots_end_reaches_the_owner_once_however_often_it_is_delivered(
        isolated_db, sent, merged):
    _project(P)
    _agent("owner")
    register_pr(REPO, 7, "owner")
    delivery = str(uuid.uuid4())

    assert await _receive("pull_request", _ended(7, merged=merged), delivery) == "ok"
    assert [thread for thread, _ in sent] == ["owner"]

    assert await _receive("pull_request", _ended(7, merged=merged), delivery) == "duplicate"
    assert [thread for thread, _ in sent] == ["owner"]


@pytest.mark.asyncio
async def test_a_bots_merge_ends_the_watch_waiting_on_it(isolated_db, sent):
    _project(P)
    _agent("owner")
    register_pr(REPO, 7, "owner")
    _node, watch = _watch("owner", pr_external_id(REPO, 7), MERGED)

    await _receive("pull_request", _ended(7, merged=True), str(uuid.uuid4()))

    [row] = _rows("SELECT status FROM expected_event_watches WHERE id=?", watch)
    assert row["status"] != "armed"


@pytest.mark.asyncio
async def test_a_bots_comment_on_the_pull_request_still_wakes_nobody(isolated_db, sent):
    _project(P)
    _agent("owner")
    register_pr(REPO, 7, "owner")
    comment = _comment(7)
    comment["comment"]["user"] = comment["sender"] = dict(QUEUE)

    assert await _receive("issue_comment", comment, str(uuid.uuid4())) == "ok"

    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", [
    {"login": "our-automation", "type": "User"}, {"login": "our-app[bot]", "type": "Bot"},
], ids=["user-account", "bot-account"])
async def test_an_end_by_an_account_of_our_own_stays_dropped(isolated_db, sent, sender):
    set_setting("event_routing", {"self_authors": ["our-automation", "our-app[bot]"]})
    _project(P)
    _agent("owner")
    register_pr(REPO, 7, "owner")

    result = await route(MERGED, _ended(7, merged=True, sender=sender))

    assert result.outcome == RouteOutcome.SUPPRESSED
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("event", "merged"), [(MERGED, True), (CLOSED, False)])
async def test_a_bots_end_nobody_owns_is_parked_without_an_error(
        isolated_db, sent, errors, event, merged):
    result = await route(event, _ended(8, merged=merged))

    assert (result.outcome, result.reason) == (RouteOutcome.PARKED, "bot_end_unowned")
    assert [row["reason"] for row in dead_letter.list_parked()] == ["bot_end_unowned"]
    assert errors == []


@pytest.mark.asyncio
async def test_a_persons_end_nobody_owns_is_still_an_error(isolated_db, sent, errors):
    result = await route(MERGED, _ended(8, merged=True, sender={"login": "alice", "type": "User"}))

    assert result.outcome == RouteOutcome.DEAD_LETTERED
    assert [row["reason"] for row in dead_letter.list_parked()] == ["no_owner"]
    assert any(record["name"] == "events.dead_letter" for record in errors)


@pytest.mark.asyncio
async def test_a_rule_on_merges_sees_a_bots_merge(isolated_db, sent):
    _project(P)
    _agent("owner")
    _agent("watcher")
    register_pr(REPO, 7, "owner")
    rule = await _tool("watcher", operation="create", connector="github", event_type="pr.merged")

    await route(MERGED, _ended(7, merged=True))

    assert len(_wakes("watcher")) == 1
    assert [decision["outcome"] for decision in _decisions(rule_id=rule["id"])] == ["woke"]
