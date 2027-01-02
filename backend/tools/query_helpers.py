"""Helper functions for query tools — shared FTS5 utilities and DB helpers."""

from __future__ import annotations

import json
from array import array
from collections.abc import Iterator
from heapq import merge
from itertools import islice

# Re-exported for the query tools that already import it from here. The
# definition lives with the index definitions in infra so that memory/ can
# use it without importing back up into the tool layer.
from core.reply_context import with_comment_lines
from core.message_display import with_model_switch_actor
from infra.db_fts import comment_words_like_sql, fts5_escape
from infra.project_fence import HistoryFence, thread_refusal
from infra.message_update_schema import not_replaced_sql
from infra.thread_confinement import Reader, hidden_clause, transcript_restriction

__all__ = ["fts5_escape"]


# Each sender class and the one message role it is stored under; _sender_expression tells apart
# the classes that share a role.
_SENDER_ROLES = {
    "human": "user",
    "agent_send": "user",
    "subagent_result": "user",
    "assistant": "assistant",
    "tool": "tool",
    "routed_event": "system",
    "plan_wake": "system",
    "system_digest": "system",
    "system": "system",
}
SENDER_CLASSES = tuple(_SENDER_ROLES)

def _sender_expression() -> str:
    """Return the SQLite expression that names one durable message sender class."""
    valid = "json_valid(m.metadata)"
    return (
        "CASE "
        f"WHEN m.role = 'user' AND {valid} "
        "AND json_extract(m.metadata, '$.sender_kind') = 'agent' "
        "AND json_extract(m.metadata, '$.completion') = 1 THEN 'subagent_result' "
        f"WHEN m.role = 'user' AND {valid} "
        "AND json_extract(m.metadata, '$.sender_kind') = 'agent' THEN 'agent_send' "
        f"WHEN m.role = 'system' AND {valid} "
        "AND json_extract(m.metadata, '$.routed_event') IS NOT NULL THEN 'routed_event' "
        f"WHEN m.role = 'system' AND {valid} "
        "AND json_extract(m.metadata, '$.type') = 'context_event' "
        "AND json_extract(m.metadata, '$.event_disposition') = 'wake' "
        "AND json_extract(m.metadata, '$.event_type') GLOB 'plan.*' THEN 'plan_wake' "
        f"WHEN m.role = 'system' AND {valid} "
        "AND json_extract(m.metadata, '$.type') = 'context_event' "
        "AND json_extract(m.metadata, '$.event_disposition') = 'passive' "
        "THEN 'system_digest' "
        "WHEN m.role = 'user' THEN 'human' "
        "ELSE m.role END"
    )


def _history_filters(db, reader, fence, thread_id, sender):
    """The same visibility and selection rules for matching and content reads."""
    visible, identity = hidden_clause(reader, "t")
    open_to_caller, fence_params = (fence or HistoryFence.for_reader(reader, db=db)).visible_clause("t", "m.seq")
    filters = f" AND m.delivery_state = 'delivered' AND {visible} AND {open_to_caller} AND {not_replaced_sql('m.id')}"
    params = [*identity, *fence_params]
    if thread_id:
        filters += " AND m.thread_id = ?"
        params.append(thread_id)
    if sender:
        filters += f" AND ({_sender_expression()}) = ?"
        params.append(sender)
    return filters, params


# Ranked matches whose rows one read opens. A database read keeps the write log from being
# reused until it ends, so a search that reads many rows does it as many short reads: at the
# stored average of 4 KB a message this is under 1 MB each. It bounds a read, never the search.
_MATCHES_PER_READ = 200

# Matches one sort call puts in stored order. Every other thread can have to wait for a sort to
# end: for the interpreter lock where Python has one, and for a garbage collection where it has
# none. So a long stretch is sorted in runs of this many, a few milliseconds each, and the runs are
# merged as they are read. It bounds a pause, never the search.
_MATCHES_PER_SORT = 10_000


def _ranked_matches(db, fts_query: str, thread_id: str | None, sender: str | None) -> tuple[array, array]:
    """The message rowid and score of every match that can pass the filters, best first, from the indexes alone.

    A common word matches a large share of all messages, so no message row is read here: the
    two arrays hold 16 bytes a match. ``+r`` keeps the thread filter out of the text index,
    which would otherwise be searched once for every message of the thread.

    The text index also holds each message's role, so matches of a role ``sender`` is never stored
    under are left out here. A sender few messages have would otherwise open nearly every match's
    row. The role is checked beside the ranked match, not in it, so it never changes a score.
    Comment matches need no check: only a person's input has comments.
    """
    in_thread = "WHERE +r IN (SELECT rowid FROM messages WHERE thread_id = ?) " if thread_id else ""
    role = _SENDER_ROLES.get(sender) if sender else None
    in_role = "AND +rowid IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?) " if role else ""
    rowids, scores = array("q"), array("d")
    for rowid, score in db.execute(
        "SELECT r, coalesce(message_score, score) FROM ("
        "SELECT r, min(src) AS src, min(score) AS score, "
        "min(CASE WHEN src = 0 THEN score END) AS message_score FROM ("
        "SELECT rowid AS r, 0 AS src, bm25(messages_fts) AS score FROM messages_fts "
        f"WHERE messages_fts MATCH ? {in_role}"
        "UNION ALL SELECT cm.rowid, 1, bm25(comment_fts) FROM comment_fts "
        "JOIN chat_comments cc ON cc.rowid = comment_fts.rowid "
        "JOIN messages cm ON cm.id = cc.user_message_id WHERE comment_fts MATCH ?"
        f") {in_thread}GROUP BY r"
        ") ORDER BY src, coalesce(message_score, score)",
        (fts_query, *([f'({fts_query}) AND role : "{role}"'] if role else []), fts_query,
         *([thread_id] if thread_id else [])),
    ):
        rowids.append(rowid)
        scores.append(score)
    return rowids, scores


def _in_stored_order(rowids: array, start: int, end: int) -> Iterator[list[int]]:
    """The ranks from start to end in the order their rows are stored, one read's worth at a time."""
    stored = rowids.__getitem__
    runs = [
        array("q", sorted(range(at, min(at + _MATCHES_PER_SORT, end)), key=stored))
        for at in range(start, end, _MATCHES_PER_SORT)
    ]
    ordered = merge(*runs, key=stored)
    while ranks := list(islice(ordered, _MATCHES_PER_READ)):
        yield ranks


def search_messages_fts(
    db,
    query: str,
    thread_id: str | None = None,
    sender: str | None = None,
    limit: int = 20,
    reader: Reader = Reader.agent(),
    fence: HistoryFence | None = None,
    *, identities_only: bool = False,
) -> list:
    """Search delivered messages by text and durable sender class.

    A message of a thread whose current project the reader is fenced from, or at or
    below that thread's cut, is dropped in SQL so it never counts toward ``limit``.
    Pass the call's ``fence`` to read several sources under one computed fence.

    A person's input is also found by the words of its chat comments (``comment_fts``).
    Message hits come first, in their own bm25 order; a message found both ways ranks by,
    and shows, its message score; inputs found only by a comment follow, by their comment
    score. The two indexes' scores don't compare, so a row shows the one that ordered it.

    Matches are ranked from the indexes, then their rows are read best first, a few at a
    time, until ``limit`` of them pass the filters.
    """
    sender_expression = _sender_expression()
    fts_query = fts5_escape(query)
    filters, filter_params = _history_filters(db, reader, fence, thread_id, sender)
    fields = ("m.rowid, m.id, m.content, m.role" if identities_only else
              "m.id, m.thread_id, m.role, m.content, m.metadata, m.created_at, t.title, "
              f"{sender_expression} AS sender")

    try:
        rowids, scores = _ranked_matches(db, fts_query, thread_id, sender)
    except Exception:
        like_params = [f"%{query}%", f"%{query}%", *filter_params, limit]
        sql = (
            f"SELECT {fields}, NULL as bm25_score "
            "FROM messages m "
            "JOIN threads t ON t.id = m.thread_id "
            f"WHERE (m.content LIKE ? OR (m.role = 'user' AND {comment_words_like_sql('m')})){filters} "
            "ORDER BY m.created_at DESC LIMIT ?"
        )
        return db.execute(sql, like_params).fetchall()

    # Each stretch of ranks is as long as all before it, and its rows are opened in stored order:
    # when the filters pass almost nothing, the search nears one ordered pass over the messages
    # instead of a scattered look-up for every match.
    found: list = []
    start = 0
    while start < len(rowids) and len(found) < limit:
        end = min(max(2 * start, _MATCHES_PER_READ), len(rowids))
        best: list = []
        for ranks in _in_stored_order(rowids, start, end):
            rows = db.execute(
                f"SELECT {fields}, json_extract(hit.value, '$[1]') AS bm25_score, "
                "json_extract(hit.value, '$[2]') AS match_rank FROM json_each(?) AS hit "
                "CROSS JOIN messages m ON m.rowid = json_extract(hit.value, '$[0]') "
                "JOIN threads t ON t.id = m.thread_id "
                f"WHERE 1{filters}",
                (json.dumps([(rowids[rank], scores[rank], rank) for rank in ranks]), *filter_params),
            ).fetchall()
            best = sorted([*best, *rows], key=lambda row: row["match_rank"])[:limit - len(found)]
        found += best
        start = end
    return found


def history_match_digest(message_id: str, content: str | None, role: str | None) -> str:
    """Identify the message and its search basis in a bounded worker frame."""
    from hashlib import blake2b

    digest = blake2b(digest_size=16)
    for value in (message_id, content, role):
        if value is None:
            digest.update(b"\xff")
        else:
            encoded = value.encode("utf-8")
            digest.update(b"\x00" + len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    return digest.hexdigest()


def hydrate_history_matches(db, matches, reader, thread_id=None, sender=None, fence=None):
    """Return still-visible matching identities in their original ranked order."""
    if not matches:
        return []
    filters, params = _history_filters(db, reader, fence, thread_id, sender)
    rowids = [match[0] for match in matches]
    rows = db.execute(
        "SELECT m.rowid AS search_rowid, m.id, m.thread_id, m.role, m.content, "
        "m.metadata, m.created_at, t.title, "
        f"{_sender_expression()} AS sender FROM messages m "
        "JOIN threads t ON t.id = m.thread_id "
        f"WHERE m.rowid IN (SELECT value FROM json_each(?)){filters}",
        [json.dumps(rowids), *params],
    ).fetchall()
    by_rowid = {row["search_rowid"]: row for row in rows}
    result = []
    for rowid, digest, score in matches:
        row = by_rowid.get(rowid)
        if row is not None and history_match_digest(row["id"], row["content"], row["role"]) == digest:
            result.append({**dict(row), "bm25_score": score})
    return result


def thread_history_rows(
    db,
    thread_id: str,
    *,
    reader: Reader,
    role: str | None = None,
    limit: int = 50,
    oldest_first: bool = False,
    from_seq: int | None = None,
    to_seq: int | None = None,
    tool_output: str = "preview",
) -> tuple[dict | None, object]:
    """One thread's readable message rows for this caller: ``(thread_row, rows)``.

    The project wall is applied here, in SQL, so a fenced row is never fetched and
    never counts toward ``limit``. The second half is the rows, or a
    ``RestrictedRead`` for a confined thread, or the row R5 refusal text for a thread
    wholly behind a wall the caller is outside: three answers, and the caller renders
    whichever one arrived. A thread that left a Local only project serves only the
    messages above its cut.
    """

    thread_row = db.execute(
        "SELECT id, title, confinement, local_only_cut_seq FROM threads WHERE id = ?",
        (thread_id,),
    ).fetchone()
    if not thread_row:
        return None, None
    restriction = transcript_restriction(reader, thread_row)
    if restriction is not None:
        return thread_row, restriction
    fence = HistoryFence.for_reader(reader, db=db)
    subject = fence.wholly_fenced(db, thread_id)
    if subject is not None:
        return thread_row, thread_refusal(subject, thread_id, caller=reader.thread_id)
    where = ["thread_id = ?", "delivery_state = 'delivered'", "seq IS NOT NULL"]
    params: list[object] = [thread_id]
    hidden = fence.hidden_below(thread_row["local_only_cut_seq"])
    if hidden is not None:
        where.append("seq > ?")
        params.append(hidden)
    if role:
        where.append("role = ?")
        params.append(role)
    if from_seq is not None:
        where.append("seq >= ?")
        params.append(from_seq)
    if to_seq is not None:
        where.append("seq <= ?")
        params.append(to_seq)
    if tool_output == "omit":
        where.append("role <> 'tool'")
    if from_seq is None or from_seq != to_seq:
        where.append(not_replaced_sql())
    order = "ASC" if oldest_first else "DESC"
    rows = db.execute(
        f"SELECT id, seq, role, content, metadata, created_at FROM messages "
        f"WHERE {' AND '.join(where)} ORDER BY seq {order} LIMIT ?",
        (*params, limit),
    ).fetchall()
    from tools.post_update_history import history_updates

    return thread_row, history_updates(db, rows)


def format_history_results(
    rows: list,
    query: str,
    thread_id: str | None,
    sender: str | None = None,
) -> str:
    """Format search_history results into a readable string.

    Args:
        rows: Message rows from search_messages_fts.
        query: Original search query (for header).
        thread_id: Optional thread filter (for header).
    """
    results = []

    for r in rows:
        content_preview = with_comment_lines(
            with_model_switch_actor(r["content"] or "", r["metadata"]), r["metadata"]
        )[:500]
        thread_title = r["title"] or "Untitled"
        bm25 = r["bm25_score"]
        score_str = f" [score: {bm25:.4f}]" if bm25 is not None else ""
        results.append(
            f"[{r['created_at'][:16]}] {r['sender'].upper().replace('_', ' ')} | "
            f"thread_id: {r['thread_id']} | \"{thread_title}\"{score_str}:\n"
            f"  {content_preview}"
        )

    if not results:
        scope = f" in thread {thread_id}" if thread_id else ""
        source = f" from sender {sender}" if sender else ""
        return (
            f"No messages found matching '{query}'{scope}{source}\n"
            "Every word must be in one message. Tool calls (a call's tool name and arguments) aren't searched "
            "and old tool results may be trimmed, so this doesn't show that a call was never made."
        )

    header = f"Found {len(rows)} message(s)"
    header += f" matching '{query}'"
    if thread_id:
        header += f" in thread {thread_id}"
    if sender:
        header += f" from sender {sender}"

    parts = [header + ":\n"]
    if results:
        parts.append("\n\n".join(results))
    return "\n".join(parts)


def list_projects_query(db, status: str = "active") -> list:
    """Fetch projects from DB filtered by status."""
    if status == "all":
        return db.execute("SELECT * FROM projects ORDER BY name").fetchall()
    return db.execute(
        "SELECT * FROM projects WHERE status = ? ORDER BY name", (status,)
    ).fetchall()


def format_projects_list(rows: list, status: str) -> str:
    """Format a list of project rows into a readable string."""
    if not rows:
        return f"No {status} projects found"
    lines = [f"{len(rows)} project(s):\n"]
    for r in rows:
        path_info = f" → {r['path']}" if r["path"] else ""
        desc = f"\n  {r['description']}" if r["description"] else ""
        conductor = r["conductor_thread_id"] or "none (no designated conductor)"
        lines.append(
            f"- **{r['name']}** [{r['status']}] (id: {r['id']}){path_info}{desc}"
            f"\n  conductor_thread_id: {conductor}"
        )
    return "\n".join(lines)
