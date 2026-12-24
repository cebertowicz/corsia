"""Text for a lead's review of the person's Later in Activity."""

ASK_REVIEW_WAKE = (
    "[CORSIA Activity] Review the person's Later for {scope} ({why}). This is the person's list of "
    "asks in Activity, not your own plan: your plan's Later has its own weekly review, answered with "
    "plan_update; this one is answered only with attention_rank. Call attention_rank read with "
    "review: true: it returns your priorities pages, then every page of asks, each call the next page "
    "you haven't read in this review, so after a pause or other work just call it again. Decide for "
    "each ask whether it belongs in Today or Later against those priorities and the ask's own text. "
    "Change only what your reading changes, using attention_rank place, one ask at a time, each with "
    "a reason the person will read. Placing an ask never holds it: it is already delivered and "
    "counted, and Later only collapses it. The person's own placements are final. The review ends "
    "when a read returns 'last page'."
)

ASK_REVIEW_WORKSPACE = "the workspace"
ASK_REVIEW_PROJECT = "project {name}"

#: Why this review runs now, as the wake says it.
ASK_REVIEW_FIRST = "first review of this list"
ASK_REVIEW_WEEKLY = "weekly"
ASK_REVIEW_PRIORITIES = "priorities changed: {files}"
ASK_REVIEW_TODAY_EMPTY = "Today is empty"
