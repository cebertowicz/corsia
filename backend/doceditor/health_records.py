"""Transactional outcome facts for page claims and delivered comments."""

from datetime import datetime, timezone

from infra.outcome_events import record_outcome_event


def _stamp(db, event, dedupe, thread_id, ts, attributes):
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    record_outcome_event(db, dedupe_key=dedupe, event_name=event, source="corsia",
                         provenance="instrumented", ts=ts, project_id=row[0] if row else None,
                         agent_thread_id=thread_id, attribution="caller", attributes=attributes)


def _time(value):
    try:
        if isinstance(value, str):
            value = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def end(db, claim, how):
    now = datetime.now(timezone.utc)
    run_id, task_id = str(claim["fork_id"]), str(claim["node_id"])
    attrs = {"run_id": run_id, "task_id": task_id, "how": how, "wrapped_up": "false"}
    claimed = _time(claim["claimed_at"])
    if claimed is not None:
        attrs["minutes_claimed"] = round(max(0, (now - claimed).total_seconds()) / 60, 6)
    review = db.execute("SELECT requester_kind FROM doc_review_requests WHERE fork_id=?", (run_id,)).fetchone()
    if review:
        attrs["started_by"] = "person" if review[0] in ("user", "person") else "agent"
    _stamp(db, "document.side_run.ended", f"document.side_run.ended:{run_id}",
           str(claim["thread_id"]), now.isoformat(), attrs)


def received(db, task_id, thread_id, items):
    for item in items:
        if item.get("kind") != "comment":
            continue
        row = db.execute("SELECT id,created_at,author_kind FROM doc_comments WHERE id=?", (item["id"],)).fetchone()
        if row is None:
            continue
        attrs = {"comment_id": str(row["id"]), "task_id": task_id,
                 "from": "person" if row["author_kind"] == "user" else "agent"}
        created = _time(row["created_at"])
        timestamp = created if created is not None else datetime.now(timezone.utc)
        _stamp(db, "document.comment.received", f"document.comment.received:{task_id}:{row['id']}",
               thread_id, timestamp.isoformat(), attrs)


def answered(db, rows, actor_id, now):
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
               actor_id, now.isoformat(), attrs)
