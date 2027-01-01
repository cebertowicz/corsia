"""Allowlisted fields for document health outcome events."""


def attributes(id_attr, enum_attr, numeric_attr, count_attr):
    return {
        **_document_attributes(id_attr, enum_attr, numeric_attr, count_attr),
        **_file_cleanup_attributes(id_attr, enum_attr, numeric_attr, count_attr),
    }


def _document_attributes(id_attr, enum_attr, numeric_attr, count_attr):
    return {
        "document.side_run.ended": {
            "run_id": id_attr(), "task_id": id_attr(), "started_by": enum_attr("person", "agent"),
            "how": enum_attr("clean", "out_of_time", "usage_limit", "failed", "interrupted", "not_started",
                             "withdrawn"),
            "minutes_claimed": numeric_attr(),
            "wrapped_up": enum_attr("true", "false"),
        },
        "document.comment.received": {
            "comment_id": id_attr(), "task_id": id_attr(), "from": enum_attr("person", "agent"),
        },
        "document.comment.answered": {
            "comment_id": id_attr(), "task_id": id_attr(), "from": enum_attr("person", "agent"),
            "minutes_waited": numeric_attr(), "within_hour": enum_attr("true", "false"),
        },
        # The health of what a person ships: what a writer line ended as, where a comment's anchor
        # went, which saves the editor refused, and how a person's own posts went. Ids, counts and
        # fixed words only — never text, a quote or a path.
        "document.writer_line.ended": {
            "line_id": id_attr(), "artifact_id": id_attr(), "wakes": count_attr(),
            "minutes_waited": numeric_attr(),
            "result": enum_attr("done", "refused", "failed", "turn_ended"),
        },
        "document.comment.reanchored": {
            "comment_id": id_attr(), "snapshot_id": id_attr(),
            "result": enum_attr("kept", "text_gone", "fallback"),
            # Where the re-anchor was judged: a closed page's reload or position save, a live
            # document's publication, or an outside write's failed judgement.
            "path": enum_attr("closed_page", "live_edit", "outside_write"),
            # Why the words stopped identifying the bytes. A reason that means the server could not
            # tell (ambiguous, text_unavailable) never reaches a row, so it is not one of these.
            # ``unplaced`` is a live publication's: the re-anchor pass found no place for the root in
            # the new text, which is what the browser already shows it as.
            "cause": enum_attr("quote_mismatch", "offset_out_of_range", "boundary", "unplaced"),
        },
        "document.save.refused": {
            "artifact_id": id_attr(), "reason": enum_attr("stale_base", "file_gone"),
        },
        # An open document's file was removed or renamed by another program while someone had it in view.
        "document.file.gone_while_open": {"artifact_id": id_attr()},
        # A draft still waits for the person and a file it needs is gone.
        "document.waiting_draft.file_missing": {
            "draft_id": id_attr(), "kind": enum_attr("email", "invite", "message"),
        },
        "document.comment.posted": {
            "comment_id": id_attr(), "result": enum_attr("ok", "refused", "server_error"),
        },
    }


def _file_cleanup_attributes(id_attr, enum_attr, numeric_attr, count_attr):
    return {
        # The night cleanup started on this install, for whose files, and what it marked Keep then.
        "document.file_cleanup.started": {
            "covers": enum_attr("finished_helpers", "everything"),
            "entries": count_attr(), "pointed_to": count_attr(), "documents": count_attr(),
            "unread": count_attr(), "seconds": numeric_attr(),
            "unlisted": count_attr(),  # work areas nobody could list; nothing in them was marked
        },
        # The start was put off: one for each reason of a day, and how many folders of documents couldn't be listed.
        "document.file_cleanup.start_stopped": {
            "covers": enum_attr("finished_helpers", "everything"),
            "reason": enum_attr("inventory", "documents", "failed", "crashed"), "unlisted": count_attr(),
        },
        # Someone opened a path that cleanup had removed: one per removal and kind of reader.
        "document.file_cleanup.needed": {
            "removal_id": id_attr(), "by": enum_attr("person", "agent"), "days_since": numeric_attr(),
        },
        # One attempt at a night's file cleanup, with the night's counts so far. Never a path or a name.
        "document.file_cleanup.attempted": {
            "result": enum_attr("ok", "failed"), "attempt": count_attr(), "seconds": numeric_attr(),
            "removed": count_attr(), "put_back": count_attr(), "kept": count_attr(),
            # Moved aside and still wanted; recorded as left and not deleted yet.
            "held": count_attr(), "undeleted": count_attr(),
            "unread": count_attr(), "refused": count_attr(), "stuck": count_attr(),
            # Folders only named like cleanup's own; entries due but held by a registered script's folder,
            # or because they hold a Git repository; and the most readings of the registry one removal's record took.
            "lookalikes": count_attr(), "script_held": count_attr(), "repository_held": count_attr(),
            "record_passes": count_attr(),
            # What the night before warned of, and how many were kept since.
            "warned": count_attr(), "warned_kept": count_attr(),
            "unwarned": count_attr(),  # due to leave, but there was no agent to warn, so they stay
        },
        # One night's fill of the Files list's cached leave dates, after its removals. Never a path or a name.
        "document.file_cleanup.dates_filled": {
            "result": enum_attr("ok", "changed_meanwhile", "failed"), "stored": count_attr(),
            "unread": count_attr(), "seconds": numeric_attr(),
        },
    }
