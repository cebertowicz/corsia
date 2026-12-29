"""Transactional outcome facts for page claims and delivered comments.

Each writer runs inside the write that lets go of a page, delivers a batch or marks a thread answered,
so its cost is per call: one ``threads`` read for the project, one batched ``doc_comments`` read where
comments are named, and one insert per fact.

The refusal writers are the exception: a refused save and a refused post write nothing, so there is no
transaction to join. Each opens one of its own, guarded, before its answer returns.

The writers that go through ``_record`` cost, per call: one ``outcome_events`` read of the keys already
recorded, then one ``threads`` read and one insert per new key only when a key is new.
"""

from datetime import datetime, timezone

from loguru import logger

from doceditor.feedback_batch_core import utc_now
from infra.database import write_transaction
from infra.outcome_events import record_outcome_event
from registry import models as registry_models
from registry import service as registry_service

# Comment ids per ``doc_comments`` read, well under SQLite's bound-variable limit.
_CHUNK = 500

#: Why a snapshot stopped identifying its bytes when the words really are gone. ``unplaced`` is a live
#: publication's own: the re-anchor pass found no place for the root in the new text, which is what the
#: browser already shows that root as. The other reasons one goes are left out rather than called text
#: gone: ``placed`` means its words were found, and ``ambiguous`` and ``text_unavailable`` mean the server
#: could not tell.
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


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def _record(db, event, thread_id, keyed):
    """Health events of one kind for one thread, ``keyed`` mapping each dedupe key to its attributes: in
    the caller's transaction when it has one, in one of its own when it has none.

    A key already recorded is the same fact again (a live page re-judging a comment on its next save, a
    post sent again under its own id), so it is skipped rather than inserted, and never reaches the
    intake's duplicate counter, which counts collisions. The read is by unique key, bounded by
    ``keyed``; the ``threads`` read runs only when there is something new to stamp.

    A recording failure is logged and dropped. It never changes the write it reports, its status or
    its body, and it never reaches the caller.
    """
    if not keyed:
        return
    try:
        with write_transaction(db, scope="health_record"):
            keys = list(keyed)
            seen = set()
            for start in range(0, len(keys), _CHUNK):
                part = keys[start:start + _CHUNK]
                seen.update(row[0] for row in db.execute(
                    f"SELECT dedupe_key FROM outcome_events WHERE dedupe_key IN ({','.join('?' * len(part))})",
                    part))
            new = [key for key in keys if key not in seen]
            if not new:
                return
            project_id, now = _project(db, thread_id), utc_now()
            for key in new:
                _stamp(db, event, key, thread_id, project_id, now, keyed[key])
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


def _record_apart(event, work):
    """Run one writer that has no transaction of its own: open a connection, do the work, drop a failure.

    The connection is opened inside the try, because a failure to open one is a failure to record: it
    is logged and dropped like any other, and ``work`` never runs without a connection. ``work(db)``
    may return early. Only ``Exception`` is caught; a ``BaseException`` still reaches the caller.
    """
    from infra.database import get_db

    db = None
    try:
        db = get_db()
        work(db)
    except Exception:
        logger.exception("document health event {} was not recorded", event)
    finally:
        if db is not None:
            db.close()


def writer_line_ended(db, row, result, minutes_waited):
    """One saved writer-line row reaching its end, in the transaction that ended it."""
    _record(db, "document.writer_line.ended", str(row["agent_thread_id"]),
            {f"document.writer_line.ended:{row['id']}":
             {"line_id": str(row["id"]), "artifact_id": str(row["artifact_id"]), "result": result,
              "wakes": int(row["wakes"]), "minutes_waited": minutes_waited}})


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
    day = _today()
    keyed = {}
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
        keyed[f"document.comment.reanchored:{comment_id}:{result}:{boundary}"] = attrs
    if not keyed:
        return
    try:
        thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
    except Exception:
        logger.exception("document health event document.comment.reanchored was not recorded")
        return
    _record(db, "document.comment.reanchored", thread_id, keyed)


def outside_write_reanchored(artifact_id):
    """One event that an outside write's comment judgement failed, so its comments followed the diff.

    Ids only and no read of the comments: the judgement failed before it named any, so this counts
    occurrences, one per occurrence. The one artifact read is for the stamp alone. A failure is
    logged and dropped; it never reaches the import that called it.
    """
    import uuid

    def work(db):
        thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
        _record(db, "document.comment.reanchored", thread_id,
                {f"document.comment.reanchored:{artifact_id}:{uuid.uuid4().hex}":
                 {"result": "fallback", "path": "outside_write"}})

    _record_apart("document.comment.reanchored", work)


def file_gone_while_open(artifact_id):
    """One event that an open document's file was removed or renamed outside CORSIA while someone had it in view.

    Ids only, one per occurrence, the artifact read for the stamp alone. A failure is logged and dropped;
    it never reaches the import that found the file gone.
    """
    import uuid

    def work(db):
        thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
        _record(db, "document.file.gone_while_open", thread_id,
                {f"document.file.gone_while_open:{artifact_id}:{uuid.uuid4().hex}": {"artifact_id": artifact_id}})

    _record_apart("document.file.gone_while_open", work)


def save_refused(path, project_id, reason):
    """One editor save the server refused: its base changed, or the document is gone. Ids only.

    Only inside the save's scope roots, as its own moved notice is: the save answers 'no such file' for a
    missing path before it checks the path against those roots, and a path outside them is neither an
    editor's document gone nor any of this scope's owners' to be stamped with.

    A refusal writes nothing, so this opens a transaction of its own rather than joining one, and a
    failure is logged and dropped: it never changes the refusal the caller answers with.
    """
    from pathlib import Path

    from doceditor.document_scope import path_write_allowed, scope_bases

    def work(db):
        resolved = Path(path).expanduser().resolve(strict=False)
        if not path_write_allowed(resolved, scope_bases(project_id, db)):
            return
        artifact = registry_service.resolve_file_identity(str(resolved), db=db)
        thread_id = owner_thread(db, artifact)
        attrs = {"reason": reason}
        if artifact is not None:
            attrs["artifact_id"] = str(artifact["id"])
        _record(db, "document.save.refused", thread_id,
                {f"document.save.refused:{thread_id}:{reason}:{utc_now()}": attrs})

    _record_apart("document.save.refused", work)


def accepts_refused(artifact_id, items):
    """Accepts on a closed document refused because the suggestion's place wasn't found. Ids only.

    ``items`` is ``(comment_id, in_file)``. ``in_file`` says the quoted words still stand somewhere in the
    file: such a refusal may be the server losing a place it should have kept, where ``gone`` is right.
    One row per comment, answer and UTC day, so pressing Accept again is not a second failure.
    """
    if not items:
        return
    day = _today()

    def work(db):
        thread_id = owner_thread(db, registry_models.get_artifact(artifact_id, db=db))
        keyed = {}
        for comment_id, in_file in items:
            words = "in_file" if in_file else "gone"
            keyed[f"document.suggestion.accept_refused:{comment_id}:{words}:{day}"] = {
                "comment_id": str(comment_id), "artifact_id": str(artifact_id), "words": words}
        _record(db, "document.suggestion.accept_refused", thread_id, keyed)

    _record_apart("document.suggestion.accept_refused", work)


#: Answers that are not a post the server refused: no one signed in (401), and a document or chat that
#: doesn't exist or isn't the caller's (404). Neither is recorded, on either path.
_NOT_A_POST = frozenset({401, 404})


def posted_result(answer):
    """How an endpoint's answer to a person's post reads as a health result: ``ok``, ``refused`` or
    ``server_error``; None when the answer is not a post the server refused, which is not recorded.

    ``answer`` is what the endpoint returned or raised; anything raised without a status is a server
    failure. The one home of this vocabulary for both post paths, documents and chat.
    """
    status = getattr(answer, "status_code", 500 if isinstance(answer, BaseException) else 200)
    if status in _NOT_A_POST:
        return None
    return "server_error" if status >= 500 else ("refused" if status >= 400 else "ok")


def _posted(db, thread_id, key, result, comment_id):
    attrs = {"result": result}
    if comment_id:
        attrs["comment_id"] = str(comment_id)
    _record(db, "document.comment.posted", thread_id, {key: attrs})


def posted_document(artifact_id, post_id, result, comment_id=None):
    """One document post a person made: taken by the server, refused, or a server failure. Ids only.

    ``post_id`` is the post's own id — its ``client_id``, or a fresh one when the browser sent none —
    so one post is one fact, counted by its first answer: a post that failed and then went through when
    the browser sent it again counts as the failure the person met, not as a second post.

    A refused post wrote nothing, so this opens a transaction of its own, and a failure is logged and
    dropped: it never changes the answer the caller gives.
    """
    import uuid

    key = f"document.comment.posted:{artifact_id}:{post_id or uuid.uuid4().hex}"

    def work(db):
        _posted(db, owner_thread(db, registry_models.get_artifact(artifact_id, db=db)), key, result, comment_id)

    _record_apart("document.comment.posted", work)


def posted_chat(thread_id, post_id, result, comment_id=None):
    """One chat comment a person posted: taken by the server, refused, or a server failure. Ids only.

    One post is one fact, counted by its first answer, as for a document post.
    """
    import uuid

    key = f"document.comment.posted:{thread_id}:{post_id or uuid.uuid4().hex}"

    def work(db):
        _posted(db, thread_id, key, result, comment_id)

    _record_apart("document.comment.posted", work)


def waiting_draft_file_missing(db, draft):
    """One event per draft that waits for the person while a file it needs is gone, however often it is seen."""
    _record(db, "document.waiting_draft.file_missing", str(draft["thread_id"]),
            {f"document.waiting_draft.file_missing:{draft['id']}":
             {"draft_id": str(draft["id"]), "kind": str(draft["kind"])}})
