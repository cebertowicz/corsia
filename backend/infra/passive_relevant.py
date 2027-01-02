"""The journal rows one thread is owed on a digest, read in one bounded statement."""

from __future__ import annotations

import json
import logging
import sqlite3

from infra.passive_digest import DETAIL_LIMIT

log = logging.getLogger(__name__)


def agent_roster_scope_id(user_id: str, project_id: str | None) -> str:
    """Return the exact workspace or project roster subscription key."""
    scope = f"project:{project_id}" if project_id else "workspace"
    return f"user:{user_id}:{scope}"


def corsia_agent_contact_scope_id(user_id: str) -> str:
    """Return the key every caller of a user reads for CORSIA agent contact changes."""
    return f"user:{user_id}:corsia-agent-contact"


# The artifact changes only a reviewer with an open request hears about; a
# registration (owner or follower) never earns a line for them. content_edited:
# the owner already hears another writer's edit through its ownership rows.
# comment.created: feedback_comments.recipients() wakes the owner, tagged agents
# and agents on the thread, and nobody else is told.
REVIEWER_CHANGE_KINDS = ("comment.created", "content_edited")

# What a thread is owed, one entry for each kind of row the general read covers: which of the
# kind's rows, and the ids they can be looked up by. The read reaches rows both ways, so both are
# built from this one table; an entry's ids must take in every row its condition accepts.
_REGISTERED = (
    "EXISTS (SELECT 1 FROM artifact_registrations AS registration "
    "WHERE registration.artifact_id=change.object_id AND registration.parent_thread_id=:thread)"
)
# The distinct ids of a kind every thread is owed, one index seek each, so the rows of that kind
# a thread has already read are not visited.
_EVERY_ID = (
    "WITH RECURSIVE shared(id) AS ("
    " SELECT MIN(object_id) FROM context_change_journal WHERE object_kind='{kind}'"
    " UNION ALL SELECT (SELECT MIN(object_id) FROM context_change_journal"
    "  WHERE object_kind='{kind}' AND object_id>shared.id) FROM shared WHERE shared.id IS NOT NULL"
    ") SELECT id FROM shared WHERE id IS NOT NULL"
)
OWED_ROWS = {
    "artifact": (
        f"((change.change_kind NOT IN (:reviewer_kind_1,:reviewer_kind_2) AND {_REGISTERED})"
        " OR (change.change_kind IN (:reviewer_kind_1,:reviewer_kind_2) AND EXISTS ("
        "  SELECT 1 FROM json_each(:watched) AS watch "
        "  WHERE json_extract(watch.value,'$.id')=change.object_id "
        "  AND julianday(change.created_at)>=julianday(json_extract(watch.value,'$.since')))))",
        "SELECT artifact_id AS id FROM artifact_registrations WHERE parent_thread_id=:thread"
        " UNION SELECT json_extract(watch.value,'$.id') FROM json_each(:watched) AS watch",
    ),
    # An input held while the agent was paused is read with the notes addressed to it.
    "plan": (
        "change.change_kind<>'held' AND EXISTS (SELECT 1 FROM plans WHERE plans.id=change.object_id "
        "AND plans.owner_kind='thread' AND plans.owner_id=:thread)",
        "SELECT id FROM plans WHERE owner_kind='thread' AND owner_id=:thread",
    ),
    "project_context": ("change.object_id=:project", "SELECT :project AS id"),
    "workspace_context": ("1", _EVERY_ID.format(kind="workspace_context")),
    "global_context": ("1", _EVERY_ID.format(kind="global_context")),
    "agent_roster": (
        "(change.object_id=:roster OR change.object_id=:contact)",
        "SELECT :roster AS id UNION SELECT :contact",
    ),
}
_MISSED_ROWS = "context_change_journal AS change WHERE "
_OWN_OBJECT_ROWS = (
    "("
    + " UNION ALL ".join(f"SELECT '{kind}' AS kind, id FROM ({ids})" for kind, (_, ids) in OWED_ROWS.items())
    + ") AS object CROSS JOIN context_change_journal AS change "
    "WHERE change.object_kind=object.kind AND change.object_id=object.id AND "
)
# ``+object_kind`` keeps the missed-rows read on the seq range. Production never runs
# ANALYZE, and without it the planner walks every artifact and plan row the journal ever had.
_OWED_READ_SQL = (
    f"SELECT change.*, change.object_kind='artifact' AND NOT {_REGISTERED} AS review_row FROM {{source}}"
    "change.seq>:after AND change.seq<=:through "
    "AND (change.actor_thread_id IS NULL OR change.actor_thread_id<>:thread) AND ("
    + " OR ".join(f"(+change.object_kind='{kind}' AND {owed})" for kind, (owed, _) in OWED_ROWS.items())
    + ") ORDER BY change.seq DESC LIMIT :rows"
)

# The newest missed rows are always walked, whoever they concern. The read asks for
# ``DETAIL_LIMIT + 1`` = 101 rows, so 2,000 fill it by themselves when one row in nineteen is owed
# (one in twenty leaves it a row short), and a thread that is caught up looks nothing else up. It
# bounds no digest: the read goes on to the oldest missed row until it has enough.
_ROWS_WALKED = 2_000
# How much longer each stretch of the journal is than the newer one before it. A looked-up stretch
# seeks each of the thread's objects once, so ten reaches back 22 million rows in four of them.
_STRETCH_GROWTH = 10


def _owed_rows(db: sqlite3.Connection, values: dict, *, after: int, through: int, limit: int) -> list[sqlite3.Row]:
    """The newest ``limit`` rows the thread is owed. Runs under the write lock each input is admitted in.

    Walking stops at the row that fills the digest, but for a thread that was quiet for weeks and is
    owed little it goes through millions of rows. Looking up the thread's own objects skips everyone
    else's rows, but pays a seek for every document it has before it returns one row. So it goes back
    in longer and longer stretches, walking until it has walked as many rows as the thread has
    documents and looking up from then on, and stops once it has enough.
    """
    found: list[sqlite3.Row] = []
    head, stretch, source = through, _ROWS_WALKED, _MISSED_ROWS
    while through > after and len(found) < limit:
        start = max(after, through - stretch)
        if source is _MISSED_ROWS and through < head:
            more_documents_than_rows_walked = db.execute(
                "SELECT 1 FROM artifact_registrations WHERE parent_thread_id=? LIMIT 1 OFFSET ?",
                (values["thread"], head - through),
            ).fetchone()
            source = _MISSED_ROWS if more_documents_than_rows_walked else _OWN_OBJECT_ROWS
        found += db.execute(
            _OWED_READ_SQL.format(source=source),
            {**values, "after": start, "through": through, "rows": limit - len(found)},
        ).fetchall()
        through, stretch = start, stretch * _STRETCH_GROWTH
    return found


# One journal row per connected-app state change, however many chats it reaches.
# ``app`` steps through the distinct app ids in the journal, one index seek each
# (a removed app has no other record), and each app's missed rows are then a range
# of idx_context_changes_object. So the read costs what the chat missed about apps:
# neither the app rows it has read nor the other kinds it missed are visited, and
# both run to millions. No LIMIT here: which rows concern the chat is decided per
# row, so a busy app the chat cannot use must not push a note it is owed out of the
# window before that decision. What the chat keeps is cut by the digest's own
# detail limit.
APP_NOTE_READ_SQL = (
    "WITH RECURSIVE app(id) AS ("
    " SELECT MIN(object_id) FROM context_change_journal WHERE object_kind='connected_app'"
    " UNION ALL"
    " SELECT (SELECT MIN(object_id) FROM context_change_journal"
    "  WHERE object_kind='connected_app' AND object_id>app.id)"
    " FROM app WHERE app.id IS NOT NULL"
    ") SELECT change.* FROM app CROSS JOIN context_change_journal AS change "
    "WHERE change.object_kind='connected_app' AND change.object_id=app.id "
    "AND change.seq>? AND change.seq<=? "
    "AND (change.actor_thread_id IS NULL OR change.actor_thread_id<>?) "
    "ORDER BY change.seq DESC"
)

# The reach snapshots an app row carries for deciding concern. They stay in the
# journal; a note handed to a chat never carries them.
REACH_DETAIL_KEYS = ("reach_before", "reach_after")


def _concerns_thread(
    db: sqlite3.Connection, details: dict, *, thread_id: str, snapshots: dict
) -> bool:
    """Apply the availability rule one app row's snapshots carry to this chat.

    Without a ``before`` snapshot the chat is reached by ``after``; with one,
    the chat's reachability differs between the two. An unreadable snapshot
    raises, so the row concerns nobody whichever of the two it is.
    """
    from connections.app_reach import _reach_reaches_thread, normalize_reach

    def snapshot(key: str):
        """One snapshot key's reach, parsed once per distinct value per call."""
        raw = details.get(key)
        if raw is None:
            return None
        cache_key = (key, json.dumps(raw, sort_keys=True))
        if cache_key not in snapshots:
            snapshots[cache_key] = normalize_reach(raw)
        return snapshots[cache_key]

    def reaches(reach) -> bool:
        """Whether this reach reaches this chat, resolved once per snapshot per call."""
        if reach is None:
            return False
        cache_key = ("reaches", json.dumps(reach.as_dict(), sort_keys=True))
        if cache_key not in snapshots:
            snapshots[cache_key] = _reach_reaches_thread(reach, thread_id, db=db)
        return bool(snapshots[cache_key])

    before = snapshot(REACH_DETAIL_KEYS[0])
    after = snapshot(REACH_DETAIL_KEYS[1])
    if REACH_DETAIL_KEYS[0] not in details:
        return reaches(after)
    return reaches(before) != reaches(after)


def _connected_app_notes(
    db: sqlite3.Connection, rows: list[sqlite3.Row], *, thread_id: str
) -> list[dict]:
    """The newest connected-app row that concerns this chat, per app.

    Rows arrive newest first. An older row can concern a chat when a newer one
    does not (an app removed from its project, then reconnected), so each app
    keeps scanning until a row concerns the chat or its rows run out. A row that
    can't be read is logged and passed over the same way. Each winner is handed on
    looking like a row addressed to the chat, without the reach snapshots, so the
    note text, event details and collapsing stay as they are for a per-chat row.
    """
    snapshots: dict = {}
    decided: set[str] = set()
    passed_over: set[str] = set()  # details that don't concern this chat; an app repeats the same few
    winners: dict[str, dict] = {}
    distinct = {row["object_id"] for row in rows}
    for row in rows:
        app_id = row["object_id"]
        text = row["details_json"] or "{}"
        if app_id in decided or text in passed_over:
            continue
        try:
            details = json.loads(text)
            if not isinstance(details, dict):
                raise ValueError("details are not an object")
            concerns = _concerns_thread(db, details, thread_id=thread_id, snapshots=snapshots)
        except (TypeError, ValueError) as exc:
            log.warning("connected-app journal row %s can't be read, so it notifies no chat: %s", row["seq"], exc)
            concerns = False
        if not concerns:
            passed_over.add(text)
        else:
            winners[app_id] = {
                "seq": row["seq"],
                "object_kind": "thread_context",
                "object_id": thread_id,
                "change_kind": row["change_kind"],
                "summary": row["summary"],
                "created_at": row["created_at"],
                "details_json": json.dumps(
                    {k: v for k, v in details.items() if k not in REACH_DETAIL_KEYS},
                    sort_keys=True,
                ),
            }
            decided.add(app_id)
        if len(decided) == len(distinct):
            break
    return list(winners.values())


def _addressed_notes(
    db: sqlite3.Connection, *, thread_id: str, after: int, through: int
) -> list[sqlite3.Row | dict]:
    """What is told to this thread alone, newest first: the notes addressed to it, the
    inputs held while it was paused, and the app rows that concern it."""
    notes = db.execute(
        "SELECT change.*, 0 AS review_row FROM ("
        " SELECT 'thread_context' AS kind, :thread AS id"
        " UNION ALL SELECT 'plan', id FROM plans WHERE owner_kind='thread' AND owner_id=:thread"
        ") AS own CROSS JOIN context_change_journal AS change "
        "WHERE change.object_kind=own.kind AND change.object_id=own.id "
        "AND (own.kind='thread_context' OR change.change_kind='held') "
        "AND change.seq>:after AND change.seq<=:through "
        "AND (change.actor_thread_id IS NULL OR change.actor_thread_id<>:thread) "
        "ORDER BY change.seq DESC LIMIT :rows",
        {"thread": thread_id, "after": after, "through": through, "rows": DETAIL_LIMIT + 1},
    ).fetchall()
    return sorted(
        [
            *notes,
            *_connected_app_notes(
                db,
                db.execute(APP_NOTE_READ_SQL, (after, through, thread_id)).fetchall(),
                thread_id=thread_id,
            ),
        ],
        key=lambda row: row["seq"],
        reverse=True,
    )


def relevant_changes(
    db: sqlite3.Connection,
    *,
    thread_id: str,
    user_id: str,
    project_id: str | None,
    after: int,
    through: int,
    watched: dict[str, str] | None = None,
) -> tuple[list[sqlite3.Row | dict], bool]:
    """The journal rows this thread is owed, newest first, and whether more were cut.

    Notes addressed to the thread and inputs held while it was paused are read
    apart from the rest so a busy document can never push one out of the window:
    neither is offered again. Connected-app rows are reduced here to the ones that
    concern this thread and ride with those notes, so they count against the same
    limit and the same overflow flag.
    """
    from infra.reviewer_watch import watch_json

    notes = _addressed_notes(db, thread_id=thread_id, after=after, through=through)
    kept = notes[:DETAIL_LIMIT]
    others = _owed_rows(
        db,
        {
            "thread": thread_id,
            "reviewer_kind_1": REVIEWER_CHANGE_KINDS[0],
            "reviewer_kind_2": REVIEWER_CHANGE_KINDS[1],
            "watched": watch_json(watched or {}),
            "project": project_id,
            "roster": agent_roster_scope_id(user_id, project_id),
            "contact": corsia_agent_contact_scope_id(user_id),
        },
        after=after,
        through=through,
        limit=DETAIL_LIMIT + 1,
    )
    room = DETAIL_LIMIT - len(kept)
    overflow = len(notes) > DETAIL_LIMIT or len(others) > room
    rows = sorted([*kept, *others[:room]], key=lambda row: row["seq"], reverse=True)
    return rows, overflow


def latest_plan_status(db: sqlite3.Connection, thread_id: str, *, after: int, through: int) -> sqlite3.Row | None:
    """The newest unseen status of the thread's own plan, for a digest that had to cut rows.

    An unchanged status is never journaled again, so one the cut dropped would never be offered again.
    """
    from plans.public import STATUS_CHANGE_KIND

    return db.execute(
        "SELECT change.* FROM plans CROSS JOIN context_change_journal AS change "
        "WHERE plans.owner_kind='thread' AND plans.owner_id=? "
        "AND change.object_kind='plan' AND change.object_id=plans.id AND change.change_kind=? "
        "AND change.seq>? AND change.seq<=? ORDER BY change.seq DESC LIMIT 1",
        (thread_id, STATUS_CHANGE_KIND, after, through),
    ).fetchone()
