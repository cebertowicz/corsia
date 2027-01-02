"""Withhold Local only words from what ``corsia_api``'s attention, plan, Measurement, comment and lead reads return.

These routes also serve the signed-in person, so they don't ask which agent is calling. This runs on
the agent's copy after the route answered: the rows, ids, states, counts and order stay, and each
withheld text says why it is missing. A comment read leaves out what the agent's own comment list leaves
out. It holds no rule of its own (``plans.withheld_projection``, ``doceditor.comment_visibility``,
``infra.project_fence``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from doceditor.comment_visibility import NOT_SHOWN, visible_comment_threads, withheld_authors
from infra.database import get_db
from infra.project_fence import HistoryFence, withhold
from infra.thread_confinement import Reader
from plans.public import (
    Withheld, asks_plan_owners, project_withheld, withhold_for_activity, withheld_envelope, withheld_plan_part,
    withheld_thread_states,
)
from registry import artifact_record
import tools.conductor_api_measurement_words as measurement
from tools.withheld_documents import document_words

#: The fields of a raised row that name no one and quote nothing. The rest come from metadata an agent
#: writes freely, so they go with the title.
_RAISED_FACTS = ("integration", "type", "attention_state", "owner_thread", "levels", "hold_ids")


class _Reader:
    """The calling agent, for one answer. ``run`` is the model a side run names for itself."""

    def __init__(self, actor: str, params: dict[str, str], db, run: dict | None = None):
        self.actor, self.params, self.db, self.run = actor, params, db, run
        self.documents = document_words(actor, db=db)

    def _rows(self, rows: list[dict]) -> list[dict]:
        """Queue rows, or the dock's shorter ones, which carry no key or source of their own."""
        full = [row if "key" in row else {
            **row, "key": f"{row['renderer']}:{row['external_id']}", "kind": row["renderer"],
            "source": row["detail"]["source"],
        } for row in rows]
        read = withhold_for_activity(full, recipient=self.actor, db=self.db, documents=self.documents)
        return [{key: row[key] for key in was} for was, row in zip(rows, read, strict=True)]

    def queue(self, answer: dict) -> dict:
        out = {**answer, "items": self._rows(answer["items"])}
        if answer["current"] is not None:
            out["current"] = self._rows([answer["current"]])[0]
        if "notifications" in answer:
            out["notifications"] = {**answer["notifications"], "items": self._rows(answer["notifications"]["items"])}
        if ranker := answer["ranker"]:
            words = Withheld(self.actor, db=self.db).chats([ranker["thread_id"]]).get(ranker["thread_id"])
            out["ranker"] = project_withheld(ranker, words=words) if words else ranker
        return out

    def raised(self, answer: dict) -> dict:
        """Generic raised rows, which no Activity row draws."""
        words = self._artifact_words(answer["items"])
        return {**answer, "items": [
            {**project_withheld(row, words=hidden), **{key: row[key] for key in _RAISED_FACTS}} if hidden else row
            for row, hidden in zip(answer["items"], words, strict=True)
        ]}

    def _artifact_words(self, rows: list[dict]) -> list[str | None]:
        """Per artifact, the words in its place when its file, its owner or any plan asking about it is withheld."""
        withheld = Withheld(self.actor, db=self.db)
        askers = asks_plan_owners([hold for row in rows for hold in row["hold_ids"]], db=self.db)
        places = self.documents({str(row["external_id"]) for row in rows})
        withheld.chats([*(str(row["owner_thread"]) for row in rows),
                        *(owner_id for kind, owner_id in askers.values() if kind == "thread")])
        out = []
        for row in rows:
            kind, _, project_id = str(row["owner_thread"]).partition(":")
            owner = ("project_scope", project_id) if kind == "project" else ("thread", str(row["owner_thread"]))
            owners = [owner, *(askers[hold] for hold in row["hold_ids"] if hold in askers)]
            out.append(next(filter(None, (withheld.owner(*one) for one in owners)),
                            places.get(str(row["external_id"]))))
        return out

    def review(self, answer: dict) -> dict:
        """A review bar's askers, their reasons and the steps its document belongs to.

        Whether the agent may have the bar at all is the document rules' to say, not this one's.
        """
        if "hold_ids" not in answer:
            return self._profile(answer)
        steps = {key: withheld_plan_part(answer[key], plan_id=answer[key]["plan_id"], recipient=self.actor,
                                         documents=self.documents, db=self.db)
                 for key in ("person_step", "comment_task") if key in answer}
        answer = {**answer, **steps}
        withheld = Withheld(self.actor, db=self.db)
        found = asks_plan_owners(answer["hold_ids"], db=self.db)
        owners = list(dict.fromkeys(found[hold] for hold in answer["hold_ids"] if hold in found))
        if not owners:
            return answer
        withheld.chats(owner_id for kind, owner_id in owners if kind == "thread")
        words = [withheld.owner(*owner) for owner in owners]
        out = dict(answer)
        if words[0]:
            out["ask_reason"] = project_withheld(answer["ask_reason"], words=words[0])
            out["asker"] = project_withheld(answer["asker"], words=words[0])
        out["other_askers"] = [hidden or name for name, hidden in zip(answer["other_askers"], words[1:], strict=True)]
        out["other_asks"] = [project_withheld(ask, words=hidden) if hidden else ask
                             for ask, hidden in zip(answer["other_asks"], words[1:], strict=True)]
        return out

    def _profile(self, answer: dict) -> dict:
        """A review profile's result: its findings are the profile's own fixed text, its snapshot the owner's."""
        artifact = artifact_record.identity_row_for(answer["artifact_id"], db=self.db)
        if artifact is None:
            raise LookupError("the reviewed artifact is gone")  # nothing to judge it by, so nothing is returned
        owner = artifact_record.register_or_resolve(artifact, db=self.db).owner_thread
        [words] = self._artifact_words([{**artifact, "owner_thread": owner, "hold_ids": []}])
        if words is None:
            return answer
        context = answer["fresh_context"]
        return {**answer, "fresh_context": {
            **context, "artifact_snapshot": project_withheld(context["artifact_snapshot"], words=words)}}

    def comments(self, answer: dict) -> dict:
        return {**answer, "comments": visible_comment_threads(
            self.db, answer["comments"], self.actor, reader=self.run)}

    def review_requests(self, answer: dict) -> dict:
        """A document's review requests and the agents offered beside it, named as the chat list names them.

        A request's note is its requester's own words, so the comment list's check decides it.
        """
        withheld = withheld_authors(self.db, [
            {"author_kind": row["requester_kind"], "author_thread_id": row["requester_id"]}
            for row in answer["reviews"]], self.actor, reader=self.run)
        offered = {key: answer[key] for key in ("reviewers", "taggable_agents") if key in answer}
        lines = self._project_lines({
            *(row[key] for row in answer["reviews"] for key in ("requester_id", "reviewer_thread_id")),
            *(row["id"] for rows in offered.values() for row in rows)})
        reviews = []
        for row in answer["reviews"]:
            if row["note"] and row["requester_id"] in withheld:
                row = {**row, "note": NOT_SHOWN}
            row = withhold(row, lines.get(row["requester_id"]), "requester_name")
            reviews.append(withhold(row, lines.get(row["reviewer_thread_id"]), "reviewer_name"))
        return {**answer, "reviews": reviews, **{
            key: [withhold(row, lines.get(row["id"]), "name", "responsibility") for row in rows]
            for key, rows in offered.items()}}

    def _project_lines(self, threads: set[str]) -> dict[str, str]:
        """For each of these chats whose project the agent is outside of, the chat list's line in place of its name."""
        fence = HistoryFence.for_list(Reader.agent(self.actor), db=self.db)
        if not fence.any_walled:
            return {}
        homes = self.db.execute("SELECT id, project_id FROM threads WHERE id IN (SELECT value FROM json_each(?))",
                                (json.dumps(sorted(threads)),)).fetchall()
        return {row["id"]: line for row in homes if (line := fence.withheld_line(row["project_id"]))}

    def lead(self, answer: dict) -> dict:
        """A scope's lead without the words the chat list withholds from this agent, its last turn's error too.

        The chat's row is read here, after every word in ``answer`` was, and the fence after the row: a chat
        that changed project while the route answered is judged by the project it is in now.
        """
        target = answer["target"]
        if target is None:
            return answer
        chat = self.db.execute("SELECT project_id, local_only_cut_seq FROM threads WHERE id=?",
                               (target["thread_id"],)).fetchone()
        if chat is None:  # deleted since: what the route answers for a scope whose chat is gone
            return {**answer, "thread_id": None, "target": None, "first_run_pending": False}
        fence = HistoryFence.for_list(Reader.agent(self.actor), db=self.db)
        turn = target["last_turn"]
        errors = fence.without_words({
            **dict(chat), "switch_error": target["switch_error"], "turn_error": turn and turn["error"],
        }, "switch_error", "turn_error")
        # As in the chat list, a chat with a cut keeps its title and its instruction files.
        shown = withhold(target, fence.withheld_line(chat["project_id"]), "title", "bootloader_files")
        return {**answer, "target": {
            **shown, "switch_error": errors["switch_error"],
            "last_turn": turn and {**turn, "error": errors["turn_error"]}}}

    def envelope(self, answer: dict) -> dict:
        return withheld_envelope(answer, recipient=self.actor, documents=self.documents, db=self.db)

    def plan_part(self, answer: dict) -> dict:
        return withheld_plan_part(answer, plan_id=self.params["plan_id"], recipient=self.actor,
                                  documents=self.documents, db=self.db)

    def thread_states(self, answer: dict) -> dict:
        return withheld_thread_states(answer, recipient=self.actor, documents=self.documents, db=self.db)

    def agents(self, answer: dict) -> dict:
        return measurement.agents(Withheld(self.actor, db=self.db), answer)

    def no_task_calls(self, answer: dict) -> dict:
        return measurement.no_task_calls(Withheld(self.actor, db=self.db), answer)

    def where_to_look(self, answer: dict) -> dict:
        return measurement.where_to_look(Withheld(self.actor, db=self.db), answer)

    def agent_kpis(self, answer: dict) -> dict:
        return measurement.agent_kpis(Withheld(self.actor, db=self.db), answer)

    def workflows(self, answer: dict) -> dict:
        return measurement.workflows(Withheld(self.actor, db=self.db), answer, db=self.db)

    def lessons(self, answer: dict) -> dict:
        return measurement.lessons(Withheld(self.actor, db=self.db), answer, documents=self.documents)


#: Every open read that returns attention, plan, Measurement, comment or a lead's words, by path template
#: (the ``test_conductor_api_*words.py`` files fail when a new one is missing here).
READS: dict[str, Callable[[_Reader, dict], dict]] = {
    "/api/attention/queue": _Reader.queue,
    "/api/attention/raised": _Reader.raised,
    "/api/attention/rollup": _Reader.raised,
    "/api/attention/{artifact_id}/review": _Reader.review,
    "/api/plans/activity/scopes/workspace": _Reader.envelope,
    "/api/plans/activity/scopes/projects/{project_id}": _Reader.envelope,
    "/api/plans/operator/scopes/workspace": _Reader.envelope,
    "/api/plans/operator/scopes/projects/{project_id}": _Reader.envelope,
    "/api/plans/operator/threads/{thread_id}": _Reader.envelope,
    "/api/plans/operator/nodes/{node_id}/child": _Reader.envelope,
    "/api/plans/operator/thread-states": _Reader.thread_states,
    "/api/plans/{plan_id}/folded": _Reader.plan_part,
    "/api/plans/{plan_id}/nodes/{node_id}": _Reader.plan_part,
    "/api/plans/{plan_id}/nodes/{node_id}/path": _Reader.plan_part,
    "/api/measurement/agents": _Reader.agents,
    "/api/measurement/no-task-calls": _Reader.no_task_calls,
    "/api/measurement/where-to-look": _Reader.where_to_look,
    "/api/measurement/agent-kpis": _Reader.agent_kpis,
    "/api/measurement/workflows": _Reader.workflows,
    "/api/measurement/lessons": _Reader.lessons,
    "/api/artifacts/{artifact_id}/comments": _Reader.comments,
    "/api/artifacts/{artifact_id}/reviews": _Reader.review_requests,
    "/api/conductor": _Reader.lead,
    "/api/corsia-agent": _Reader.lead,
}


def withhold_words(actor: str, route, scope: dict, answer: Any, run: dict | None = None) -> Any:
    """``answer`` as this agent may read it. A failure here fails the call; the words are never sent instead."""
    read = READS.get(getattr(route, "path", "")) if scope["method"] == "GET" else None
    if read is None:
        return answer
    _, matched = route.matches(scope)
    db = get_db()
    try:
        return read(_Reader(actor, matched.get("path_params", {}), db, run), answer)
    finally:
        db.close()
