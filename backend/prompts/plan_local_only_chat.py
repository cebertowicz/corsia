"""What a plan notice says in place of the words of a chat marked Local only, or of a deleted one."""

#: Names for ``plan_wakes.WAKE_PREREQUISITE_SETTLED``: the reader's own task and what to do stay.
LOCAL_ONLY_CHAT_TASK = {"prerequisite": "A task", "owner": "a Local only chat"}
#: ``plan_wakes.WAKE_CONDUCTOR_TASK_SETTLED`` without the task's title, its chat's name or how it went.
WAKE_LOCAL_ONLY_CHAT_TASK_SETTLED = (
    "[CORSIA plan] The task you added in a Local only chat's plan {outcome}. Its words are withheld."
    " Check that the outcome is what you needed; add a new task if it is not."
)
#: What a listed task waits on, keyed by the wait's reason key; within ``close_next_bounds.WAIT_MAX_BYTES``.
LOCAL_ONLY_CHAT_WAITS = {
    "dependency": "Waiting for a task in a Local only chat's plan",
    "dependency_failed": "A task in a Local only chat's plan failed",
}
#: The rule for a deleted chat, and what a listed task waits on there: a failed task, or a phase that deleting
#: the chat left open because its steps had all ended. Nobody can write to that plan again, so neither wait
#: ends by itself. Same keys and size.
DELETED_CHAT = "This chat was deleted."
DELETED_CHAT_WAITS = {
    "dependency": "Waits on work in a deleted chat's plan; nobody will finish it",
    "dependency_failed": "A task in a deleted chat's plan failed",
}
