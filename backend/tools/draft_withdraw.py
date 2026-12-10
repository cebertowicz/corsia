"""``draft_withdraw``: the conversation that saved an unsent draft takes it back.

A draft is a workspace document plus its ``action_drafts`` record; the person sees
an open draft as a "Send:" ask in Activity. When the agent no longer wants it sent
it withdraws the draft: the record moves ``open`` -> ``discarded`` with
``discarded_by='agent'``, so it leaves the person's list as the agent's withdrawal
and never as their "Don't send". The file stays where it is as a record, and
nothing is said to the person: the only visible change is the row leaving Activity
(the draft's own ``artifacts_changed`` broadcast refreshes that list).

Any draft kind is withdrawn by the same verb, so it lives beside the
provider-neutral draft storage rather than in one provider's tools.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from infra import config
from infra.database import get_db
from infra.db_async import run_in_db
from tools.action_drafts import KINDS, DraftError, withdraw_draft
from tools.base import Tool
from tools.reviewed_drafts import draft_lock

log = logging.getLogger(__name__)

NOT_FOUND = ("Error: There is no draft with that id in this conversation; you can only "
             "withdraw drafts you saved.")
SENDING = "Error: That draft is being sent or its send is unconfirmed, so it can't be withdrawn."
SENT = "Error: That draft was already sent, so it can't be withdrawn."
PERSON_DISCARDED = "Error: The person already chose Don't send on that draft."
ALREADY_WITHDRAWN = "Draft {id} was already withdrawn."
WITHDREW = ("Withdrew draft {id}. It is no longer in the person's list and won't be sent; "
            "the file stays as a record.")
#: The person decided nothing about the draft's review ask, so it is superseded:
#: no verdict and no note. Left open, its row would come back in Activity as a review.
SUPERSEDE_REASON = "the agent withdrew the draft"

#: What each closed state answers as. An open draft is the only one withdrawn.
_CLOSED = {"sending": SENDING, "sent": SENT, "discarded": PERSON_DISCARDED}


class DraftWithdrawTool(Tool):
    self_describing_errors = True

    @property
    def name(self) -> str:
        return "draft_withdraw"

    @property
    def description(self) -> str:
        return (
            "Take back an unsent draft this conversation saved, so the person no longer "
            "sees it as an ask. Nothing is sent and the file stays as a record. A draft "
            "that is sending, already sent, or one the person already declined is not "
            "withdrawn and the reply says why. This is never the person's Don't send."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object", "additionalProperties": False,
            "properties": {
                "draft_id": {"type": "string", "description": "The draft_id the draft tool returned."},
            },
            "required": ["draft_id"],
        }

    async def execute(self, **kwargs: Any) -> str:
        draft_id, thread_id = kwargs.get("draft_id"), kwargs.get("_thread_id")
        if not isinstance(draft_id, str) or not draft_id:
            return "Error: Pass the draft_id the draft tool returned."
        # The same lock the person's Send now holds, so a withdrawal never interleaves
        # with a send of the same draft.
        async with draft_lock(draft_id):
            draft = await run_in_db(_draft_of, draft_id, str(thread_id))
            if draft is None:
                return NOT_FOUND
            if draft["state"] != "open":
                return _closed_answer(draft, draft_id)
            try:
                await run_in_db(withdraw_draft, draft_id, str(thread_id))
            except DraftError:
                # Another writer settled the draft between the read and the conditional
                # UPDATE; answer where it stands now rather than claiming a withdrawal.
                current = await run_in_db(_draft_of, draft_id, str(thread_id))
                return NOT_FOUND if current is None else _closed_answer(current, draft_id)
            await _supersede_review(str(draft["path"]))
        return WITHDREW.format(id=draft_id)


def _draft_of(draft_id: str, thread_id: str) -> dict[str, Any] | None:
    """This conversation's draft record of that id, in any state; None for anyone else's."""
    db = get_db()
    try:
        row = db.execute(
            "SELECT id,path,state,discarded_by FROM action_drafts WHERE id=? AND thread_id=?",
            (draft_id, thread_id),
        ).fetchone()
        return dict(row) if row else None
    finally:
        db.close()


def _closed_answer(draft: dict[str, Any], draft_id: str) -> str:
    """The refusal, or the idempotent success, for a draft that is no longer open."""
    if draft["state"] == "discarded" and draft["discarded_by"] == "agent":
        return ALREADY_WITHDRAWN.format(id=draft_id)
    return _CLOSED.get(str(draft["state"]), NOT_FOUND)


async def _supersede_review(path: str) -> None:
    """Clear any open review ask on the withdrawn draft's document, then drive who it woke."""
    artifact_id = await run_in_db(_artifact_of, path)
    if artifact_id is None:
        return
    woken: list[str] = []
    await run_in_db(_clear_ask, artifact_id, woken)
    if woken:
        from plans.public import drive_threads

        await drive_threads(woken)


def _artifact_of(path: str) -> str | None:
    """The artifact identity of the draft's file, or None when it was never registered."""
    from registry.service import find_file_identity

    try:
        found = find_file_identity(str(config.WORKSPACE / Path(path)))
    except Exception:  # noqa: BLE001 - the withdrawal is stored; a leftover ask is logged, not fatal
        log.exception("draft_withdraw path=%s: the draft's artifact could not be resolved", path)
        return None
    return str(found["id"]) if found else None


def _clear_ask(artifact_id: str, woken: list[str]) -> None:
    """Supersede the ask; 'no open ask' and 'not registered' are both fine."""
    from doceditor.review_bar import AnswerRefused
    from registry.attention import clear_attention

    try:
        clear_attention(artifact_id, outcome="supersede", reason=SUPERSEDE_REASON, drives=woken)
    except AnswerRefused as exc:
        if exc.code != "ask_stale":
            log.warning("draft_withdraw artifact=%s: the review supersede was refused (%s)",
                        artifact_id, exc.code)
    except Exception:  # noqa: BLE001 - the draft is already withdrawn; only the ask is left over
        log.exception("draft_withdraw artifact=%s: superseding the review failed", artifact_id)
