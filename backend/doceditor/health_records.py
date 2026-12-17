"""Transactional outcome facts for page claims and delivered comments.

Each writer runs inside the write that lets go of a page, delivers a batch or marks a thread answered,
so its cost is per call: one ``threads`` read for the project, one batched ``doc_comments`` read where
comments are named, and one insert per fact.
"""

from datetime import datetime, timezone

from infra.outcome_events import record_outcome_event

# Comment ids per ``doc_comments`` read, well under SQLite's bound-variable limit.
_CHUNK = 500


def _project(db, thread_id):
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    return row[0] if row else None


def _stamp(db, event, dedupe, thread_id, project_id, ts, attributes):
    record_outcome_event(db, dedupe_key=dedupe, event_name=event, source="corsia",
                         provenance="instrumented", ts=ts, project_id=project_id,
                         agent_thread_id=thread_id, attribution="caller", attributes=attributes)


def _time(value):
    try:
        if isinstance(value, str):
            value = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def started_by(requester_kind):
    return "person" if requester_kind == "user" else "agent"


def end(db, claim, how, starter=None, *, wrapped_up: bool = False):
    """``starter`` is who asked for a review fork, from a caller that has already let go of the request's
    fork id; otherwise a review still holding that fork id is looked up. ``wrapped_up`` is whether the run
    heard its wrap-up line: only a comment side run's runtime knows, so a review copy and a run that never
    started record false."""
    now = datetime.now(timezone.utc)
    run_id, task_id, thread_id = str(claim["fork_id"]), str(claim["node_id"]), str(claim["thread_id"])
    attrs = {"run_id": run_id, "task_id": task_id, "how": how,
             "wrapped_up": "true" if wrapped_up else "false"}
    claimed = _time(claim["claimed_at"])
    if claimed is not None:
        attrs["minutes_claimed"] = round(max(0, (now - claimed).total_seconds()) / 60, 6)
    if starter is None:
        # The page's holder is the reviewer, so the reviewer index bounds this to that agent's requests.
        review = db.execute("SELECT requester_kind FROM doc_review_requests WHERE reviewer_thread_id=? AND fork_id=?",
                            (thread_id, run_id)).fetchone()
        starter = started_by(review[0]) if review else None
    if starter is not None:
        attrs["started_by"] = starter
    _stamp(db, "document.side_run.ended", f"document.side_run.ended:{run_id}",
           thread_id, _project(db, thread_id), now.isoformat(), attrs)


def _comments(db, ids):
    rows = []
    for start in range(0, len(ids), _CHUNK):
        part = ids[start:start + _CHUNK]
        rows += db.execute(
            f"SELECT id,created_at,author_kind FROM doc_comments WHERE id IN ({','.join('?' * len(part))})",
            part,
        ).fetchall()
    return rows


def received(db, task_id, thread_id, items):
    ids = [str(item["id"]) for item in items if item.get("kind") == "comment"]
    if not ids:
        return
    rows = _comments(db, ids)
    if not rows:
        return
    project_id = _project(db, thread_id)
    for row in rows:
        attrs = {"comment_id": str(row["id"]), "task_id": task_id,
                 "from": "person" if row["author_kind"] == "user" else "agent"}
        created = _time(row["created_at"])
        timestamp = created if created is not None else datetime.now(timezone.utc)
        _stamp(db, "document.comment.received", f"document.comment.received:{task_id}:{row['id']}",
               thread_id, project_id, timestamp.isoformat(), attrs)


def answered(db, rows, actor_id, now):
    if not rows:
        return
    project_id = _project(db, actor_id)
    for row in rows:
        comment_id, task_id = str(row["comment_id"]), str(row["delivered_node_id"])
        created = _time(row["created_at"])
        attrs = {"comment_id": comment_id, "task_id": task_id,
                 "from": "person" if row["author_kind"] == "user" else "agent"}
        if created is not None:
            waited = max(0, (now - created).total_seconds())
            attrs["minutes_waited"] = round(waited / 60, 6)
            attrs["within_hour"] = "true" if waited <= 3600 else "false"
        _stamp(db, "document.comment.answered", f"document.comment.answered:{task_id}:{comment_id}",
               actor_id, project_id, now.isoformat(), attrs)
