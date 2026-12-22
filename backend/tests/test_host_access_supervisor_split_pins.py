"""Pin host-access reviewer approval and owner arming ahead of a module split."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.test_host_access_authority_capsule import (  # noqa: F401
    _action_review,
    _activate,
    _clear_process_private_owners,
    _configure_reviews,
    _descriptor,
    _seed_thread,
)


async def _reviewed(monkeypatch, supervisor, thread_id: str = "root") -> dict:
    _configure_reviews(monkeypatch, supervisor)
    return await supervisor.request_reviewed_lease(
        thread_id,
        purpose=f"Inspect host state from {thread_id}",
        plan=["Read process state"],
        duration_seconds=60,
    )


# --- approve_and_activate: reviewer-approval guard -------------------------


def _automatic_activating(reviewed: dict, **overrides) -> dict:
    current = {
        **reviewed,
        "state": "activating",
        "user_decision": None,
        "application_review_result": {"approval_mode": "automatic"},
    }
    current.update(overrides)
    return current


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "call_overrides"),
    [
        ({"state": "awaiting_user"}, {}),
        ({"user_id": "someone-else"}, {}),
        ({}, {"expected_revision_offset": 1}),
        ({}, {"application_hash": "b" * 64}),
        ({"user_decision": "approve"}, {}),
        ({"application_review_result": None}, {}),
        ({"application_review_result": "automatic"}, {}),
        ({"application_review_result": {"approval_mode": "manual"}}, {}),
        ({"application_review_result": {}}, {}),
    ],
    ids=[
        "state-not-activating",
        "other-user",
        "stale-revision",
        "other-application-hash",
        "user-decision-recorded",
        "no-review-result",
        "review-result-not-a-mapping",
        "manual-approval-mode",
        "missing-approval-mode",
    ],
)
async def test_reviewer_approval_is_refused_unless_automatic_and_current(
    isolated_db,
    monkeypatch,
    overrides,
    call_overrides,
):
    from host_access import supervisor
    from infra.host_access_lease_types import LeaseConflictError

    _seed_thread("root")
    reviewed = await _reviewed(monkeypatch, supervisor)
    current = _automatic_activating(reviewed, **overrides)

    async def stored(_lease_id):
        return current

    monkeypatch.setattr(supervisor, "_current", stored)
    revision = reviewed["revision"] + call_overrides.get("expected_revision_offset", 0)

    with pytest.raises(
        LeaseConflictError,
        match="^automatic reviewer approval is not current$",
    ):
        await supervisor.approve_and_activate(
            reviewed["id"],
            user_id="steve",
            expected_revision=revision,
            application_hash=call_overrides.get(
                "application_hash", reviewed["application_hash"]
            ),
            reviewer_approved=True,
        )

    assert supervisor.host_access_supervisor_count() == 0


@pytest.mark.asyncio
async def test_reviewer_approval_of_a_lease_awaiting_the_user_never_activates(
    isolated_db,
    monkeypatch,
):
    from host_access import supervisor
    from infra.host_access_lease_types import LeaseConflictError
    from infra.host_access_leases import get_lease

    _seed_thread("root")
    reviewed = await _reviewed(monkeypatch, supervisor)
    assert reviewed["state"] == "awaiting_user"

    with pytest.raises(
        LeaseConflictError,
        match="^automatic reviewer approval is not current$",
    ):
        await supervisor.approve_and_activate(
            reviewed["id"],
            user_id="steve",
            expected_revision=reviewed["revision"],
            application_hash=reviewed["application_hash"],
            reviewer_approved=True,
        )

    assert get_lease(reviewed["id"])["state"] == "awaiting_user"
    assert supervisor.host_access_supervisor_count() == 0


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@pytest.mark.asyncio
# --- _arm_owner: re-arming with different authority ------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revision", "expires_at"])
async def test_rearming_an_armed_owner_with_different_authority_is_refused(
    isolated_db,
    monkeypatch,
    change,
):
    from host_access import supervisor

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    owner = supervisor._owners[active["id"]]
    revision = owner.active_revision
    expires_at = owner.expires_at
    deadline = owner.monotonic_deadline
    if change == "revision":
        different = {**active, "revision": active["revision"] + 1}
    else:
        later = _parse(active["expires_at"]) + timedelta(hours=1)
        different = {**active, "expires_at": later.isoformat()}

    with pytest.raises(
        supervisor.HostAccessSupervisorError,
        match="^host-access owner is already armed with different authority$",
    ):
        supervisor._arm_owner(owner, different)

    assert owner.active_revision == revision
    assert owner.expires_at == expires_at
    assert owner.monotonic_deadline == deadline
