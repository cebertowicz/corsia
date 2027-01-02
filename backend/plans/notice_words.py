"""Whose words a plan notice leaves out, and the rule that says so."""

from __future__ import annotations

from collections.abc import Iterable
import logging

from infra.local_only import send_needs_hold
from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from plans.withheld_projection import withheld_projects
from prompts.plan_local_only_chat import DELETED_CHAT

logger = logging.getLogger(__name__)


def notice_words(db, *, recipient: str, owners: Iterable[str | None]) -> dict[str, str]:
    """Each of these owners whose own words a plan notice to ``recipient`` leaves out, and the rule that says so.

    Only ``WITHHELD_LOCAL_ONLY`` is also the text to send; for the others see ``prompts.plan_local_only_chat``.

    A notice is a message nobody typed, so a chat marked Local only is held to the rule of one it sends
    (``send_needs_hold``), and a rule that can't be read withholds its words. No reader gets a deleted chat's:
    its mark is gone, and its plan's link to a project can be wrong for a worker. Plan reads don't ask this.
    """
    asked = sorted({owner for owner in owners if owner and owner != recipient})
    if not asked:
        return {}
    withheld = withheld_projects(recipient, db=db)
    found = {str(row["id"]): dict(row) for row in db.execute(
        f"""SELECT id,project_id,local_only,model,pending_model,switch_status FROM threads
            WHERE id IN ({",".join("?" for _ in asked)},?)""", (*asked, recipient))}
    words = {owner: WITHHELD_LOCAL_ONLY if owner in found else DELETED_CHAT
             for owner in asked if owner not in found or found[owner]["project_id"] in withheld}
    # A chat Local only through its project alone has the project's rule, asked above.
    marked = [owner for owner in asked if owner not in words and found[owner]["local_only"]]
    if marked:
        try:  # One answer holds for them all: once a chat is marked, only the reader's model decides.
            if not send_needs_hold(found[marked[0]], found[recipient], db=db, emit_hold_event=False):
                return words
        except Exception:
            logger.exception("The Local only rule for a plan notice from %s to %s could not be read;"
                             " its words were withheld", ", ".join(marked), recipient)
    return words | dict.fromkeys(marked, WITHHELD_LOCAL_ONLY_CHAT)
