"""Transactional outcome facts for page claims and delivered comments.

Each writer runs inside the write that lets go of a page, delivers a batch or marks a thread answered,
so its cost is per call: one ``threads`` read for the project, one batched ``doc_comments`` read where
comments are named, and one insert per fact.

The refusal writers are the exception: a refused save and a refused post write nothing, so there is no
transaction to join. Each opens one of its own, guarded, before its answer returns.
"""

from datetime import datetime, timezone

from loguru import logger

from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from registry import models as registry_models
from registry import service as registry_service

# Comment ids per ``doc_comments`` read, well under SQLite's bound-variable limit.
_CHUNK = 500

#: Why a snapshot stopped identifying its bytes when the words really are gone. ``unplaced`` is a live
#: publication's own: the re-anchor pass found no place for the root in the new text, which is what the
#: browser already shows that root as. The two other reasons one goes (``ambiguous``,
#: ``text_unavailable``) mean the server could not tell, so those rows are left out rather than called
#: text gone.
_GONE = frozenset({"quote_mismatch", "offset_out_of_range", "boundary", "unplaced"})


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


def end(db, claim, how, starter=None):
    """``starter`` is who asked for a review fork, from a caller that has already let go of the request's
    fork id; otherwise a review still holding that fork id is looked up."""
    now = datetime.now(timezone.utc)
    run_id, task_id, thread_id = str(claim["fork_id"]), str(claim["node_id"]), str(claim["thread_id"])
    attrs = {"run_id": run_id, "task_id": task_id, "how": how}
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


def _now():
    return datetime.now(timezone.utc).isoformat()


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _record(db, event, dedupe, thread_id, attributes):
    """One health event: in the caller's transaction when it has one, in one of its own when it has none.

    A recording failure is logged and dropped. It never changes the write it reports, its status or
    its body, and it never reaches the caller.
    """
    try:
        with write_transaction(db, scope="health_record"):
            _stamp(db, event, dedupe, thread_id, _project(db, thread_id), _now(), attributes)
    except Exception:
        logger.exception("document health event {} was not recorded", event)


def owner_thread(db, artifact):
    """The thread a document health event is stamped with: the document's own owner, else the first
    thread the comment path's recipient resolver returns — the one the reply box's recipient line names.

    One resolver call and no second lookup. None when neither names a thread: the row is kept, and no
    lane KPI reads a row with no thread.
    """
    owner = artifact.get("parent_thread_id") if artifact else None
    if owner:
        return str(owner)
    from doceditor import feedback_comments

    recipients = feedback_comments.artifact_recipients(db, artifact)
    return str(recipients[0]) if recipients and recipients[0] else None


def writer_line_ended(db, row, result, minutes_waited):
    """One saved writer-line row reaching its end, in the transaction that ended it."""
    _record(db, "document.writer_line.ended", f"document.writer_line.ended:{row['id']}",
            str(row["agent_thread_id"]),
            {"line_id": str(row["id"]), "artifact_id": str(row["artifact_id"]), "result": result,
             "wakes": int(row["wakes"]), "minutes_waited": minutes_waited})


def reanchored(db, artifact_id, path, items):
    """One event per comment whose anchor moved or lost its words, in the transaction that moved them.

    ``items`` is ``(comment_id, version, result, cause)``, ``version`` being the snapshot the row held
    before this re-anchor, kept as an attribute. A row the server could not judge is left out by the
    caller, never called text gone.

    One row per comment, result and UTC day. A live page publishes on every save it makes and each
    publication re-records every root below the edit point, so counting each publication would read
    typing volume rather than anchoring; the day is the boundary. A comment that loses its words and
    then regains them the same day keeps its one row, which is the direction the measure reads.

    A root a live publication could not place (cause ``unplaced``) is the exception. It keeps the
    snapshot it last held, by design, so every later publication judges it again for as long as it
    stays gone; keyed on that snapshot it is one row per loss, not one per day the page is edited.
    """
    if not items:
        return
    thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
    day = _today()
    for comment_id, version, result, cause in items:
        # A reason meaning the server could not tell is no evidence the words are gone, so the row
        # is left out rather than called text gone.
        if result == "text_gone" and cause not in _GONE:
            continue
        attrs = {"comment_id": str(comment_id), "result": result, "path": path}
        if version is not None:
            attrs["snapshot_id"] = str(version)
        if cause:
            attrs["cause"] = cause
        boundary = version if cause == "unplaced" else day
        _record(db, "document.comment.reanchored",
                f"document.comment.reanchored:{comment_id}:{result}:{boundary}", thread_id, attrs)


def outside_write_reanchored(artifact_id):
    """One event that an outside write's comment judgement failed, so its comments followed the diff.

    Ids only and no read of the comments: the judgement failed before it named any, so this counts
    occurrences, one per occurrence. The one artifact read is for the stamp alone. A failure is
    logged and dropped; it never reaches the import that called it.
    """
    import uuid

    from infra.database import get_db

    db = None
    try:
        db = get_db()
        thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
        _record(db, "document.comment.reanchored",
                f"document.comment.reanchored:{artifact_id}:{uuid.uuid4().hex}", thread_id,
                {"result": "fallback", "path": "outside_write"})
    except Exception:
        logger.exception("document health event document.comment.reanchored was not recorded")
    finally:
        if db is not None:
            db.close()


def save_refused(path, reason):
    """One editor save the server refused: its base changed, or the document is gone. Ids only.

    A refusal writes nothing, so this opens a transaction of its own rather than joining one, and a
    failure is logged and dropped: it never changes the refusal the caller answers with.
    """
    from pathlib import Path

    from infra.database import get_db

    db = None
    try:
        db = get_db()
        artifact = registry_service.resolve_file_identity(
            str(Path(path).expanduser().resolve(strict=False)), db=db)
        thread_id = owner_thread(db, artifact)
        attrs = {"reason": reason}
        if artifact is not None:
            attrs["artifact_id"] = str(artifact["id"])
        _record(db, "document.save.refused", f"document.save.refused:{thread_id}:{reason}:{_now()}",
                thread_id, attrs)
    except Exception:
        logger.exception("document health event document.save.refused was not recorded")
    finally:
        if db is not None:
            db.close()


def _posted(db, thread_id, key, result, comment_id):
    attrs = {"result": result}
    if comment_id:
        attrs["comment_id"] = str(comment_id)
    _record(db, "document.comment.posted", key, thread_id, attrs)


def posted_document(artifact_id, post_id, result, comment_id=None):
    """One document post a person made: taken by the server, refused, or a server failure. Ids only.

    ``post_id`` is the post's own id — its ``client_id``, or a fresh one when the browser sent none —
    so one post is one fact however the endpoint answered it.

    A refused post wrote nothing, so this opens a transaction of its own, and a failure is logged and
    dropped: it never changes the answer the caller gives.
    """
    import uuid

    from infra.database import get_db

    key = f"document.comment.posted:{artifact_id}:{result}:{post_id or uuid.uuid4().hex}"
    db = None
    try:
        db = get_db()
        _posted(db, owner_thread(db, registry_models.get_artifact(artifact_id, db=db)), key, result, comment_id)
    except Exception:
        logger.exception("document health event document.comment.posted was not recorded")
    finally:
        if db is not None:
            db.close()


def posted_chat(thread_id, post_id, result, comment_id=None):
    """One chat comment a person posted: taken by the server, refused, or a server failure. Ids only."""
    import uuid

    from infra.database import get_db

    key = f"document.comment.posted:{thread_id}:{result}:{post_id or uuid.uuid4().hex}"
    db = None
    try:
        db = get_db()
        _posted(db, thread_id, key, result, comment_id)
    except Exception:
        logger.exception("document health event document.comment.posted was not recorded")
    finally:
        if db is not None:
            db.close()
