"""Answers to the person's comments on tasks and decisions: announcing them, the unread count, and marking them read.

An item is named by its Activity key, which is also what its comments are indexed under
(``chat_comment_ids.is_item_key``).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from infra.auth import owns_thread
from infra.chat_comment_answers import UNREAD_FROM, UNREAD_WHERE
from infra.chat_comment_ids import ITEM_PREFIXES, item_target_sql


@dataclass(slots=True)
class ItemReplies:
    """One item's unread answers; ``latest_*`` name the newest."""

    thread_id: str
    unread: int
    latest_answer_id: str
    latest_at: str


def unread_sql() -> str:
    """Every unread answer on an item, newest first. Binds the person's id twice.

    It finds the comments made on items through ``idx_chat_comments_target``, which starts with the chat:
    it steps through every chat that holds any chat comment, anyone's, and looks up the two ranges its
    item keys fall in. So its cost follows the number of commented chats plus the comments on items,
    never all answers or all chats, and those steps are taken even when no comment is on an item.
    ``CROSS JOIN`` keeps those comments outermost: with no ANALYZE the planner otherwise starts from every
    chat the person has, once for each comment.
    """
    ranges = ",".join(f"('{prefix}','{prefix[:-1]};')" for prefix in ITEM_PREFIXES)  # ';' follows ':'
    return f"""WITH RECURSIVE commented(thread_id) AS (
      SELECT MIN(thread_id) FROM chat_comments
      UNION ALL
      SELECT (SELECT MIN(n.thread_id) FROM chat_comments n WHERE n.thread_id>commented.thread_id)
        FROM commented WHERE commented.thread_id IS NOT NULL
    ), keys(low, high) AS (VALUES {ranges}
    ), on_items AS MATERIALIZED (
      SELECT i.thread_id,i.user_message_id,i.cid FROM commented CROSS JOIN keys
       CROSS JOIN chat_comments i INDEXED BY idx_chat_comments_target
          ON i.thread_id=commented.thread_id AND i.target_message_id>=keys.low AND i.target_message_id<keys.high
    )
    SELECT c.target_message_id,a.thread_id,a.assistant_message_id,a.answered_at
      FROM on_items here CROSS JOIN {UNREAD_FROM.removeprefix("FROM ")}
     WHERE a.thread_id=here.thread_id AND a.user_message_id=here.user_message_id AND a.cid=here.cid
       AND {UNREAD_WHERE}
     ORDER BY a.answered_at DESC,a.assistant_message_id DESC"""


def announce_answers(db: sqlite3.Connection, thread_id: str, message_id: str) -> None:
    """Name the items this saved step answered to their owner, once it has committed.

    It goes to every page the person has open: Activity lists items without following their agents' chats.
    It runs in the write that saves the step, so it reads this step's answers and nothing else: CROSS JOIN keeps
    the chat's comments from going first, and ``+`` keeps the planner off the index of every answer in the chat.
    """
    rows = db.execute(
        "SELECT DISTINCT c.target_message_id,t.user_id FROM chat_comment_answers a "
        "CROSS JOIN chat_comments c ON c.thread_id=a.thread_id AND c.user_message_id=a.user_message_id AND c.cid=a.cid "
        "CROSS JOIN threads t ON t.id=a.thread_id "
        f"WHERE a.assistant_message_id=? AND +a.thread_id=? AND {item_target_sql('c.target_message_id')} ORDER BY 1",
        (message_id, thread_id),
    ).fetchall()
    if not rows:
        return
    from infra import state, write_effects
    from infra.send_broadcast import comment_targets_changed

    user_id, notice = str(rows[0][1]), comment_targets_changed(thread_id, [], [str(row[0]) for row in rows])
    write_effects.after_commit(db, lambda: state.broadcast_to_user(user_id, notice))


def unread_replies(db: sqlite3.Connection, user_id: str) -> dict[str, ItemReplies]:
    """The person's unread answers by item, listed in Activity or not."""
    found: dict[str, ItemReplies] = {}
    for item, thread_id, answer_id, answered_at in db.execute(unread_sql(), (user_id, user_id)):
        if item in found:
            found[item].unread += 1
        else:
            found[item] = ItemReplies(str(thread_id), 1, str(answer_id), str(answered_at))
    return found


def shown_through(db: sqlite3.Connection, user_id: str, thread_id: str, item: str, answer_id: str) -> str:
    """When the newest answer the person was shown on their item came; LookupError when it isn't theirs."""
    row = db.execute(
        "SELECT a.answered_at FROM chat_comment_answers a "
        "JOIN chat_comments c ON c.thread_id=a.thread_id AND c.user_message_id=a.user_message_id AND c.cid=a.cid "
        "WHERE a.assistant_message_id=? AND a.thread_id=? AND c.target_message_id=? LIMIT 1",
        (answer_id, thread_id, item),
    ).fetchone() if owns_thread(thread_id, user_id, db=db) else None
    if row is None:
        raise LookupError("reply not found")
    return str(row[0])


def mark_read(db: sqlite3.Connection, user_id: str, thread_id: str, item: str, through: str) -> None:
    """Mark the item's answers read up to ``through``; one that came later stays unread."""
    db.execute(
        "INSERT INTO chat_comment_views(user_id,user_message_id,cid,seen_at) "
        "SELECT ?,c.user_message_id,c.cid,MAX(a.answered_at) FROM chat_comments c "
        "JOIN chat_comment_answers a ON a.thread_id=c.thread_id AND a.user_message_id=c.user_message_id AND a.cid=c.cid "
        "WHERE c.thread_id=? AND c.target_message_id=? AND a.answered_at<=? GROUP BY c.user_message_id,c.cid "
        "ON CONFLICT(user_message_id,cid,user_id) DO UPDATE SET seen_at=MAX(seen_at,excluded.seen_at)",
        (user_id, thread_id, item, through),
    )
