"""Run one host-access review: the reviewer's binary, and the paths CORSIA adds to the request.

A leased shell runs without the protected shell's instruction-folder denies, so the reviewer
is what refuses a change to the person's instruction files. It is given the same inventory
the protected shell enforces (:mod:`tools.shell_instruction_deny`), never a second list.
"""

from __future__ import annotations

import json
from typing import Any, Literal, Mapping, Sequence

from host_access.failure_reasons import HostAccessReviewError


def quoted_user_prompt(
    review_kind: Literal["application", "action"],
    application_payload: Mapping[str, Any],
    action_payload: Mapping[str, Any] | None = None,
    protected_paths: Sequence[str] = (),
) -> str:
    if not isinstance(application_payload, Mapping):
        raise HostAccessReviewError("application_payload must be an object")
    payload: dict[str, Any] = {
        "review_kind": review_kind,
        "application": dict(application_payload),
    }
    if review_kind == "action":
        if not isinstance(action_payload, Mapping):
            raise HostAccessReviewError("action_payload must be an object")
        payload["action"] = dict(action_payload)
    if protected_paths:
        payload["protected_instruction_paths"] = list(protected_paths)
    try:
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise HostAccessReviewError(
            "host-access review input must be strict JSON"
        ) from exc


def reviewer_binary(target) -> str | None:
    if target.harness == "native":
        return None
    from connections.models import get_connection

    connection = get_connection(target.harness) or {}
    configured = (connection.get("config") or {}).get("binary")
    if configured and str(configured).strip():
        return str(configured).strip()
    return "claude" if target.harness == "claude-code" else "codex"


async def protected_instruction_paths() -> list[str]:
    """The folders and files the protected shell can't write. A failed read fails the review."""
    from infra.config import WORKSPACE
    from infra.db_async import run_in_db
    from tools.shell_instruction_deny import InstructionDenies

    denies = await run_in_db(lambda: InstructionDenies.for_shell(WORKSPACE))
    return sorted(str(path) for path in denies.paths)


async def invoke_application_review(target, payload, *, auto_approve: bool):
    from host_access.reviewer import review_application

    return await review_application(
        target,
        payload,
        auto_approve=auto_approve,
        binary=reviewer_binary(target),
        usage_thread_id=payload.get("root_thread_id"),
        protected_paths=await protected_instruction_paths(),
    )


async def invoke_action_review(target, application, action):
    from host_access.reviewer import review_action

    return await review_action(
        target,
        application,
        action,
        binary=reviewer_binary(target),
        usage_thread_id=application.get("root_thread_id"),
        protected_paths=await protected_instruction_paths(),
    )
