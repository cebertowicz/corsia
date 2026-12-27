"""Leaf persistence for coalesced document-edit feedback items."""

from __future__ import annotations


def record_edit_item(
    db,
    *,
    batch_id: str,
    now: str,
    prepared: dict,
) -> int:
    """Coalesce one save into an existing canonical batch and return its item delta."""
    baseline_text = prepared["baseline_text"]
    latest_text = prepared["latest_text"]
    display = prepared["display"]
    row = db.execute(
        "SELECT * FROM doc_feedback_edit_items WHERE batch_id=?", (batch_id,)
    ).fetchone()
    if (dict(row) if row else None) != prepared["row"]:
        from doceditor.feedback_edit_preparation import FeedbackPreparationChanged
        raise FeedbackPreparationChanged("The feedback batch changed during publication preparation")
    before_sha = prepared["before_sha"]
    after_sha = prepared["after_sha"]
    if row is None:
        db.execute(
            """INSERT INTO doc_feedback_edit_items
               (batch_id,actor_display,prior_segments_diff,baseline_sha256,
                baseline_text,latest_sha256,latest_text,save_count,first_at,last_at)
               VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (batch_id, display, "", before_sha, baseline_text,
             after_sha, latest_text, now, now),
        )
        return 1
    prior = str(row["prior_segments_diff"])
    segment_baseline_sha = str(row["baseline_sha256"])
    segment_baseline_text = str(row["baseline_text"])
    if before_sha != str(row["latest_sha256"]):
        prior = prepared["combined"]
        segment_baseline_sha = before_sha
        segment_baseline_text = baseline_text
    db.execute(
        """UPDATE doc_feedback_edit_items
           SET prior_segments_diff=?,baseline_sha256=?,baseline_text=?,
               latest_sha256=?,latest_text=?,save_count=save_count+1,last_at=?
           WHERE batch_id=?""",
        (prior, segment_baseline_sha, segment_baseline_text,
         after_sha, latest_text, now, batch_id),
    )
    return 0
