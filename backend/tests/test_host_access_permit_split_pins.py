"""Pin host-access action permits, lineage and permit lifetime ahead of a module split."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
import time

import pytest

from tests.test_host_access_authority_capsule import (  # noqa: F401
    _action_review,
    _activate,
    _clear_process_private_owners,
    _configure_reviews,
    _descriptor,
    _seed_thread,
)

HASH_A = "a" * 64


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


async def _allow_action(
    monkeypatch,
    supervisor,
    active: dict,
    *,
    thread_id: str = "root",
    tool_name: str = "bash",
    action_hash: str = HASH_A,
) -> str:
    async def review_action(_target, _application, _action):
        return _action_review("allow")

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)
    result = await supervisor.review_host_action(
        active["id"],
        thread_id=thread_id,
        tool_name=tool_name,
        action_hash=action_hash,
        redacted_descriptor=_descriptor(),
    )
    return result["review"]["permit_id"]


def _consume_kwargs(active: dict, **overrides) -> dict:
    kwargs = {
        "lease_id": active["id"],
        "thread_id": "root",
        "expected_revision": active["revision"],
        "application_hash": active["application_hash"],
        "tool_name": "bash",
        "action_hash": HASH_A,
    }
    kwargs.update(overrides)
    return kwargs


# --- consume_host_action_permit: binding -----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"thread_id": "other-thread"}, "host-access action permit is unavailable"),
        ({"expected_revision": "bump"}, "host-access action permit is unavailable"),
        ({"tool_name": "write"}, "host-access action permit is unavailable"),
        ({"action_hash": "c" * 64}, "host-access action permit is unavailable"),
        ({"application_hash": "b" * 64}, "host-access supervisor is unavailable"),
    ],
    ids=[
        "other-thread",
        "other-revision",
        "other-tool",
        "other-action-hash",
        "other-application-hash",
    ],
)
async def test_permit_is_refused_when_any_bound_field_differs_and_stays_usable(
    isolated_db,
    monkeypatch,
    overrides,
    message,
):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    permit_id = await _allow_action(monkeypatch, supervisor, active)
    if overrides.get("expected_revision") == "bump":
        overrides = {"expected_revision": active["revision"] + 1}

    with pytest.raises(supervisor.HostAccessSupervisorError) as refused:
        await supervisor.consume_host_action_permit(
            permit_id, **_consume_kwargs(active, **overrides)
        )

    assert str(refused.value) == message
    assert permit_id in supervisor._owners[active["id"]].permits
    await supervisor.consume_host_action_permit(permit_id, **_consume_kwargs(active))
    assert permit_id not in supervisor._owners[active["id"]].permits


@pytest.mark.asyncio
async def test_permit_past_its_deadline_is_refused(isolated_db, monkeypatch):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    permit_id = await _allow_action(monkeypatch, supervisor, active)
    owner = supervisor._owners[active["id"]]
    owner.permits[permit_id] = dataclasses.replace(
        owner.permits[permit_id], monotonic_deadline=time.monotonic() - 1
    )

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="^host-access action permit is unavailable$",
    ):
        await supervisor.consume_host_action_permit(
            permit_id, **_consume_kwargs(active)
        )


@pytest.mark.asyncio
async def test_unknown_permit_id_is_refused(isolated_db, monkeypatch):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="^host-access action permit is unavailable$",
    ):
        await supervisor.consume_host_action_permit(
            "no-such-permit", **_consume_kwargs(active)
        )


@pytest.mark.asyncio
async def test_permit_for_a_lease_without_an_owner_is_refused(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    permit_id = await _allow_action(monkeypatch, supervisor, active)

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="^host-access supervisor is unavailable$",
    ):
        await supervisor.consume_host_action_permit(
            permit_id, **_consume_kwargs(active, lease_id="other-lease")
        )


# --- review_host_action: lineage and permit TTL ----------------------------


@pytest.mark.asyncio
async def test_thread_outside_the_lease_lineage_is_refused_before_review(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.database import get_db

    _seed_thread("root")
    _seed_thread("stranger")
    active = await _activate(monkeypatch, supervisor, "root")
    reviewer_called = False

    async def unexpected(*_args, **_kwargs):
        nonlocal reviewer_called
        reviewer_called = True
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", unexpected)

    with pytest.raises(supervisor.HostAccessSupervisorError) as refused:
        await supervisor.review_host_action(
            active["id"],
            thread_id="stranger",
            tool_name="bash",
            action_hash=HASH_A,
            redacted_descriptor=_descriptor(),
        )

    assert "identity is stale" in str(refused.value)
    assert reviewer_called is False
    db = get_db()
    rows = db.execute(
        "SELECT COUNT(*) FROM host_access_action_reviews WHERE lease_id=?",
        (active["id"],),
    ).fetchone()[0]
    db.close()
    assert rows == 0


@pytest.mark.asyncio
async def test_descendant_thread_in_the_lease_lineage_is_reviewed(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor

    _seed_thread("root")
    _seed_thread("child", spawned_by="root")
    active = await _activate(monkeypatch, supervisor, "root")
    seen: dict = {}

    async def review_action(_target, _application, action):
        seen.update(action)
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)
    result = await supervisor.review_host_action(
        active["id"],
        thread_id="child",
        tool_name="bash",
        action_hash=HASH_A,
        redacted_descriptor=_descriptor(),
    )

    assert seen["lineage"] == ["root", "child"]
    assert result["review"]["verdict"] == "allow"


def _assert_lease_ended(supervisor, active: dict) -> None:
    from infra.host_access_leases import get_lease

    ended = get_lease(active["id"])
    assert ended["state"] == "blocked"
    assert ended["terminal_reason"] == "action_reviewer_failure"
    assert active["id"] not in supervisor._owners


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [{"version": 2}, {"tool": "read_file"}],
    ids=["other-version", "bound-to-another-tool"],
)
async def test_descriptor_with_an_invalid_binding_ends_the_lease_before_review(
    isolated_db,
    monkeypatch,
    changed,
):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    reviews: list[dict] = []

    async def review_action(_target, _application, action):
        reviews.append(action)
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="action descriptor binding is invalid",
    ):
        await supervisor.review_host_action(
            active["id"],
            thread_id="root",
            tool_name="bash",
            action_hash=HASH_A,
            redacted_descriptor={**_descriptor(), **changed},
        )

    assert reviews == []
    _assert_lease_ended(supervisor, active)
    assert await supervisor.resolve_active_host_access_lease("root") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("moment", "message", "reviewed"),
    [
        ("before-review", "supervisor identity is stale", False),
        ("while-resolving-the-reviewer", "supervisor identity is stale", False),
        ("while-the-reviewer-answers", "reviewer identity is stale", True),
        ("while-recording-the-review", "changed before permit handoff", True),
        ("while-rereading-the-policy", "changed before permit handoff", True),
    ],
)
async def test_lineage_change_around_a_review_ends_the_lease(
    isolated_db,
    monkeypatch,
    moment,
    message,
    reviewed,
):
    from host_access import supervisor

    _seed_thread("root")
    _seed_thread("child", spawned_by="root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]
    resolve = supervisor.reviewer_target.resolve_reviewer_target
    record = supervisor.record_action_review
    policy_is_current = supervisor._repo_policy_is_current
    recorded: list[dict] = []
    reviews: list[dict] = []

    def reach(current: str) -> None:
        if current == moment:
            owner.lineages.pop("child", None)

    async def resolve_target(*args, **kwargs):
        reach("while-resolving-the-reviewer")
        return await resolve(*args, **kwargs)

    async def review_action(_target, _application, action):
        reviews.append(action)
        reach("while-the-reviewer-answers")
        return _action_review()

    def record_review(*args, **kwargs):
        row = record(*args, **kwargs)
        recorded.append(row)
        reach("while-recording-the-review")
        return row

    async def reread_policy(application):
        if recorded:
            reach("while-rereading-the-policy")
        return await policy_is_current(application)

    monkeypatch.setattr(
        supervisor.reviewer_target, "resolve_reviewer_target", resolve_target
    )
    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)
    monkeypatch.setattr(supervisor, "record_action_review", record_review)
    monkeypatch.setattr(supervisor, "_repo_policy_is_current", reread_policy)
    reach("before-review")

    with pytest.raises(supervisor.HostAccessSupervisorError, match=message):
        await supervisor.review_host_action(
            active["id"],
            thread_id="child",
            tool_name="bash",
            action_hash=HASH_A,
            redacted_descriptor=_descriptor(),
        )

    assert bool(reviews) is reviewed
    assert owner.permits == {}
    _assert_lease_ended(supervisor, active)
    assert await supervisor.resolve_active_host_access_lease("root") is None


@pytest.mark.asyncio
async def test_owner_replaced_while_the_reviewer_answers_ends_the_lease(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.host_access_leases import get_lease

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]

    async def review_action(_target, _application, _action):
        supervisor._owners[active["id"]] = dataclasses.replace(owner)
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="reviewer identity is stale",
    ):
        await supervisor.review_host_action(
            active["id"],
            thread_id="root",
            tool_name="bash",
            action_hash=HASH_A,
            redacted_descriptor=_descriptor(),
        )
    await owner.task

    assert get_lease(active["id"])["state"] == "blocked"
    assert active["id"] not in supervisor._owners
    assert await supervisor.resolve_active_host_access_lease("root") is None


@pytest.mark.asyncio
async def test_owner_replaced_while_rereading_the_policy_ends_the_lease(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.host_access_leases import get_lease

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]
    record = supervisor.record_action_review
    policy_is_current = supervisor._repo_policy_is_current
    recorded: list[dict] = []

    async def review_action(_target, _application, _action):
        return _action_review()

    def record_review(*args, **kwargs):
        recorded.append(record(*args, **kwargs))
        return recorded[-1]

    async def reread_policy(application):
        if recorded:
            supervisor._owners[active["id"]] = dataclasses.replace(owner)
        return await policy_is_current(application)

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)
    monkeypatch.setattr(supervisor, "record_action_review", record_review)
    monkeypatch.setattr(supervisor, "_repo_policy_is_current", reread_policy)

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="changed before permit handoff",
    ):
        await supervisor.review_host_action(
            active["id"],
            thread_id="root",
            tool_name="bash",
            action_hash=HASH_A,
            redacted_descriptor=_descriptor(),
        )
    await owner.task

    assert len(recorded) == 1
    assert owner.permits == {}
    assert get_lease(active["id"])["state"] == "blocked"
    assert active["id"] not in supervisor._owners
    assert await supervisor.resolve_active_host_access_lease("root") is None


@pytest.mark.asyncio
async def test_allow_permit_lasts_the_ttl_when_the_lease_outlives_it(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.host_access_lease_types import ACTION_PERMIT_TTL_SECONDS

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]
    assert owner.monotonic_deadline - time.monotonic() > ACTION_PERMIT_TTL_SECONDS + 5

    mono_before = time.monotonic()
    wall_before = datetime.now(timezone.utc)
    permit_id = await _allow_action(monkeypatch, supervisor, active)
    mono_after = time.monotonic()
    wall_after = datetime.now(timezone.utc)

    deadline = owner.permits[permit_id].monotonic_deadline
    assert (
        mono_before + ACTION_PERMIT_TTL_SECONDS
        <= deadline
        <= mono_after + ACTION_PERMIT_TTL_SECONDS
    )
    from infra.database import get_db

    db = get_db()
    row = db.execute(
        "SELECT permit_expires_at FROM host_access_action_reviews "
        "WHERE permit_id=?",
        (permit_id,),
    ).fetchone()
    db.close()
    expires = _parse(row[0])
    assert (
        wall_before + timedelta(seconds=ACTION_PERMIT_TTL_SECONDS)
        <= expires
        <= wall_after + timedelta(seconds=ACTION_PERMIT_TTL_SECONDS)
    )


@pytest.mark.asyncio
async def test_allow_permit_never_outlives_a_lease_that_ends_sooner_than_the_ttl(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.database import get_db
    from infra.host_access_lease_types import ACTION_PERMIT_TTL_SECONDS

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]
    short = ACTION_PERMIT_TTL_SECONDS / 5
    owner.monotonic_deadline = time.monotonic() + short
    owner.expires_at = datetime.now(timezone.utc) + timedelta(seconds=short)
    lease_deadline = owner.monotonic_deadline
    lease_expiry = owner.expires_at

    permit_id = await _allow_action(monkeypatch, supervisor, active)

    assert owner.permits[permit_id].monotonic_deadline == lease_deadline
    db = get_db()
    row = db.execute(
        "SELECT permit_expires_at FROM host_access_action_reviews "
        "WHERE permit_id=?",
        (permit_id,),
    ).fetchone()
    db.close()
    assert _parse(row[0]) == lease_expiry

