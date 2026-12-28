"""Project management tools — create projects with workspace scaffolding."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from infra.db_async import run_in_db
from infra.repo_config_allowlist import repo_config_refusal
from infra.tool_result_errors import ToolResultText
from tools.base import Tool


def _refused(text: str) -> ToolResultText:
    """A project_create refusal or failure; after a failure the project may exist."""
    return ToolResultText(text, failed=True)


def caller_owner_and_model(db, caller_thread_id: str | None) -> tuple[str, str] | str:
    """Return the calling agent's (user_id, conductor model), or a refusal message.

    ``project_create`` and an agent's ``POST /api/projects`` both ask here before anything is made.
    Raises ``LocalityRefused`` when the caller is held to local models and its own model isn't one.
    """
    from infra.local_only import require_startable_model
    from llm.delegation_model import eligible_delegation_model

    if not caller_thread_id:
        return _refused(
            "❌ Project creation requires the calling thread's owner "
            "as the conductor; no calling thread was provided"
        )
    caller = db.execute(
        "SELECT user_id, model FROM threads WHERE id = ?",
        (caller_thread_id,),
    ).fetchone()
    if caller is None:
        return _refused(f"❌ Calling thread not found: {caller_thread_id}")
    # The conductor inherits the caller's model so its first input runs; a
    # model that is not ready would hold it instead.
    conductor_model, refusal = eligible_delegation_model(caller["model"])
    if conductor_model is None:
        return _refused(
            "❌ The project's conductor runs on your current model, "
            f"which cannot bind: {refusal} Switch to a ready model, "
            "then create the project."
        )
    require_startable_model(conductor_model, project_id=None, started_by=(caller_thread_id,))
    return caller["user_id"], conductor_model


class CreateProjectTool(Tool):
    """Create a new project with workspace scaffolding."""

    @property
    def name(self) -> str:
        return "project_create"

    @property
    def description(self) -> str:
        return (
            "Create a new project with workspace directory structure. "
            "Auto-creates canonical context/, skills/, shared/, .threads/, and "
            "source/ directories, seeds context/PROJECT.md, and registers the "
            "project's document roots.\n\n"
            "USE THIS when:\n"
            "- The user wants to start a new project\n"
            "- An idea has been validated and is ready to become a project\n"
            "- You need to create a project programmatically\n\n"
            "The project's conductor runs on your current model, which must "
            "read ready; otherwise this refuses and names ready ones. Returns "
            "the project ID, workspace path, conductor_thread_id and "
            "conductor_model."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Project name (must be unique)",
                },
                "description": {
                    "type": "string",
                    "description": "Project description — what it is and why it exists",
                },
                "status": {
                    "type": "string",
                    "enum": ["idea", "exploring", "validated", "active", "archived"],
                    "description": "Initial project status (default: active)",
                },
                "repo_path": {
                    "type": "string",
                    "description": (
                        "Optional: path to an existing repo to attach to this project. "
                        "It is LINKED as workspace/projects/{slug}/source/<basename> "
                        "(a symlink — the repo itself is never moved or modified); "
                        "more repos can be added later in Project settings."
                    ),
                },
            },
        }

    async def execute(self, **kwargs: Any) -> str:
        from infra.database import get_db
        from api.projects import VALID_PROJECT_STATUSES
        from api.project_events import notify_projects_changed
        from api.project_scaffolding import initialize_project
        from core.project_context import resolve_project_paths
        from infra import config
        from tools.project_fence import setup_refusal

        caller_thread_id = kwargs.pop("_thread_id", None)

        name = kwargs["name"]
        description = kwargs.get("description", "")
        status = kwargs.get("status", "active")
        repo_path_str = kwargs.get("repo_path")

        if status not in VALID_PROJECT_STATUSES:
            return _refused(f"❌ Invalid status '{status}'. Must be one of: {sorted(VALID_PROJECT_STATUSES)}")

        # An agent attaching a repository at creation hits the same repository-config
        # check project_repo_register does, and it runs here so nothing executes in
        # the repository first. The person's path through initialize_project stays
        # unchecked: those are the person's own repositories.
        folders = [repo_path_str] if isinstance(repo_path_str, str) and repo_path_str.strip() else []
        for folder in folders:
            if refusal := await asyncio.to_thread(repo_config_refusal, Path(folder)):
                return _refused(f"❌ {refusal}")

        def _run():
            db = get_db()
            try:
                existing = db.execute("SELECT id FROM projects WHERE name = ?", (name,)).fetchone()
                if existing:
                    return _refused(f"❌ Project '{name}' already exists (id: {existing['id']})")
                resolved = caller_owner_and_model(db, caller_thread_id)
                if isinstance(resolved, str):
                    return resolved
                caller_user_id, conductor_model = resolved
                if refusal := setup_refusal(caller_thread_id, *folders, project_name=name, db=db):
                    return _refused(f"❌ {refusal}")

                # Single under-the-hood init shared with POST /api/projects:
                # row + scaffold + bootloader files + registered doc-roots.
                project = initialize_project(
                    db,
                    name=name,
                    description=description,
                    status=status,
                    repo_path_str=repo_path_str,
                    user_id=caller_user_id,
                    conductor_model=conductor_model,
                    actor_thread_id=caller_thread_id,
                )
                notify_projects_changed(caller_user_id)
                _project_name, workspace_path = resolve_project_paths(
                    config.WORKSPACE,
                    str(project["id"]),
                    db=db,
                )
                if workspace_path is None:
                    raise RuntimeError("created project workspace path is unresolved")

                return json.dumps({
                    "created": True,
                    "project_id": project["id"],
                    "name": project["name"],
                    "status": project["status"],
                    "workspace_path": str(workspace_path),
                    "conductor_thread_id": project["conductor_thread_id"],
                    "conductor_model": conductor_model,
                })

            except Exception as e:
                return _refused(f"❌ Failed to create project: {e}")
            finally:
                db.close()

        return await run_in_db(_run)
