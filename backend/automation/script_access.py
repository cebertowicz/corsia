"""Review and record access to run a standing authenticated script."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from automation import script_items
from automation.script_schedules import pin_script
from automation.script_tree import read_tree, tree_sha256
from events.delivery import deliver_to_thread
from host_access import reviewer_target
from host_access.credential_sanitizer import sanitize_credential_text
from host_access.review_invocation import reviewer_binary
from host_access.reviewer import STANDING_SCRIPT_REVIEW, review_application
from infra.config import WORKSPACE
from infra.db_async import run_in_db, run_off_db
from infra.settings import get_host_access_auto_approve
from tools.filesystem_gate import resolve_path
from tools.project_fence import fence_for_thread


async def review_script(thread_id: str, params: dict[str, Any]) -> tuple[Path, str, dict[str, Any]]:
    """Review the exact bytes and return a schedule-ready application record."""
    purpose = params.get("purpose")
    user_request = params.get("user_request")
    if not isinstance(purpose, str) or not purpose.strip():
        raise ValueError("purpose is required for an authenticated script")
    if not isinstance(user_request, str) or not user_request.strip():
        raise ValueError("user_request is required for an authenticated script")
    if not params.get("script_path"):
        raise ValueError("script_path is required for a script schedule")
    saved_items = await run_off_db(script_items.declared, thread_id, params.get("saved_items"), authenticated=True)
    path, sha = await run_off_db(pin_script, str(params["script_path"]), workspace=WORKSPACE)
    fence = await run_off_db(fence_for_thread, thread_id)
    tree = await run_off_db(read_tree, path, lambda candidate: _read_denial(candidate, thread_id, fence))
    raw = tree.pop(path.name, b"")
    if hashlib.sha256(raw).hexdigest() != sha:
        raise ValueError("script changed while preparing review; request it again")
    text = raw.decode("utf-8", errors="backslashreplace")
    trigger = {"cadence_seconds": params.get("cadence_seconds")}
    application = {"purpose": purpose, "user_request": user_request, "trigger": trigger,
                   "script": text, "script_path": str(path), "script_sha256": sha,
                   "files": [_reviewed_file(name, data) for name, data in tree.items()]}
    if saved_items:
        application["saved_items"] = saved_items
    tree_hash = tree_sha256({**tree, path.name: raw})
    application_hash = hashlib.sha256(json.dumps(
        application, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    auto = await run_in_db(get_host_access_auto_approve)
    target = await reviewer_target.resolve_reviewer_target(requester_thread_id=thread_id)
    review = await review_application(
        target, application, auto_approve=auto, review_spec=STANDING_SCRIPT_REVIEW,
        binary=reviewer_binary(target), usage_thread_id=thread_id,
    )
    if review.verdict == "reject":
        await deliver_to_thread(thread_id, "script_access.rejected", "Authenticated script rejected.",
                                {"reason": review.reason})
        raise ValueError(f"authenticated script rejected: {review.reason}")
    # A script that names saved items always goes to the person, whatever Auto-approve says.
    approved = (review.verdict == "allow" and auto and not saved_items
                and await run_in_db(get_host_access_auto_approve))
    record = {"state": "approved" if approved else "pending", "purpose": purpose,
              "user_request": user_request, "trigger": trigger, "application_hash": application_hash,
              "tree_sha256": tree_hash, "review": asdict(review)}
    if saved_items:
        record["saved_items"] = saved_items
    return path, sha, record


def _read_denial(path: Path, thread_id: str, fence: Any) -> str | None:
    """Why the requester's own read_file would refuse ``path``, if it would; the review reads with backend rights."""
    try:
        resolve_path(str(path), WORKSPACE, thread_id=thread_id, fence=fence)
    except (PermissionError, FileNotFoundError) as exc:
        return str(exc) or f"{path} can't be read by this agent"
    return None


def _reviewed_file(name: str, data: bytes) -> dict[str, Any]:
    """A folder file as the reviewer reads it: its text, or only its size when it isn't text."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"path": name, "size": len(data), "binary": True}
    return {"path": name, "text": sanitize_credential_text(text)}
