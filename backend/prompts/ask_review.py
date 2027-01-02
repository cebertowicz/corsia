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

#: The pages ``attention_rank`` read serves.
PAGE_TODAY = "Today is {today} in the person's time zone."
PAGE_PRIORITIES = "Priorities (page {page} of {of}):"
PAGE_ASKS = "Asks (page {page} of {of}):"
PAGE_FILE = "From {name}"
PAGE_ASK = "key {key}, {kind}, \"{title}\", age {age}, place {place}"
PAGE_CONTINUED = ", continued"
PAGE_GOES_ON = " (this text goes on)"
PAGE_NO_TEXT = "no text beyond its title"
PAGE_EMPTY = "None of the asks left to read is still waiting on the person."
PAGE_NEXT_REVIEW = "next page: {page} (not done: read it next)"
PAGE_NEXT_ARRIVALS = "next page: {page} (not done: call attention_rank read with arrivals: true again)"
PAGE_LAST = "last page"
PAGE_NOW = "Its page now shows:"
PAGE_GONE = "No longer waiting on the person"
PAGE_NOT_YOURS = "Not yours to place"

NO_REVIEW = "No review is open for this scope. read returns the current order."
NO_PRIORITIES = (
    "No priorities file ranks this scope, so there is nothing to judge these asks against. "
    "Leave them where they are."
)
PLACE_UNCHECKED = (
    "Error: a priorities file could not be opened. Nothing was changed. "
    "Leave the item where it is; the same call can be made again another time."
)
PAGE_AHEAD = "Error: page {page} isn't one you can read yet. Leave page out to read page {next}."
PAGE_FAILED = (
    "Error: Page {page} couldn't be read: {cause}. Nothing was changed. "
    "Stop this review; the next trigger runs it again."
)
NO_ARRIVALS = "No new items since your last arrivals read."
ARRIVALS_FAILED = (
    "Error: Page {page} couldn't be read: {cause}. Nothing was changed. "
    "Leave the new items in Today; the same call reads this page again later."
)
CONTINUE_REVIEW = "Continue with read."
CONTINUE_ARRIVALS = "Continue with read with arrivals: true."

#: Added to the note on new asks, for a lead with priorities to judge them by.
ARRIVALS_NOTE = (
    "To judge them, call attention_rank read with arrivals: true. It returns your priorities, then "
    "each new item with its own text. For one that can wait under your priorities, use attention_rank "
    "place to set it in Later, with a reason. Leave the rest in Today."
)
SET_UNREAD = (
    "Error: `set` replaces the whole order, and you haven't read {pages} of this review yet. "
    "Read {them} first, or use `place` for one ask."
)

#: Where an ask sits and what put it there, said to the lead reading the page.
PLACE_DEFAULT = "Today (default)"
PLACE_PERSON_TODAY = "Today (the person put it here)"
PLACE_PERSON_BACK = "Today (the person asked to see it today)"
PLACE_PERSON_LATER = "Later (the person set this aside)"
PLACE_PERSON_UNTIL = "Later (the person set this aside until {date})"
PLACE_ASKER_LATER = "Later (waiting for its asker's date, {date})"
PLACE_ASKER_DUE = "Today (its asker's date has come, {date})"
PLACE_AGENT = "Later (its agent set this work aside and brings it back itself)"
PLACE_LEAD_LATER = "Later (you set this aside: {note})"
PLACE_LEAD_TODAY = "Today (you brought this forward: {note})"
PLACE_OTHER_LEAD_TODAY = "Today ({name} brought this forward: {note})"
