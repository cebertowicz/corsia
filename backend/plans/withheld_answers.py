"""Plan answers as one agent may read them, with other chats' withheld words taken out.

The person's plan pane and an agent's API call are served by the same routes. This runs on the
agent's copy of an answer only (``tools.conductor_api_words``), so the person's never passes here.

A plan whose owner is withheld from the reader keeps its ids, states, counts and times. A plan the
reader may read can still quote a withheld chat: a worker's name, what it needs, the task a step
waits for, a linked document, or the intent it was given. Each such part names the chat or the
document by id beside its words, and that part alone is withheld.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from typing import Any

from core.thread_identity import root_visible_thread_ids
from plans import operator_intent
from plans.withheld_projection import DocumentWords, Withheld, project

_CHAT_KEYS = ("thread_id", "child_thread_id", "executor_thread_id")
_INTENT_TEXT = ("intent", "intent_parent_title", "intent_owner_name", "intent_run_title")
#: What a node says in its own fields about a chat or document it names in another.
_QUOTING_TEXT = ("status_reason", "evidence", "wait")


def _chats_named(value: dict) -> Iterator[str]:
    yield from (str(value[key]) for key in _CHAT_KEYS if value.get(key))
    if value.get("kind") == "thread" and value.get("id"):
        yield str(value["id"])
    if value.get("owner_kind") == "thread" and value.get("owner_id"):
        yield str(value["owner_id"])


def _documents_named(value: dict) -> Iterator[str]:
    if value.get("artifact_id"):
        yield str(value["artifact_id"])
    if "external_id" in value and value.get("id"):
        yield str(value["id"])


def _dicts(value: Any) -> Iterator[dict]:
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _dicts(item)


class PlanWords:
    """One answer's withheld chats and documents, read in one batch and applied to its parts."""

    def __init__(self, answer: Any, *, withheld: Withheld, documents: DocumentWords, db):
        self._withheld, self._db = withheld, db
        named = list(_dicts(answer))
        self._chats = withheld.chats(chat for value in named for chat in _chats_named(value))
        self._documents = documents({ref for value in named for ref in _documents_named(value)})

    def _words(self, value: dict) -> str | None:
        return (next((self._chats[chat] for chat in _chats_named(value) if chat in self._chats), None)
                or next((self._documents[ref] for ref in _documents_named(value) if ref in self._documents), None))

    def parts(self, value: Any, hits: list[str]) -> Any:
        """``value`` with every part that names a withheld chat or document withheld; ``hits`` gets their words."""
        if isinstance(value, dict):
            if words := self._words(value):
                hits.append(words)
                return project(value, words=words)
            return {key: self.parts(item, hits) for key, item in value.items()}
        if isinstance(value, list):
            return [self.parts(item, hits) for item in value]
        return value

    def node(self, node: dict, intents: dict[str, str], held: dict[str, str] | None = None) -> dict:
        """One node of a plan the reader may read; ``held`` gets its words when what it waits for is withheld."""
        hits: list[str] = []
        out = self.parts(node, hits)
        if hits:
            out.update({key: project(out[key], words=hits[0]) for key in _QUOTING_TEXT if key in out})
            if isinstance(out.get("execution"), dict):
                out["execution"]["primary_reason"] = project(out["execution"].get("primary_reason"), words=hits[0])
        if words := intents.get(str(node["id"])):
            out.update({key: project(out.get(key), words=words) for key in _INTENT_TEXT})
        if held is not None and hits and any(out.get(key) != node.get(key) for key in ("execution", "wait")):
            held[str(node["id"])] = hits[0]
        return out

    def intents(self, node_ids: list[str]) -> dict[str, str]:
        """The nodes whose intent another, withheld plan wrote."""
        found = {}
        named = operator_intent.owners(node_ids, db=self._db)
        self._withheld.chats(owner_id for owners in named.values() for kind, owner_id in owners if kind == "thread")
        for node_id, owners in named.items():
            if words := next(filter(None, (self._withheld.owner(*owner) for owner in sorted(owners))), None):
                found[node_id] = words
        return found

    def plan(self, entry: dict, intents: dict[str, str]) -> dict:
        """One presented plan: withheld whole with its owner, else only where it quotes another chat."""
        plan = entry["plan"]
        if words := self._withheld.owner(plan["owner_kind"], plan["owner_id"]):
            return project(entry, words=words)
        nodes = entry.get("nodes", [])
        hits: list[str] = []
        out = self.parts({key: value for key, value in entry.items() if key != "nodes"}, hits)
        if "nodes" in entry:
            held: dict[str, str] = {}
            out["nodes"] = [self.node(node, intents, held) for node in nodes]
            self._rolled_up_waits(out, held)
        return out

    @staticmethod
    def _rolled_up_waits(entry: dict, held: dict[str, str]) -> None:
        """A branch and the plan's header repeat the soonest wait beneath them, whoever it names."""
        by_id = {str(node["id"]): node for node in entry["nodes"]}
        for node_id, words in held.items():
            above = by_id.get(str(by_id[node_id]["parent_id"]))
            while above is not None:
                if above.get("wait") and str(above["id"]) not in held:
                    above["wait"] = project(above["wait"], words=words)
                above = by_id.get(str(above["parent_id"]))
            if entry["display"].get("wait"):
                entry["display"]["wait"] = project(entry["display"]["wait"], words=words)


def envelope(answer: dict, *, recipient: str | None, documents: DocumentWords, db) -> dict:
    """A plan pane or Activity index answer: its target and each of its plans."""
    withheld = Withheld(recipient, db=db)
    words = PlanWords(answer, withheld=withheld, documents=documents, db=db)
    target = answer["target"]
    hidden = withheld.owner(target["kind"], target["id"])
    intents = words.intents([str(node["id"]) for entry in answer["plans"] for node in entry.get("nodes", [])])
    return {**answer, "target": {**target, "label": hidden} if hidden else target,
            "plans": [words.plan(entry, intents) for entry in answer["plans"]]}


def of_plan(answer: dict, *, plan_id: str, recipient: str | None, documents: DocumentWords, db) -> dict:
    """An answer about one plan named by id: a folded page, a node's place, or one node."""
    withheld = Withheld(recipient, db=db)
    words = PlanWords(answer, withheld=withheld, documents=documents, db=db)
    plan = db.execute("SELECT owner_kind, owner_id FROM plans WHERE id=?", (plan_id,)).fetchone()
    if plan is None:
        raise LookupError("the answered plan is gone")  # nothing to judge it by, so nothing is returned
    if hidden := withheld.owner(plan["owner_kind"], plan["owner_id"]):
        out = project(answer, words=hidden)
        for was, now in ((answer, out), (answer.get("page") or {}, out.get("page") or {})):
            if "parent" in was:
                now["parent"] = was["parent"]  # a node id or "root", which the next page is asked for by
        return out
    if "execution" in answer:
        return words.node(answer, words.intents([str(answer["id"])]))
    return words.parts(answer, [])


def thread_states(answer: dict, *, recipient: str | None, documents: DocumentWords, db) -> dict:
    """The chat list's rows, keyed by chat: a withheld chat keeps its state word and loses its text."""
    withheld = Withheld(recipient, db=db)
    words = PlanWords(answer, withheld=withheld, documents=documents, db=db)
    chats = withheld.chats(answer["states"])
    beneath = _waiting_beneath(withheld, db=db)
    states = {}
    for thread_id, row in answer["states"].items():
        if hidden := chats.get(thread_id):
            states[thread_id] = {**project(row, words=hidden), "state": row["state"], "label_key": row["label_key"]}
            continue
        states[thread_id] = out = words.parts(row, [])
        if thread_id in beneath:
            out["attention_items"] = [
                item if item["node_id"] is not None else {**item, "title": beneath[thread_id]}
                for item in out["attention_items"]
            ]
    return {**answer, "states": states}


def _waiting_beneath(withheld: Withheld, *, db) -> dict[str, str]:
    """The chats showing a held message or an access request that a withheld worker beneath them raised."""
    raisers = [str(row[0]) for row in db.execute(
        "SELECT sender_thread_id FROM held_replies WHERE state='held'"
        " UNION SELECT root_thread_id FROM host_access_leases WHERE state='awaiting_user'",
    ).fetchall()]
    hidden = withheld.chats(raisers)
    roots = root_visible_thread_ids(sorted(hidden), db=db) if hidden else {}
    return {str(roots.get(raiser) or raiser): words for raiser, words in hidden.items()}


def owners_of_asks(hold_ids: list[str], *, db) -> dict[str, tuple[str, str]]:
    """The plan owner behind each hold an attention row lists."""
    return {str(row["id"]): (row["owner_kind"], row["owner_id"]) for row in db.execute(
        "SELECT h.id, p.owner_kind, p.owner_id FROM plan_node_holds h JOIN plan_nodes n ON n.id=h.node_id"
        " JOIN plans p ON p.id=n.plan_id WHERE h.id IN (SELECT value FROM json_each(?))", (json.dumps(hold_ids),),
    ).fetchall()} if hold_ids else {}
