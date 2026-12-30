"""What a plan mutation's reply carries for the step it starts: its trials and its standards."""
from core.lesson_delivery import attach_at_start, attach_at_worker_read
from core.step_standards_attach import attach_listing

__all__ = ["attach_at_worker_read", "attach_plan_result"]


def attach_plan_result(db, result: object, thread_id: str, direct_node: bool) -> None:
    """Attach trials and standards to the task actually selected by a plan mutation.

    A selected step that was not started gets the later-read listing of its standards files only.
    """
    from plans.public import TASK_STARTED_HOWS

    result = getattr(result, "result", result)
    if not isinstance(result, dict):
        return
    node = result.get("node") if direct_node else None
    after = result.get("next")
    selected = after.get("selected") if isinstance(after, dict) else None
    node_id = (str(node["id"]) if isinstance(node, dict) and node.get("kind") == "task" and node.get("id")
               else str(selected["id"]) if isinstance(selected, dict) and selected.get("how") in TASK_STARTED_HOWS
               else None)
    if node_id:
        attach_at_start(db, result, thread_id=thread_id, node_id=node_id)
    elif isinstance(selected, dict) and selected.get("id"):
        attach_listing(db, selected, thread_id=thread_id, node_id=str(selected["id"]))
