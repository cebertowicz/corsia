"""conversation_set_project: the CORSIA agent moves a chat between projects."""

from typing import Any

from infra.db_async import run_in_db
from infra.passive_changes import append_agent_roster_transition
from infra.product_events import emit_product_event
from infra.project_fence import fenced_project_ids, read_caller
from infra.tool_result_errors import ToolResultText
from tools.base import Tool

# A standing agent's chat has no Move to project in its menu, so each text names that chat's route too.
_MENU_ROUTE = (
    "by right-clicking the chat in the sidebar (on a phone, pressing and holding it) and choosing Move to project"
)
_PERSON_MOVES = f"{_MENU_ROUTE}, or, for a standing agent's chat, by asking the CORSIA agent"


def _move_refusal(db, caller_id: str | None, project_ids: tuple[str | None, ...]) -> ToolResultText | None:
    """Why this caller may not move a chat between these projects, or None when it may.

    What an agent can read follows the project its chat is in, so a move is the CORSIA
    agent's alone, and the project fence that decides what it reads decides this too.
    A call with no thread is refused: the person moves a chat through the app, not here.
    """
    caller = read_caller(caller_id, db=db)
    fenced = fenced_project_ids(caller, db=db)
    # A caller that can't be read is fenced from everything, not from a set, so it is refused even for no project.
    if not caller.is_corsia_agent or not isinstance(fenced, frozenset):
        emit_product_event("project_fence", "move_refused", thread_id=caller_id, properties={"local_only": False})
        return ToolResultText(
            "Only the person and the CORSIA agent can move a chat between projects. "
            f"Ask the person to move it {_PERSON_MOVES}.",
            failed=True,
        )
    walled = next((project for project in project_ids if project in fenced), None)
    if walled is None:
        return None
    emit_product_event("project_fence", "move_refused", thread_id=caller_id, properties={"local_only": True})
    row = db.execute("SELECT name FROM projects WHERE id = ?", (walled,)).fetchone()
    return ToolResultText(
        f"Project '{row['name'] if row else walled}' is set to Local models only and your chat isn't "
        f"Local only, so you can't move a chat into or out of it. Ask the person to move it {_MENU_ROUTE}. "
        "A standing agent's chat doesn't have that; you can move it once the person sets your chat to Local only.",
        failed=True,
    )


class SetConversationProjectTool(Tool):
    """Attach or detach a conversation to/from a project, for the CORSIA agent."""

    @property
    def name(self) -> str:
        return "conversation_set_project"

    @property
    def description(self) -> str:
        return (
            "Move a chat to a project, or out of one. Only the CORSIA agent can use this. Any other agent "
            f"asks the person to move it {_PERSON_MOVES}. "
            "The chat's agent then loads that project's context and can read that project's files and chats.\n\n"
            "USE THIS only when the person asks you to move a chat. When another agent asks, don't: "
            "tell it to ask the person.\n\n"
            "To take a chat out of its project, pass project_id as null."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "conversation_id": {
                    "type": "string",
                    "description": "The thread ID of the chat to move.",
                },
                "project_id": {
                    "type": ["string", "null"],
                    "description": "Project ID to attach to, or null to detach.",
                },
            },
            "required": ["conversation_id"],
        }

    async def execute(
        self, conversation_id: str, project_id: str | None = None, **kwargs: Any
    ) -> str:
        from infra.database import write_transaction
        from infra.time import utc_now_iso

        def _query():
            with write_transaction(
                None, scope="conversation_set_project"
            ) as db:
                conv = db.execute(
                    "SELECT * FROM threads WHERE id = ?", (conversation_id,)
                ).fetchone()
                # Before either "not found", so a refused caller learns nothing about the ids it named.
                refusal = _move_refusal(
                    db, kwargs.get("_thread_id"), (conv["project_id"] if conv else None, project_id)
                )
                if refusal:
                    return refusal
                if not conv:
                    return ToolResultText(f"Conversation '{conversation_id}' not found", failed=True)

                project_name = None
                if project_id:
                    proj = db.execute(
                        "SELECT id, name FROM projects WHERE id = ?", (project_id,)
                    ).fetchone()
                    if not proj:
                        return ToolResultText(f"Project '{project_id}' not found", failed=True)
                    project_name = proj["name"]

                now = utc_now_iso()
                changed = project_id != conv["project_id"]
                if changed:
                    from infra.project_fence import record_local_only_cut

                    record_local_only_cut(db, thread_id=conversation_id, from_project_id=conv["project_id"])
                db.execute(
                    "UPDATE threads SET project_id = ?, updated_at = ? WHERE id = ?",
                    (project_id, now, conversation_id),
                )
                from connections.account_holds import refresh_thread_holds

                refresh_thread_holds(conversation_id, db=db)
                if changed:
                    from plans.public import rehome

                    rehome(conversation_id, db=db)
                    updated = dict(conv)
                    updated["project_id"] = project_id
                    append_agent_roster_transition(
                        db,
                        before=conv,
                        after=updated,
                        summary=f"Agent responsibility map updated: {conv['title'] or 'Untitled'}",
                    )
                return dict(conv), project_name, changed

        moved = await run_in_db(_query)
        if isinstance(moved, ToolResultText):
            return moved
        conv, project_name, changed = moved
        if changed:
            from thread.runtime_boundary import post_context_boundary_effects

            await post_context_boundary_effects(
                conversation_id,
                user_id=None,
                reason="thread_context_changed",
            )

        if project_id:
            return (
                f"Conversation '{conv['title']}' attached to project '{project_name}'. "
                "Project context will load on next turn."
            )
        old_project = conv["project_id"]
        return f"Conversation '{conv['title']}' detached from project. Was: {old_project}"
