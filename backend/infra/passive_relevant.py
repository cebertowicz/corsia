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
    """Return the project-agent subscription key for a CORSIA agent."""
    return f"user:{user_id}:corsia-agent-contact"


# The artifact changes only a reviewer with an open request hears about; a
# registration (owner or follower) never earns a line for them. content_edited:
# the owner already hears another writer's edit through its ownership rows.
# comment.created: feedback_comments.recipients() wakes the owner, tagged agents
# and agents on the thread, and nobody else is told.
REVIEWER_CHANGE_KINDS = ("comment.created", "content_edited")

# Two ways to reach the same rows, for the one read in ``relevant_changes`` that covers
# several kinds. It runs under the write lock each input is admitted in, so it takes
# whichever is shorter: every row the thread missed, or the missed rows of each object the
# thread can be owed news of. The first alone walks millions of rows for a thread that was
# quiet for weeks; the second alone looks up every document a busy thread ever registered
# to find the few rows it missed. ``shared`` steps through the distinct shared-context ids,
# one index seek each, so the shared-context rows a thread has already read are not visited.
_MISSED_ROWS = "context_change_journal AS change WHERE "
_OWN_OBJECT_ROWS = (
    "("
    " WITH RECURSIVE shared(kind,id) AS ("
    "  SELECT column1, (SELECT MIN(object_id) FROM context_change_journal WHERE object_kind=column1)"
    "  FROM (VALUES ('workspace_context'), ('global_context'))"
    "  UNION ALL"
    "  SELECT kind, (SELECT MIN(object_id) FROM context_change_journal"
    "   WHERE object_kind=shared.kind AND object_id>shared.id)"
    "  FROM shared WHERE shared.id IS NOT NULL"
    " )"
    " SELECT 'artifact' AS kind, artifact_id AS id FROM artifact_registrations WHERE parent_thread_id=:thread"
    " UNION SELECT 'artifact', json_extract(watch.value,'$.id') FROM json_each(:watched) AS watch"
    " UNION SELECT 'plan', id FROM plans WHERE owner_kind='thread' AND owner_id=:thread"
    " UNION SELECT kind, id FROM shared WHERE id IS NOT NULL"
    " UNION VALUES ('project_context',:project), ('agent_roster',:roster), ('agent_roster',:contact)"
    ") AS object CROSS JOIN context_change_journal AS change "
    "WHERE change.object_kind=object.kind AND change.object_id=object.id AND "
)


def _own_objects_are_fewer(db: sqlite3.Connection, thread_id: str, missed: int) -> bool:
    """Whether the thread has registered fewer documents than the ``missed`` rows it has to catch up on."""
    counted = db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM artifact_registrations WHERE parent_thread_id=? LIMIT ?)",
        (thread_id, max(missed, 0)),
    ).fetchone()[0]
    return counted < missed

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
    """Notes addressed to the thread plus the app rows that concern it, newest first."""
    notes = db.execute(
        "SELECT *, 0 AS review_row FROM context_change_journal AS change "
        "WHERE change.seq>? AND change.seq<=? "
        "AND (change.actor_thread_id IS NULL OR change.actor_thread_id<>?) "
        "AND change.object_kind='thread_context' AND change.object_id=? "
        "ORDER BY change.seq DESC LIMIT ?",
        (after, through, thread_id, thread_id, DETAIL_LIMIT + 1),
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

    Notes addressed to the thread are read apart from the rest so a busy
    document can never push one out of the window. Connected-app rows are
    reduced here to the ones that concern this thread and ride with those
    notes, so they count against the same limit and the same overflow flag.
    """
    from infra.reviewer_watch import watch_json

    notes = _addressed_notes(db, thread_id=thread_id, after=after, through=through)
    kept = notes[:DETAIL_LIMIT]
    source = _OWN_OBJECT_ROWS if _own_objects_are_fewer(db, thread_id, through - after) else _MISSED_ROWS
    # ``+object_kind`` keeps the missed-rows read on the seq range. Production never runs
    # ANALYZE, and without it the planner walks every artifact and plan row the journal ever had.
    others = db.execute(
        "SELECT change.*, change.object_kind='artifact' AND NOT EXISTS ("
        " SELECT 1 FROM artifact_registrations AS owner "
        " WHERE owner.artifact_id=change.object_id AND owner.parent_thread_id=:thread"
        f") AS review_row FROM {source}"
        "change.seq>:after AND change.seq<=:through "
        "AND (change.actor_thread_id IS NULL OR change.actor_thread_id<>:thread) "
        "AND ("
        " (+change.object_kind='artifact' "
        "  AND change.change_kind NOT IN (:reviewer_kind_1,:reviewer_kind_2) AND EXISTS ("
        "  SELECT 1 FROM artifact_registrations AS registration "
        "  WHERE registration.artifact_id=change.object_id "
        "  AND registration.parent_thread_id=:thread))"
        " OR (+change.object_kind='artifact' "
        "  AND change.change_kind IN (:reviewer_kind_1,:reviewer_kind_2) AND EXISTS ("
        "  SELECT 1 FROM json_each(:watched) AS watch "
        "  WHERE json_extract(watch.value,'$.id')=change.object_id "
        "  AND julianday(change.created_at)>=julianday(json_extract(watch.value,'$.since'))))"
        " OR (+change.object_kind='plan' AND EXISTS ("
        "  SELECT 1 FROM plans WHERE plans.id=change.object_id "
        "  AND plans.owner_kind='thread' AND plans.owner_id=:thread))"
        " OR (+change.object_kind='project_context' AND change.object_id=:project)"
        " OR +change.object_kind IN ('workspace_context', 'global_context')"
        " OR (+change.object_kind='agent_roster' AND ("
        "  change.object_id=:roster OR (change.object_id=:contact AND :project IS NOT NULL)"
        " ))"
        ") ORDER BY change.seq DESC LIMIT :rows",
        {
            "thread": thread_id,
            "after": after,
            "through": through,
            "reviewer_kind_1": REVIEWER_CHANGE_KINDS[0],
            "reviewer_kind_2": REVIEWER_CHANGE_KINDS[1],
            "watched": watch_json(watched or {}),
            "project": project_id,
            "roster": agent_roster_scope_id(user_id, project_id),
            "contact": corsia_agent_contact_scope_id(user_id),
            "rows": DETAIL_LIMIT + 1,
        },
    ).fetchall()
    room = DETAIL_LIMIT - len(kept)
    overflow = len(notes) > DETAIL_LIMIT or len(others) > room
    rows = sorted([*kept, *others[:room]], key=lambda row: row["seq"], reverse=True)
    return rows, overflow
