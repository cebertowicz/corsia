"""Plan-side callbacks for thread lifecycle transitions, and what an archive ends in other domains."""

from __future__ import annotations


def withdraw_owned_decisions(db, thread_id: str, *, reason: str) -> None:
    """Withdraw decisions owned by a thread that is becoming unavailable."""
    from plans import public

    public.withdraw_for_owner_thread_in_transaction(
        db,
        thread_id,
        reason=reason,
        provenance="lifecycle.thread_archive",
    )
    announce_lifecycle(db, thread_id)


def on_archived(db, thread_id: str) -> None:
    """A thread was archived: withdraw its decisions, and drop its page news and the pages its main
    run holds or a limit left blocked, since an archived thread takes no more turns or breaks: no note
    would read the news and nothing would let go of the claims. Its held Native send goes too."""
    from core.native_last_send import forget_last_send
    from doceditor import page_claims, page_news

    withdraw_owned_decisions(db, thread_id, reason="owner thread archived")
    page_news.drop_for_thread(db, thread_id)
    page_claims.drop_for_thread(db, thread_id)
    forget_last_send(thread_id)


def wake_parent_of_ended_child(db, thread_id: str, *, reason: str) -> None:
    """Tell a delegating parent that its child ended."""
    from plans import public

    public.on_child_thread_ended(db, thread_id, reason=reason)


def announce_lifecycle(db, thread_id: str) -> None:
    """Nudge the thread's plan and its parents after a lifecycle change.

    A parent's row reads the child's ``lifecycle_state`` as a fact, so a state
    change that settles no node (restore, retention archive, purge) is announced
    here rather than by a plan write.
    """
    from plans import public

    public.schedule_thread_after_commit(thread_id, db=db)
