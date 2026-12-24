"""Hold ``corsia_api``'s document routes to the document tools' project rule.

These routes also serve the signed-in person, so they don't ask which agent is calling. This asks for
them, before the route runs: it turns what the call names (an id, a comment, a path, an identity, a
thread or a project) into a document and puts the tools' own question to it. It holds no rule of its own.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

from doceditor.comments import get_comment
from infra import config
from infra.auth import may_access_artifact
from infra.database import get_db
from infra.project_fence import HistoryFence, thread_refusal
from infra.queries import get_thread_for_user
from infra.thread_confinement import Reader
from infra.workspace_paths import resolve_registered_path
from registry import models, service
from tools.artifact_tool_helpers import artifact_file, handover_refusal, other_project_refusal, record_refusal, tool_path
from tools.document_comment_target import document_refusal

#: Routes that hold the calling agent themselves (``api/delegation_docs``, ``api/doc_reviews``).
_HOLDS_ITSELF = "/api/delegation/docs/"
_COMMENT_ROUTE = "/api/comments/{comment_id}"
#: The two routes a document's current owner may always use, wherever that agent works now.
_HANDOVER_ROUTES = frozenset({"/api/artifacts/rehome", "/api/artifacts/release"})


def names_a_document(path: str) -> bool:
    """Whether a registered route reaches documents, by its path template."""
    return not path.startswith(_HOLDS_ITSELF) and ("artifact" in path or path == _COMMENT_ROUTE)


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


def _text(values: dict[str, Any], key: str) -> str | None:
    value = values.get(key)
    return value if isinstance(value, str) and value.strip() else None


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

    def path(self, path: str) -> str | None:
        if "://" in path:
            return None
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
            try:
                file = resolve_registered_path(external_id, None) if integration == "workspace" else None
            except ValueError:  # malformed, or another workspace's: it names no file here
                file = None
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
        triplet = [_text(values, key) for key in ("integration", "type", "external_id")]
        return self.identity(*triplet, handover=handover) if all(triplet) else None

    def listing(self, thread_id: str | None, project_id: str | None) -> str | None:
        """A whole thread's or project's documents."""
        fence = HistoryFence.for_reader(Reader.agent(self.actor), db=self.db)
        if thread_id and thread_id != self.actor and get_thread_for_user(thread_id, self.user_id, db=self.db):
            if (subject := fence.wholly_fenced(self.db, thread_id)) is not None:
                return thread_refusal(subject, thread_id, caller=self.actor)
        if project_id and (subject := fence.fenced_project(self.db, project_id)) is not None:
            return thread_refusal(subject, project_id, caller=self.actor)
        return None


def document_route_refusal(actor: str, user_id: str, route, scope: dict, payload: bytes) -> str | None:
    """Why this agent may not make this call, or None."""
    template = getattr(route, "path", "")
    if not names_a_document(template):
        return None
    params, places = _targets(route, scope, payload)
    db = get_db()
    try:
        check = _Check(actor, user_id, scope["method"], db)
        if "artifact_id" in params and (refusal := check.artifact(params["artifact_id"])):
            return refusal
        if "comment_id" in params and (refusal := check.comment(params["comment_id"])):
            return refusal
        if refusal := check.listing(params.get("thread_id"), params.get("project_id")):
            return refusal
        handover = template in _HANDOVER_ROUTES
        return next(filter(None, (check.named(place, handover=handover) for place in places)), None)
    finally:
        db.close()
