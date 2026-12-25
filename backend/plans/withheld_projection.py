"""The R14 projection for plan content crossing a project fence."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
import json
import logging
from typing import Any

from infra.local_only import reads_on_cloud, send_needs_hold
from infra.project_fence import (
    ALL, WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT, fenced_project_ids, read_caller,
)
from llm.locality import cloud_off_project_ids
from plans.current import READ_KEYS
from prompts.plan_local_only_chat import DELETED_CHAT, DELETED_CHAT_WAITS, LOCAL_ONLY_CHAT_WAITS
from prompts.plan_tools import condition_text

logger = logging.getLogger(__name__)

# These keys carry plan vocabulary rather than free-form text. Everything else
# is withheld unless it is an identifier or a timestamp.
_STATES = frozenset({
    "pending", "active", "paused", "review_requested", "accepted", "accepted_with_followup",
    "failed", "closed", "armed", "resolved", "expired", "draft", "raised", "parent_reviewed",
    "awaiting_user",  # an approval's, in Activity
})
_ENUM_VALUES = {
    **{key: _STATES for key in ("state", "prior_state", "new_state")},
    "status": _STATES | {"complete", "in_progress", "partial"},  # the last three are a cost's
    "kind": frozenset({"phase", "track", "task", "paused", "blocked", "waiting", "thread", "project_scope", "workspace_scope", "user", "external", "system", "human_review", "human_decision", "parent_agent"}),
    **{key: frozenset({"thread", "project_scope", "workspace_scope", "user", "external", "system"})
       for key in ("owner_kind", "held_by")},
    "condition": frozenset({"running", "waiting", "blocked", "paused", "ready", "review", "terminal"}),
    "condition_type": frozenset({"deadline", "dependency", "event", "milestone"}),
    "type": frozenset({"deadline", "dependency", "event", "milestone"}),
    "label_key": frozenset({"working", "needs_you", "needs_agent_input", "waiting", "finished"}),
    "tone_key": frozenset({"active", "human-review", "waiting", "complete", "failed", "closed"}),
    "liveness": frozenset({"idle", "advancing", "waiting", "blocked", "paused", "needs-review"}),
    "assignee": frozenset({"user", "coordinator", "subagent"}),
    "size": frozenset({"XS", "S", "M", "L", "XL", "XXL", "unknown"}),
    "section": frozenset({"current", "recent", "later"}),
    "severity": frozenset({"idle", "moving", "waiting", "blocked"}),
    "spawn_kind": frozenset({"delegated", "claude-code", "codex", "native"}),
}
# A page cursor and the reads a projection offers are built from ids and offsets,
# and the reader needs them verbatim to continue.
_PAGING_KEYS = READ_KEYS | {"cursor", "next_cursor"}
# Ids under names that don't say so.
_ID_KEYS = frozenset({"id", "ranked_by", "written_by", "unmet_dependencies", "attention_path"})


def _timestamp(key: str, value: str) -> bool:
    if not (key.endswith("_at") or key in {"as_of", "at", "date", "deadline", "scheduled_until", "until", "value",
                                         "open_starts"}):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def project(value: Any, key: str = "", *, words: str = WITHHELD_LOCAL_ONLY) -> Any:
    """Keep structural facts; unknown string fields are withheld by default, ``words`` in their place."""
    if isinstance(value, dict):
        return {k: project(v, k, words=words) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [project(item, key, words=words) for item in value]
    if isinstance(value, str):
        if key == "external_id":  # a document's is its file path, so it goes with the title
            return words
        if (key in _ID_KEYS or key.endswith(("_id", "_ids")) or key in _PAGING_KEYS
                or value in _ENUM_VALUES.get(key, ()) or _timestamp(key, value)):
            return value
        return words
    return value


def withheld_projects(recipient: str | None, *, db) -> frozenset[str]:
    """The Local only projects whose text is withheld from recipient."""
    return _outside(recipient, frozenset(cloud_off_project_ids(db=db)), db=db)


def _outside(recipient: str | None, local_only: frozenset[str], *, db) -> frozenset[str]:
    """Those of these Local only projects that recipient is fenced from."""
    if not local_only:
        return local_only
    fenced = fenced_project_ids(read_caller(recipient, db=db), db=db)
    return local_only if fenced is ALL else local_only & fenced


def fences_thread(
    db, recipient: str | None, owner: str | None, *, withheld: frozenset[str] | None = None,
) -> bool:
    """Whether the text's current project is Local only and fenced from recipient.

    A caller checking many owners for one recipient passes its ``withheld_projects``. A
    thread's own plan text is never across its fence, so that case reads nothing.
    """
    if owner is None or owner == recipient:
        return False
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (owner,)).fetchone()
    if row is None or row["project_id"] is None:
        return False
    project_id = str(row["project_id"])
    if withheld is None:  # only this project matters, so the reader is looked up only if it is Local only
        withheld = _outside(recipient, frozenset(cloud_off_project_ids(db=db)) & {project_id}, db=db)
    return project_id in withheld


def notice_words(db, *, recipient: str, owners: Iterable[str | None]) -> dict[str, str]:
    """Each of these owners whose own words a plan notice to ``recipient`` leaves out, and the rule that says so.

    Only ``WITHHELD_LOCAL_ONLY`` is also the text to send; for the others see ``prompts.plan_local_only_chat``.

    A notice is a message nobody typed, so a chat marked Local only is held to the rule of one it sends
    (``send_needs_hold``), and a rule that can't be read withholds its words. No reader gets a deleted chat's:
    its mark is gone, and its plan's link to a project can be wrong for a worker. Plan reads don't ask this.
    """
    asked = sorted({owner for owner in owners if owner and owner != recipient})
    if not asked:
        return {}
    withheld = withheld_projects(recipient, db=db)
    found = {str(row["id"]): dict(row) for row in db.execute(
        f"""SELECT id,project_id,local_only,model,pending_model,switch_status FROM threads
            WHERE id IN ({",".join("?" for _ in asked)},?)""", (*asked, recipient))}
    words = {owner: WITHHELD_LOCAL_ONLY if owner in found else DELETED_CHAT
             for owner in asked if owner not in found or found[owner]["project_id"] in withheld}
    # A chat Local only through its project alone has the project's rule, asked above.
    marked = [owner for owner in asked if owner not in words and found[owner]["local_only"]]
    if marked:
        try:  # One answer holds for them all: once a chat is marked, only the reader's model decides.
            if not send_needs_hold(found[marked[0]], found[recipient], db=db, emit_hold_event=False):
                return words
        except Exception:
            logger.exception("The Local only rule for a plan notice from %s to %s could not be read;"
                             " its words were withheld", ", ".join(marked), recipient)
    return words | dict.fromkeys(marked, WITHHELD_LOCAL_ONLY_CHAT)


def for_thread(value: Any, *, recipient: str | None, owner: str | None, db) -> Any:
    """Project plan content if its owner is across the recipient's fence."""
    return project(value) if fences_thread(db, recipient, owner) else value


class Withheld:
    """Whose words one agent may not read, asked once for a whole answer.

    A chat's words are withheld when its project is, or when the chat is itself marked Local only
    and its reader is on a cloud model: a message from it would wait for the person
    (``send_needs_hold``), and its ask's words are withheld from one too. An agent reads its own.
    """

    def __init__(self, recipient: str | None, *, db):
        self._recipient, self._db = recipient, db
        # No chat id is not the person here: such a caller is outside every Local only project.
        self.projects = (withheld_projects(recipient, db=db) if recipient
                         else frozenset(cloud_off_project_ids(db=db)))
        self._cloud: bool | None = None
        self._read: dict[str, str | None] = {}

    def _reads_on_cloud(self) -> bool:
        if self._cloud is None:
            reader = self._db.execute(
                "SELECT model, pending_model FROM threads WHERE id=?", (self._recipient,)).fetchone()
            self._cloud = reads_on_cloud(dict(reader) if reader else None, db=self._db)
        return self._cloud

    def chats(self, threads: Iterable[str | None]) -> dict[str, str]:
        """The withheld ones among these chats, each with the words that stand in for its own.

        A chat is looked up once. An answer with many owners passes them all here first, in one
        read, and then asks ``owner`` for each.
        """
        asked = {str(thread) for thread in threads if thread and thread != self._recipient}
        named = sorted(asked - self._read.keys())
        self._read.update(dict.fromkeys(named))
        for row in self._db.execute(
            "SELECT id, project_id, local_only FROM threads WHERE id IN (SELECT value FROM json_each(?))"
            " AND (project_id IS NOT NULL OR local_only=1)", (json.dumps(named),),
        ).fetchall() if named else ():
            if row["project_id"] in self.projects:
                self._read[str(row["id"])] = WITHHELD_LOCAL_ONLY
            elif row["local_only"] and self._reads_on_cloud():
                self._read[str(row["id"])] = WITHHELD_LOCAL_ONLY_CHAT
        return {thread: words for thread in asked if (words := self._read[thread])}

    def owner(self, kind: str | None, owner_id: str | None) -> str | None:
        """The words standing in for everything a plan's owner wrote, or None when it may be read."""
        if kind in {"project", "project_scope"}:
            return WITHHELD_LOCAL_ONLY if owner_id in self.projects else None
        return self.chats([owner_id]).get(str(owner_id)) if kind == "thread" else None

    def unknown_chat(self) -> str | None:
        """The words standing in for a text whose chat can't be found, or None when no Local only rule holds this reader."""
        if self.projects:
            return WITHHELD_LOCAL_ONLY
        return WITHHELD_LOCAL_ONLY_CHAT if self._reads_on_cloud() else None


#: The words standing in for documents (by artifact id or file path) in a project the reader is outside of.
DocumentWords = Callable[[set[str]], dict[str, str]]


def no_documents(_references: set[str]) -> dict[str, str]:
    return {}


#: The parts of a row that quote whoever ranked or placed it: the part, its writer's id, its text.
_REASONS = (("rank", "ranked_by", "reason"), ("place_reason", "written_by", "note"))


def for_activity(
    rows: list[dict], *, recipient: str | None, db, documents: DocumentWords = no_documents,
) -> list[dict]:
    """Activity rows as recipient may read them, in the same order.

    A row is withheld with the chat or project that asked, or with the document it is about. It keeps
    its key, kind, age and position, so its reader can still order it. A readable row can carry another
    chat's words: why it is ranked or placed where it is, or who replied. Only those are withheld then.
    """
    withheld = Withheld(recipient, db=db)
    held = _held_chats(rows, db=db)
    projects = _asking_projects(rows, withheld, db=db)
    chats = withheld.chats([*(row["source"]["thread_id"] for row in rows),
                            *(thread for pair in held.values() for thread in pair),
                            *((row.get(part) or {}).get(by) for row in rows for part, by, _ in _REASONS)])
    places = documents({ref for row in rows for ref in _row_documents(row)})
    agents = _document_agents(rows, withheld, db=db)
    out = []
    for row in rows:
        writers = (row["source"]["thread_id"], *held.get(row["key"], ()))
        words = (projects.get(row["key"]) or next((chats[thread] for thread in writers if thread in chats), None)
                 or next((places[ref] for ref in _row_documents(row) if ref in places), None))
        if words is not None:
            row = _withheld_row(row, words)
        else:
            if hidden := agents.get(row["key"]):
                named = [hidden.get(label, label) for label in row["detail"]["agents"]]
                row = {**row, "detail": {**row["detail"], "agents": named}}
            for part, by, text in _REASONS:
                if words := chats.get(str((row.get(part) or {}).get(by))):
                    row = {**row, part: {**row[part], text: words}}
        out.append(row)
    return out


def _asking_projects(rows: list[dict], withheld: Withheld, *, db) -> dict[str, str]:
    """The reviews a withheld project's own plan asked for: such a plan has no chat for the row to name."""
    asks = {row["key"]: row["detail"]["hold_ids"] for row in rows
            if row["kind"] == "review" and row["source"]["thread_id"] is None}
    owners = owners_of_asks([hold for holds in asks.values() for hold in holds], db=db)
    found = {key: next(filter(None, (withheld.owner(*owners[hold]) for hold in holds if hold in owners)), None)
             for key, holds in asks.items()}
    return {key: words for key, words in found.items() if words}


def owners_of_asks(hold_ids: list[str], *, db) -> dict[str, tuple[str, str]]:
    """The plan owner behind each hold an attention row lists."""
    return {str(row["id"]): (row["owner_kind"], row["owner_id"]) for row in db.execute(
        "SELECT h.id, p.owner_kind, p.owner_id FROM plan_node_holds h JOIN plan_nodes n ON n.id=h.node_id"
        " JOIN plans p ON p.id=n.plan_id WHERE h.id IN (SELECT value FROM json_each(?))", (json.dumps(hold_ids),),
    ).fetchall()} if hold_ids else {}


def _held_chats(rows: list[dict], *, db) -> dict[str, tuple[str, str]]:
    """Each held message's writer, which may be a worker under the chat its row names, and its reader."""
    keys = [row["key"] for row in rows if row["key"].startswith("held-reply:")]
    return {f"held-reply:{row['id']}": (row["sender_thread_id"], row["recipient_thread_id"]) for row in db.execute(
        "SELECT id, sender_thread_id, recipient_thread_id FROM held_replies"
        " WHERE id IN (SELECT substr(value, 12) FROM json_each(?))", (json.dumps(keys),),
    ).fetchall()} if keys else {}


def _row_documents(row: dict) -> set[str]:
    """The documents a row is about: artifact ids, and a draft's file path."""
    detail, opened = row.get("detail") or {}, row.get("open") or {}
    return {str(ref) for ref in (detail.get("artifact_id"), detail.get("comment_artifact_id"),
                                 opened.get("artifact_id"), opened.get("path")) if ref}


def _document_agents(rows: list[dict], withheld: Withheld, *, db) -> dict[str, dict[str, str]]:
    """Per document row, the names of withheld chats that replied on it, each with its stand-in."""
    documents = {row["detail"]["artifact_id"]: row["key"] for row in rows if row["kind"] == "document"}
    if not documents:
        return {}
    authors = db.execute(
        "SELECT DISTINCT c.artifact_id, t.id, t.title FROM doc_comments c JOIN threads t ON t.id=c.author_thread_id"
        " WHERE c.artifact_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(documents)),),
    ).fetchall()
    chats = withheld.chats(author["id"] for author in authors)
    named: dict[str, dict[str, str]] = {}
    for author in authors:
        if author["id"] in chats:
            named.setdefault(documents[author["artifact_id"]], {})[author["title"]] = chats[author["id"]]
    return named


def _withheld_row(row: dict, words: str) -> dict:
    kept = {key: row[key] for key in ("key", "kind", "renderer", "place") if key in row}
    if row.get("external_id") and row["key"].endswith(str(row["external_id"])):
        kept["external_id"] = row["external_id"]  # an id the key already gives, not a file path
    return {**project(row, words=words), **kept}


def dependencies(facts: dict, *, recipient: str | None, plan_owner: str | None, db) -> None:
    """Withhold foreign prerequisite text inside an otherwise visible plan."""
    withheld = withheld_projects(recipient, db=db)
    if fences_thread(db, recipient, plan_owner, withheld=withheld):
        return  # The complete plan is projected at the read boundary.
    for node in facts["nodes"]:
        for cause in node.get("execution", {}).get("causes", []):
            if cause.get("reason_key") not in {"dependency", "dependency_failed"}:
                continue
            reason = cause.get("reason")
            if reason and fences_thread(db, recipient, cause.get("owner_id"), withheld=withheld):
                cause["reason"] = project(reason)
                if node.get("status_reason") == reason:
                    node["status_reason"] = project(reason)
                if node["execution"].get("primary_reason") == reason:
                    node["execution"]["primary_reason"] = project(reason)


def admission_result(result: dict, *, recipient: str, plan_id: str, db) -> None:
    """Project foreign dependency reasons in a mutation's admission result."""
    execution = result.get("admission")
    if not isinstance(execution, dict):
        return
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    owner = row["owner_id"] if row is not None and row["owner_kind"] == "thread" else None
    dependencies({"nodes": [{"execution": execution}]}, recipient=recipient, plan_owner=owner, db=db)


def wake_next(block: dict, *, recipient: str, plan_id: str, db, sent: bool = False) -> dict:
    """Remove prerequisite reasons the recipient may not have from its next-work block.

    ``sent`` is a block inside a notice (``notice_words``); otherwise it answers the reader's own call.
    """
    from plans import admission

    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is not None and row["owner_kind"] == "thread" and fences_thread(db, recipient, row["owner_id"]):
        return block  # The wake writer projects the entire source plan.
    waits = []
    for item in block.get("open_tasks", []):
        if not item.get("id") or not item.get("wait"):
            continue
        execution = admission.project(item["id"], db=db)
        waits += [(item, execution["condition"], cause) for cause in execution.get("causes", [])
                  if cause.get("reason_key") in {"dependency", "dependency_failed"}
                  and cause.get("reason") == execution.get("primary_reason")]
    owners = {cause.get("owner_id") for _item, _condition, cause in waits}
    if sent:
        words = notice_words(db, recipient=recipient, owners=owners)
    else:
        words = {owner: WITHHELD_LOCAL_ONLY for owner in owners if fences_thread(db, recipient, owner)}
    for item, condition, cause in waits:
        stand_in = words.get(cause.get("owner_id"))
        if stand_in in {WITHHELD_LOCAL_ONLY_CHAT, DELETED_CHAT}:
            by_key = DELETED_CHAT_WAITS if stand_in == DELETED_CHAT else LOCAL_ONLY_CHAT_WAITS
            stand_in = by_key[cause["reason_key"]]
        if stand_in:
            item["wait"] = stand_in if stand_in == WITHHELD_LOCAL_ONLY else condition_text(condition, stand_in)
    return block


def notice(summary: str, details: dict, *, parent_plan_id: str, db) -> tuple[str, dict]:
    """Project a worker notice at its receiving parent's boundary."""
    parent = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (parent_plan_id,)).fetchone()
    worker = details.get("worker_thread_id")
    if parent is None or parent["owner_kind"] != "thread" or not worker:
        return summary, details
    if fences_thread(db, str(parent["owner_id"]), worker):
        return project(summary), project(details)
    return summary, details


def for_plan(value: Any, *, recipient: str | None, plan_id: str | None, db, node_id: str | None = None) -> Any:
    """Project content from a plan for its wake recipient."""
    if node_id is not None:
        node = db.execute("SELECT plan_id FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
        if node is not None:
            plan_id = node["plan_id"]
    if plan_id is None:
        return value
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is None or row["owner_kind"] != "thread":
        return value
    return for_thread(value, recipient=recipient, owner=row["owner_id"], db=db)


def wake_content(content: str, *, recipient: str, plan_id: str, db) -> str:
    """Project a wake's prose and structured JSON tail, retaining actionable IDs."""
    row = db.execute("SELECT owner_kind,owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if row is None or row["owner_kind"] != "thread" or not fences_thread(db, recipient, row["owner_id"]):
        return content
    lines = content.splitlines()
    try:
        tail = json.loads(lines[-1])
    except (IndexError, ValueError):
        return project(content)
    if not isinstance(tail, dict):
        return project(content)
    return f"{project('text')}\n{json.dumps(project(tail), sort_keys=True)}"
