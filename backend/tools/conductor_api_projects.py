"""Hold ``corsia_api``'s document, file, chat, instruction and project set-up routes to the tools' project rule.

These routes also serve the signed-in person, so they don't ask which agent is calling. This asks for
them, before the route runs: it turns what the call names (an id, a comment, a path, an identity, a
thread or a project) into a file and puts the tools' own question to it. It holds no rule of its own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import HTTPException

from doceditor.comments import get_comment
from infra import config
from infra.auth import may_access_artifact
from infra.database import get_db
from infra.project_fence import HistoryFence, thread_refusal
from infra.queries import get_thread_for_user
from infra.thread_confinement import Reader
from registry import models, service
from tools.artifact_tool_helpers import artifact_file, handover_refusal, other_project_refusal, record_refusal, tool_path
from tools.document_comment_target import document_refusal
from tools.host_path_policy import ordinary_host_path_denial
from tools.project_fence import setup_refusal

#: Routes that hold the calling agent themselves (``api/delegation_docs``, ``api/doc_reviews``).
_HOLDS_ITSELF = "/api/delegation/docs/"
_COMMENT_ROUTE = "/api/comments/{comment_id}"
#: Routes that open, save or list files by path, as the file tools do.
_FILE_ROUTES = ("/api/files/", "/api/fs/")
#: Routes that read or change the instruction files and skills of a project or chat.
_INSTRUCTION_ROUTES = ("/api/context/bootloader", "/api/skills")
#: Calls that give a project a folder or take one from it, and so decide whose documents are in it.
SETUP_CALLS = frozenset({
    ("POST", "/api/projects"),
    ("PATCH", "/api/projects/{project_id}"),
    ("POST", "/api/projects/{project_id}/repos"),
    ("DELETE", "/api/projects/{project_id}/repos/{name}"),
})
#: The two routes a document's current owner may always use, wherever that agent works now.
_HANDOVER_ROUTES = frozenset({"/api/artifacts/rehome", "/api/artifacts/release"})
_CHAT = "/api/threads/{thread_id}"
#: Routes that return what a chat holds.
_CHAT_HISTORY = frozenset({
    ("GET", f"{_CHAT}/messages"),
    ("POST", f"{_CHAT}/messages/refresh"),
    ("GET", f"{_CHAT}/messages/{{message_id}}/tool-results/{{tool_call_id}}"),
    ("GET", f"{_CHAT}/checkpoints"),
    ("GET", f"{_CHAT}/updates"),
    ("GET", f"{_CHAT}/context-snapshot/next-turn"),
    ("GET", "/api/doc-feedback/thread/{thread_id}"),
    # Both answer with the chat's comment threads, whatever else they do.
    ("POST", f"{_CHAT}/chat-comments"),
    ("POST", f"{_CHAT}/chat-comment-threads"),
})
#: Routes that add to a chat's history, or change what its agent is for.
_CHAT_CHANGES = frozenset({
    ("POST", f"{_CHAT}/checkpoints"),
    ("POST", f"{_CHAT}/checkpoints/{{checkpoint_id}}/cancel"),
    ("POST", f"{_CHAT}/system-message"),
    ("POST", f"{_CHAT}/messages/{{message_id}}/comments/{{cid}}/viewed"),
    ("PATCH", "/api/agents/{thread_id}"),
    ("DELETE", "/api/agents/{thread_id}"),
})
_LEFT_LOCAL_ONLY = (
    "`{}` was once in a Local only project, so corsia_api doesn't return its history. "
    "Use get_thread_history, which returns the messages sent since it left.")


def holds_to_project(method: str, path: str) -> bool:
    """Whether a registered route reaches documents, files, chats, instructions or a project's folders."""
    return path.startswith((*_FILE_ROUTES, *_INSTRUCTION_ROUTES)) or path == _COMMENT_ROUTE or (
        (method, path) in _CHAT_HISTORY | _CHAT_CHANGES | SETUP_CALLS) or (
        "artifact" in path and not path.startswith(_HOLDS_ITSELF))


def _targets(route, scope: dict, payload: bytes) -> tuple[dict[str, str], tuple[dict[str, Any], ...]]:
    """The route's own path parameters, then what the query names and what the body names.

    The two stay apart: a route reads one of them, and a name in the other must not stand in for it.
    """
    _, matched = route.matches(scope)
    query = {key: values[-1] for key, values in parse_qs(scope.get("query_string", b"").decode()).items()}
    try:
        body = json.loads(payload) if payload else {}
    except ValueError:  # the route refuses it
        body = {}
    return dict(matched.get("path_params", {})), (query, body if isinstance(body, dict) else {})


class _NotText(Exception):
    """A name sent as something other than text. A route may still read it, so it can't count as not sent."""


def _text(values: dict[str, Any], key: str) -> str | None:
    value = values.get(key)
    if value is not None and not isinstance(value, str):
        raise _NotText(f"`{key}` must be text.")
    return value if value and value.strip() else None


class _Check:
    """One call's questions. A document of another person is skipped: the route answers for it as not found."""

    def __init__(self, actor: str, user_id: str, method: str, db):
        self.actor, self.user_id, self.reads, self.db = actor, user_id, method == "GET", db

    def _owner(self, artifact_id: str) -> str | None:
        row = models.get_artifact(artifact_id, db=self.db)
        return row["parent_thread_id"] if row else None

    def document(self, row, named: str) -> str | None:
        """A read may use the tools' review exception. A change to the record has none."""
        owner = self._owner(row["id"])
        if not may_access_artifact(owner, self.user_id, db=self.db):
            return None
        if self.reads:
            return document_refusal(dict(row), artifact_file(row), self.actor, self.db, named=named)
        return record_refusal(self.actor, row, owner, named=named, db=self.db)

    def artifact(self, artifact_id: str) -> str | None:
        # Some of these routes also take an external id.
        rows = self.db.execute(
            "SELECT * FROM artifact_identities WHERE id=? OR external_id=?", (artifact_id, artifact_id)).fetchall()
        return next(filter(None, (self.document(row, artifact_id) for row in rows)), None)

    def comment(self, comment_id: str) -> str | None:
        comment = get_comment(comment_id, db=self.db)
        row = comment and self.db.execute(
            "SELECT * FROM artifact_identities WHERE id=?", (comment["artifact_id"],)).fetchone()
        return self.document(row, comment_id) if row else None

    def file(self, path: str) -> str | None:
        """A path a file route opens. It reads it from the server's own folder, and has no review exception."""
        return other_project_refusal(self.actor, str(Path(path).expanduser().resolve()), db=self.db)

    def path(self, path: str) -> str | None:
        """A path a document route takes. An address lands in no project's folder, so it needs no exception."""
        file = tool_path(path, config.WORKSPACE)
        if self.reads:
            return document_refusal(service.resolve_file_identity(file, db=self.db), file, self.actor, self.db)
        return other_project_refusal(self.actor, file, db=self.db)

    def identity(self, integration: str, type_: str, external_id: str, *, handover: bool) -> str | None:
        row = self.db.execute(
            "SELECT * FROM artifact_identities WHERE integration=? AND type=? AND external_id=?",
            (integration, type_, external_id)).fetchone()
        if row is None:
            # Not registered yet: a workspace identity still names a file.
            file = artifact_file({"external_id": external_id, "path": None}) if integration == "workspace" else None
            return other_project_refusal(self.actor, file, db=self.db, names={file: external_id})
        if not handover:
            return self.document(row, external_id)
        if not may_access_artifact(self._owner(row["id"]), self.user_id, db=self.db):
            return None
        owner = models.routing_registrations(integration, type_, external_id, db=self.db)["owner"]
        return handover_refusal(
            self.actor, row, owner["parent_thread_id"] if owner else None, named=external_id, db=self.db)

    def named(self, values: dict[str, Any], *, handover: bool) -> str | None:
        """The files and the identity one place names."""
        for key in ("path", "target_path"):
            if (path := _text(values, key)) and (refusal := self.path(path)):
                return refusal
        integration, type_, external_id = (_text(values, key) for key in ("integration", "type", "external_id"))
        if integration and type_ and external_id:
            return self.identity(integration, type_, external_id, handover=handover)
        return None

    def opened(self, values: dict[str, Any]) -> str | None:
        """The file, and the document, chat and project it is opened through, that one place names."""
        if (path := _text(values, "path")) and (refusal := self.file(path)):
            return refusal
        if (artifact_id := _text(values, "artifact_id")) and (refusal := self.artifact(artifact_id)):
            return refusal
        return self.listing(_text(values, "thread_id"), _text(values, "project_id"))

    def history(self, thread_id: str) -> str | None:
        """A chat that left a Local only project: these routes can't leave out only the part before that."""
        row = get_thread_for_user(thread_id, self.user_id, db=self.db)
        return _LEFT_LOCAL_ONLY.format(thread_id) if row and row["local_only_cut_seq"] is not None else None

    def instructions(self, values: dict[str, Any]) -> str | None:
        """The project or chat whose instructions these are, and each file the call would add to them."""
        target = _text(values, "target_id")
        if refusal := self.listing(_text(values, "thread_id"), _text(values, "project_id")) or self.listing(target, target):
            return refusal
        files = values.get("files")
        named = [name.strip() for name in (_text(values, "path"), *(files if isinstance(files, list) else ()))
                 if isinstance(name, str) and name.strip()]
        if not named:
            return None
        from api.context_bootloader import _current_files, _target_from_body

        try:
            layer = _target_from_body(values, self.db, self.user_id)
        except HTTPException:  # the route refuses it
            return None
        listed = set(_current_files(layer, self.db))
        # Read as the route reads it: a relative name sits in the layer's own folder.
        root = layer.root.expanduser().resolve()
        added = [file for name in named if not {name, file := str((root / name).resolve())} & listed]
        return other_project_refusal(self.actor, *added, db=self.db)

    def new_skill(self, body: dict[str, Any]) -> str | None:
        """The file a new skill would be written to, where any link on the way really leads."""
        from api.skills import CreateSkillBody, new_skill_path

        try:
            _, path = new_skill_path(CreateSkillBody(**body), self.user_id, self.db)
        except (HTTPException, ValueError):  # the route refuses it
            return None
        file = str(path.resolve(strict=False))
        if refusal := other_project_refusal(self.actor, file, db=self.db, names={file: str(path)}):
            return refusal
        denial = ordinary_host_path_denial(path, for_write=True)
        return f"`{path}` can't be written. {denial}" if denial else None

    def set_up(self, project_id: str | None, body: dict[str, Any]) -> str | None:
        """The project whose folders change, and each folder it would be given."""
        folders = [folder for key in ("path", "repo_path") if (folder := _text(body, key))]
        if refusal := self.listing(None, project_id):
            return refusal
        return setup_refusal(
            self.actor, *folders, project_name=None if project_id else _text(body, "name"), db=self.db)

    def listing(self, thread_id: str | None, project_id: str | None) -> str | None:
        """A whole chat or project."""
        fence = HistoryFence.for_reader(Reader.agent(self.actor), db=self.db)
        if thread_id and thread_id != self.actor and get_thread_for_user(thread_id, self.user_id, db=self.db):
            if (subject := fence.wholly_fenced(self.db, thread_id)) is not None:
                return thread_refusal(subject, thread_id, caller=self.actor)
        if project_id and (subject := fence.fenced_project(self.db, project_id)) is not None:
            return thread_refusal(subject, project_id, caller=self.actor)
        return None


def project_route_refusal(actor: str, user_id: str, route, scope: dict, payload: bytes) -> str | None:
    """Why this agent may not make this call, or None."""
    template = getattr(route, "path", "")
    if not holds_to_project(scope["method"], template):
        return None
    opens_files = template.startswith(_FILE_ROUTES)
    params, places = _targets(route, scope, payload)
    db = get_db()
    try:
        check = _Check(actor, user_id, scope["method"], db)
        if (scope["method"], template) in SETUP_CALLS:
            _, body = places
            # A project's name, description and colour aren't its folders.
            changes_folder = scope["method"] != "PATCH" or _text(body, "path")
            return check.set_up(params.get("project_id"), body) if changes_folder else None
        if "artifact_id" in params and (refusal := check.artifact(params["artifact_id"])):
            return refusal
        if "comment_id" in params and (refusal := check.comment(params["comment_id"])):
            return refusal
        if refusal := check.listing(params.get("thread_id"), params.get("project_id")):
            return refusal
        if (scope["method"], template) in _CHAT_HISTORY:
            return check.history(params["thread_id"])
        if template.startswith(_INSTRUCTION_ROUTES):
            refusal = next(filter(None, (check.instructions(place) for place in places)), None)
            if refusal is None and (scope["method"], template) == ("POST", "/api/skills"):
                return check.new_skill(places[1])
            return refusal
        if opens_files:
            return next(filter(None, (check.opened(place) for place in places)), None)
        handover = template in _HANDOVER_ROUTES
        return next(filter(None, (check.named(place, handover=handover) for place in places)), None)
    except _NotText as refused:
        return str(refused)
    finally:
        db.close()
