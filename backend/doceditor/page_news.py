"""What happened on a page task while the agent's main run did not hear it live (O34).

A row is either an item that landed while a side run or a blocked row had the page (``landed``)
or a side run's end (``side_run``). The thread's next break reads its rows into one note and
deletes them (``doceditor.page_breaks``). A row is written only when the main run is not hearing
the same thing live (O34 limit 2).

What bounds the rows: each break deletes every row of its thread, whether or not the page task has
settled since, so a thread holds at most the rows written since its last break. An archived thread
breaks no more, so its rows go when it is archived (``drop_for_thread``); a deleted thread's rows go
with it (foreign key).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone


def add(db, *, thread_id: str, node_id: str, kind: str, text: str, batch_id: str | None = None) -> str:
    """Record one piece of news for the thread's next break, inside the caller's write transaction."""
    news_id = str(uuid.uuid4())
    db.execute(
        "INSERT INTO doc_page_news(id,thread_id,node_id,kind,batch_id,text,created_at) VALUES (?,?,?,?,?,?,?)",
        (news_id, thread_id, node_id, kind, batch_id, text, datetime.now(timezone.utc).isoformat()),
    )
    return news_id


def drop_for_thread(db, thread_id: str) -> None:
    """Drop an archived thread's news: no break will read it (the thread's lifecycle cleanup calls this)."""
    db.execute("DELETE FROM doc_page_news WHERE thread_id=?", (thread_id,))


def item_lines(db, items: list[dict], artifact_id: str) -> str:
    """The items as the finish refusal lists them (O29): one line per comment, suggestion or edit."""
    from plans.public import artifact_name, excerpt

    doc = artifact_name(db, artifact_id)
    lines = []
    for item in items:
        if item["kind"] != "comment":
            lines.append(f"- an edit on {doc}, not checked yet")
            continue
        suggestion = not item.get("parent_id") and item.get("replacement") is not None
        lines.append(f"- {'suggestion' if suggestion else 'comment'} {item['id']} on {doc}: \"{excerpt(item['body'])}\"")
    return "\n".join(lines)
