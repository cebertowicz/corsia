"""Read approved document versions tied to a pull request."""

from __future__ import annotations

import json
import logging
from typing import Any

from infra.db_async import run_in_db
from tools.base import Tool


class ApprovalRecordTool(Tool):
    """Expose the approved-version read to a rule-run script."""

    @property
    def name(self) -> str:
        return "approval_record"

    @property
    def description(self) -> str:
        return ("Read the approved document versions tied to a pull request "
                "(for a script that stages a review). "
                'Pass mode "read", integration, type and external_id. '
                "withheld counts tied documents you can't read.")

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["read"]},
                "integration": {"type": "string"},
                "type": {"type": "string"},
                "external_id": {"type": "string"},
            },
            "required": ["mode", "integration", "type", "external_id"],
            "additionalProperties": False,
        }

    async def execute(self, **kwargs: Any) -> str:
        if kwargs.get("mode") != "read":
            return 'Only mode "read" is available.'
        names = ("integration", "type", "external_id")
        if any(not isinstance(kwargs.get(name), str) for name in names):
            return "integration, type, and external_id are required strings."
        from tools.delegation import _require_context
        context = _require_context(kwargs)
        if isinstance(context, str):
            return context
        thread_id, actor = context

        def read_scoped():
            from infra.database import get_db
            from plans.public import approved_versions_for_pr
            from tools.document_comment_target import resolve_doc_target
            from tools.filesystem_gate import resolve_path

            db = get_db()
            try:
                result = approved_versions_for_pr(*(kwargs[name] for name in names), db=db)
                visible = []
                for artifact in result['artifacts']:
                    try:
                        resolve_doc_target(doc_path=None, artifact_id=artifact['artifact_id'],
                                           actor_thread_id=thread_id, user_id=actor['user_id'],
                                           db=db, allow_register=False)
                        resolve_path(artifact['path'], thread_id=thread_id)
                    except (FileNotFoundError, PermissionError, ValueError):
                        continue
                    visible.append(artifact)
                # A count only: a partial set must not read as the whole one.
                return {**result, 'artifacts': visible,
                        'withheld': len(result['artifacts']) - len(visible)}
            except Exception:
                logging.getLogger(__name__).exception("Approved artifact access check failed")
                return {"read_status": "lookup failed", "tie_status": None, "owning_node": None,
                        "artifacts": [], "withheld": 0}
            finally:
                db.close()

        return json.dumps(await run_in_db(read_scoped))
