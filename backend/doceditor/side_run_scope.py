"""Bind a comment side run's every tool call to its page claim and its page.

The claim row is read by the fork id on every call, so once the claim is gone (released, blocked
or taken by a restart's reconcile) every call is refused, reads included. Page writes and comment
tools must name the page: a path resolves against the run's working folder and is compared by its
real path, so a relative path, a symlink or another file that is not the page is refused, the way
``review_fork_scope.authorize_tool`` binds a review's document. The plan calls let through are
reading the page's task by its id and adding a follow-up to it; every other plan call is refused. An
add_follow_up whose params isn't an object is answered with the exact call and never reaches the tool,
which could parse a string into params naming another task.
"""

from __future__ import annotations

from pathlib import Path

_PAGE_WRITES = frozenset({"edit_file", "multi_edit"})
_PLAN_TOOLS = frozenset({"plan_read", "plan_update"})


def page_of(db, fork_id: str):
    """The side run's claim joined to its page (``artifact_id``, ``path``, ``doc``), or None once it is gone."""
    from doceditor import page_claims
    from plans import public

    claim = db.execute("SELECT * FROM doc_page_claims WHERE fork_id=? AND holder='fork'", (fork_id,)).fetchone()
    if claim is None:
        return None
    artifact_id = page_claims.page_artifact(db, str(claim["node_id"]))
    if artifact_id is None:
        return None
    artifact = db.execute("SELECT path FROM artifact_identities WHERE id=?", (artifact_id,)).fetchone()
    return {**dict(claim), "artifact_id": artifact_id, "path": artifact["path"] if artifact else None,
            "doc": public.artifact_name(db, artifact_id)}


def authorize_tool(request, name: str, arguments: dict) -> None:
    """Return when the side run may make this call; raise ``PermissionError`` with the whole refusal otherwise."""
    from doceditor.comments import thread_root_on
    from infra.database import get_db
    from prompts.comment_side_run import PAGE_GONE_REFUSAL, SCOPE_REFUSAL

    db = get_db()
    try:
        page = page_of(db, request.fork_id)
        if page is None or page["thread_id"] != request.thread_id:
            raise PermissionError(PAGE_GONE_REFUSAL)
        if name in _PLAN_TOOLS:
            if not _page_task_call(name, arguments, str(page["node_id"])):
                raise PermissionError(_plan_refusal(db, str(page["node_id"]), _malformed_follow_up(name, arguments)))
            return
        refusal = SCOPE_REFUSAL.format(page=page_label(page, request.working_dir))
        if name in _PAGE_WRITES:
            if not _is_page(arguments.get("path"), page["path"], request.working_dir):
                raise PermissionError(refusal)
            return
        if not name.startswith("doc_"):
            return
        if arguments.get("doc_path") and not _is_page(arguments["doc_path"], page["path"], request.working_dir):
            raise PermissionError(refusal)
        if arguments.get("artifact_id") and arguments["artifact_id"] != page["artifact_id"]:
            # The page's name or path where its id goes names the page wrongly: say how to name it.
            named = arguments["artifact_id"] == page["doc"] or _is_page(
                arguments["artifact_id"], page["path"], request.working_dir)
            raise PermissionError(_no_page_named(page, request.working_dir) if named else refusal)
        for key in ("parent_id", "comment_id"):
            if arguments.get(key) and thread_root_on(db, arguments[key], page["artifact_id"]) is None:
                raise PermissionError(refusal)
        if not any(arguments.get(key) for key in ("doc_path", "artifact_id", "parent_id", "comment_id")):
            raise PermissionError(_no_page_named(page, request.working_dir))
    finally:
        db.close()


def _no_page_named(page, working_dir: str) -> str:
    """The refusal for a page tool call that names no page, or gives the page's name or path as its
    artifact_id: the page as the call takes it."""
    from prompts.comment_side_run import NO_PAGE_NAMED

    key, value = page_key(page, working_dir)
    return NO_PAGE_NAMED.format(key=key, value=value)


def page_key(page, working_dir: str) -> tuple[str, str]:
    """How a comment tool call names the page, as the instruction and the no-page refusal say it: doc_path
    with the path its tools take, or artifact_id for a page with no stored path."""
    if page["path"]:
        return "doc_path", tool_path(page["path"], working_dir)
    return "artifact_id", str(page["artifact_id"])


def _plan_refusal(db, node_id: str, follow_up: bool = False) -> str:
    """The plan refusal naming the page's task by its ids, or the exact follow-up call at its current revision
    when ``follow_up``; the page-gone refusal once that task can't be read."""
    from plans import public
    from prompts.comment_side_run import PAGE_GONE_REFUSAL, PLAN_REFUSAL, follow_up_call

    try:
        node = public.get_node(node_id, db=db)
    except public.PlanError:
        return PAGE_GONE_REFUSAL
    if follow_up:
        return follow_up_call(node_id=node.id, plan_id=node.plan_id, revision=node.revision)
    return PLAN_REFUSAL.format(node_id=node.id, plan_id=node.plan_id)


def _malformed_follow_up(name: str, arguments: dict) -> bool:
    """An add_follow_up whose params isn't an object (a list of keys, a string), whatever task it may name."""
    return (name == "plan_update" and arguments.get("operation") == "add_follow_up"
            and not isinstance(arguments.get("params"), dict))


def _page_task_call(name: str, arguments: dict, node_id: str) -> bool:
    """A read of the page's task in the agent's own plan, or adding one follow-up to that task."""
    if name == "plan_read":
        return arguments.get("node_id") == node_id and not arguments.get("thread_id")
    params = arguments.get("params")
    return (arguments.get("operation") == "add_follow_up" and isinstance(params, dict)
            and params.get("node_id") == node_id)


def working_dir_of(db, thread_id: str) -> str:
    """The folder the agent's runs resolve relative paths against: its project's folder, else the workspace."""
    from subagents.codex_runtime_support import resolve_working_dir

    thread = db.execute("SELECT project_id FROM threads WHERE id=?", (thread_id,)).fetchone()
    return resolve_working_dir(thread["project_id"] if thread else None, db)


def page_label(page, working_dir: str) -> str:
    """How the instruction and the scope refusal name the page: its name, then its path as the run's
    tools take it; the name alone for a page with no path."""
    if not page["path"]:
        return page["doc"]
    return f"{page['doc']} ({tool_path(page['path'], working_dir)})"


def tool_path(page_path: str, working_dir: str) -> str:
    """The page's path as the run's read and edit tools take it: relative to the run's working folder
    when the page is inside it, otherwise absolute. :func:`_is_page` resolves either back to the page."""
    page = Path(page_path).resolve()
    try:
        return page.relative_to(Path(working_dir).resolve()).as_posix()
    except ValueError:
        return str(page)


def _is_page(selected, page_path, working_dir) -> bool:
    if not selected or not page_path:
        return False
    chosen = Path(str(selected)).expanduser()
    if not chosen.is_absolute():
        chosen = Path(working_dir) / chosen
    return chosen.resolve() == Path(page_path).resolve()
