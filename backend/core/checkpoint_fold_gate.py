"""The early gate that keeps a checkpoint fold off an account-limited target (#2477).

It runs before any wait and raises ``CheckpointTargetLimited``, which each caller turns into
a refusal or a skip. ``admit_fork`` refuses a limited account again at the claim, for every fork kind.
"""

from __future__ import annotations

from core.checkpoint_types import CheckpointProviderForkRequest
from core.checkpoint_types import CheckpointRecord
from core.checkpoint_types import CheckpointTargetLimited
from infra.db_async import run_in_db


async def refuse_limited_target(provider_request: CheckpointProviderForkRequest) -> None:
    """Read the verdict for the request's own target, never the thread's bound model.

    A DB read only: it creates no row, arms nothing, and sits before any wait,
    so Stop never passes through it. A bound request is checked on the account
    it will launch on; an unbound one on the thread's chosen account, which is
    the account ``admit_fork`` claims for it.
    """
    from infra.held_admission import limited_admission

    account_id = (
        provider_request.vendor_account_id if provider_request.vendor_account_bound else None
    )
    held = await run_in_db(
        limited_admission, provider_request.thread_id,
        provider_request.target.catalog_id, account_id=account_id,
    )
    if held is not None:
        raise CheckpointTargetLimited(held)


async def failed_fold_hold(record: CheckpointRecord):
    """The usage-limit hold on a failed fold's writer, read from the stored verdict only.

    The same predicate as the fold gate (``limited_admission`` on the thread's
    chosen account), so a fold that failed on a limit holds only once that
    limit is recorded; an unrecorded one finds nothing and fails visibly.
    """
    if record.status != "failed":
        return None
    from infra.held_admission import limited_admission

    return await run_in_db(limited_admission, record.thread_id, record.writer_model)
