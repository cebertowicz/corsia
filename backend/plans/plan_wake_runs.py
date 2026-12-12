"""Plan wakes that carry a page's news or a side run's progress (doceditor's page breaks, O15, O34).

Part of the one plan-wake writer (``plans.plan_wake``): every new wake here is appended through
``plan_wake.append``, with its identity, recipient checks and projection. The one thing added is
that a side run's progress joins the run's unread wake instead of appending another.
"""

from __future__ import annotations

from plans.plan_wake import append, wake_id

#: At a break, what happened on this thread's pages that it did not hear live (``doceditor.page_breaks``).
PAGE_NEWS = "page_news"
#: What a side run is doing on a page while this thread is on related work (``doceditor.side_run_progress``).
SIDE_RUN_PROGRESS = "side_run_progress"


def append_page_news(db, *, recipient: str, subject_id: str, revision: str, plan_id: str,
                     content: str) -> str | None:
    """The break note for a thread's pages (O34): one ``PAGE_NEWS`` wake, named by its newest row."""
    return append(db, recipient=recipient, kind=PAGE_NEWS, subject_id=subject_id, revision=revision,
                  plan_id=plan_id, content=content)


def append_side_run_progress(db, *, recipient: str, node_id: str, fork_id: str, plan_id: str, extend) -> str | None:
    """A side run's progress for its agent's main run on related work (O15): one unread wake per run."""
    return coalesce(db, recipient=recipient, kind=SIDE_RUN_PROGRESS, subject_id=node_id, run=fork_id,
                    plan_id=plan_id, extend=extend)


# An input no turn has taken yet (``infra.thread_inputs._queued_epoch_prefix``).
_UNREAD = "delivery_state='queued' AND active_turn_id IS NULL"


def coalesce(db, *, recipient: str, kind: str, subject_id: str, run: str, plan_id: str, extend) -> str | None:
    """Add to the one unread wake of ``kind`` about ``subject_id`` for ``run``, or append a new one (O15, O41 (3)).

    ``extend(previous, first)`` returns the wake's text: ``previous`` is the unread wake's text, or None
    for a new wake, which is the run's first when ``first``. The unread wake is changed only while
    it is queued and no turn has claimed it (``_UNREAD``, the FIFO claim's own test: a claim sets
    ``active_turn_id`` and leaves the row queued until it settles), in the caller's write. A turn
    claims input under the same write lock, so the wake is either changed before any turn reads it,
    or already claimed and a new wake carries the rest. The run's wakes are ``wake_id(kind, subject_id, run, n)``, n counting from 1. Kind, chip and
    metadata are those of the first append; only the text changes. Returns the wake's id, or None
    when the recipient cannot take input.
    """
    from plans.withheld_projection import wake_content

    prefix = wake_id(kind, subject_id, run) + ":"
    wakes = db.execute(
        f"SELECT id, content, ({_UNREAD}) AS unread FROM messages WHERE thread_id=? AND id>? AND id<?",
        (recipient, prefix, prefix + "￿"),
    ).fetchall()
    latest = max(wakes, key=lambda row: int(str(row["id"])[len(prefix):]), default=None)
    count = 0 if latest is None else int(str(latest["id"])[len(prefix):])
    if latest is not None and latest["unread"]:
        content = wake_content(extend(str(latest["content"]), False), recipient=recipient,
                               plan_id=plan_id, db=db)
        if db.execute(f"UPDATE messages SET content=? WHERE id=? AND {_UNREAD}",
                      (content, latest["id"])).rowcount == 1:
            return str(latest["id"])
    return append(db, recipient=recipient, kind=kind, subject_id=subject_id, revision=run, about=str(count + 1),
                  plan_id=plan_id, content=extend(None, count == 0))
