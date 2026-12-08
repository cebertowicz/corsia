"""Standards files delivered with a workflow step, and one receipt per file.

A workflow step (a plan task with a ``workflow_ref``) is governed by up to three
files, widest scope first: ``shared/standards/<workflow_ref>.md`` in the
workspace, in the project, and in the agent that owns the plan (never a worker
attached to the step). The doer receives each attached file whole in the plan
reply it gets when it starts the step, under its own ``standards`` key beside
``trial_lessons``. Later reads of the step list the paths and the revision sent.

Rules this module keeps:

- Never in a wake: a wake can be dropped before any Turn reads it, and only a
  reply a Turn received writes a receipt.
- The path comes from an opaque value, so the name must match the skill-name
  pattern and the resolved file must stay inside that scope's ``shared/standards/``.
- A file is attached only when it is registered to the workflow's owner (or, when
  the install records none, to the lead of its scope).
- Files are read, hashed and owner-checked before any write lock is taken, with no
  subprocess in it. A receipt is written only for a ``(node, path, sha256, kind)``
  not already recorded, re-read under the lock.
- Whole files only, while they fit the budget left in the reply. A file that does
  not fit is named by path and receipted ``named``. Nothing is cut.
- Nothing here writes plan tables, and nothing about standards fails a plan call.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Callable
import uuid

from loguru import logger

from core.skill_validation import _SKILL_DIR_RE
from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from infra.time import utc_now_iso

NOTICE_FIRST = (
    "Standards for this step, widest scope first. Work to them, and check your result against them "
    "before you finish the step. This is the only time their full text is sent; if it later leaves "
    "your context, read the paths below."
)
NOTICE_LATER = "Their text was sent when this step started. If it is no longer in your context, read the file."
NOT_ATTACHED = (
    "Not attached: its registered owner is not this workflow's owner, so it is not a standard for this step. "
    "Don't follow it as one. Carry on with the files above."
)
READ_ERROR = "Could not be read ({detail}). Carry on without it and say in your result that this standard was missing."
RECEIPT_ERROR = (
    "The text above was sent, but the record that you received it was not saved. Nothing for you to do."
)
NAMED_NOTE = "Too long to include here. Read this file before you work on the step."
CHANGED_SINCE = "current revision {revision}; read the file for the current text."
WAKE_LINE = "Standards for this step: {files}. Their text comes with your first read of the step."

#: The scopes a step's files come from, widest first.
SCOPES = ("workspace", "project", "agent")
_SHA_SHOWN = 8


@dataclass(frozen=True)
class StandardsFile:
    """One standards file found for a step, as read before any lock."""

    scope: str
    scope_id: str
    path: str
    sha256: str | None = None
    size: int | None = None
    text: str | None = None
    error: str | None = None
    #: False when the owner check refused it: it is named under ``not_attached``, never read.
    attached: bool = True

    @property
    def revision(self) -> str | None:
        return None if self.sha256 is None else self.sha256[:_SHA_SHOWN]


def _scope_roots(db: sqlite3.Connection, owner: str) -> list[tuple[str, str, Path]]:
    """The scope roots above a plan owned by thread ``owner``: workspace, project, then the agent's own."""
    from core.workspace_layout import resolve_project_root, resolve_thread_root, resolve_workspace_root
    from infra import config
    from infra.conductor import WORKSPACE_SCOPE

    workspace = resolve_workspace_root(config.WORKSPACE)
    roots: list[tuple[str, str, Path]] = [("workspace", WORKSPACE_SCOPE, workspace)]
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (owner,)).fetchone()
    project_id = row["project_id"] if row is not None else None
    scope_root = workspace
    if project_id:
        project_root = resolve_project_root(config.WORKSPACE, str(project_id), db=db)
        if project_root is not None:
            roots.append(("project", str(project_id), project_root))
            scope_root = project_root
    try:
        roots.append(("agent", owner, resolve_thread_root(scope_root, owner)))
    except (OSError, ValueError):
        pass
    return roots


def _guarded_file(root: Path, workflow_ref: str) -> Path | None:
    """The standards file for ``workflow_ref`` under ``root``, or None when absent or outside ``shared/standards/``."""
    if not _SKILL_DIR_RE.fullmatch(workflow_ref):
        return None
    standards = (root / "shared" / "standards").resolve(strict=False)
    candidate = (standards / f"{workflow_ref}.md").resolve(strict=False)
    if candidate.parent != standards:
        return None
    return candidate if candidate.is_file() else None


def _owner_of(db: sqlite3.Connection, path: Path) -> str | None:
    """The thread a file is registered to, or None when it is unregistered."""
    from registry import service

    identity = service.resolve_file_identity(str(path), db=db)
    return None if identity is None else identity["parent_thread_id"]


def _workflow_owner(db: sqlite3.Connection, owner: str, workflow_ref: str) -> str | None:
    """The workflow's recorded owner, or None when the install records none (shipped, or not assigned)."""
    from tools.workflow_owners import thread_workflow_owners

    entry = thread_workflow_owners(owner, db).get(workflow_ref)
    return None if entry is None else entry.owner


def _scope_lead(db: sqlite3.Connection, scope: str, scope_id: str, owner: str) -> str | None:
    from infra.conductor import get_scope_coordinator

    return owner if scope == "agent" else get_scope_coordinator(scope_id, db=db)


def resolve_files(db: sqlite3.Connection, node_id: str, *, read: bool = True) -> list[StandardsFile]:
    """The standards files for a step, widest scope first; empty for a task that is no workflow step.

    Reads, hashes and owner-checks each file; call it before any write lock. ``read=False`` stops
    after the owner check, for naming the files without their text.
    """
    from plans import public

    node = db.execute("SELECT workflow_ref FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    ref = None if node is None else node["workflow_ref"]
    if not ref or not _SKILL_DIR_RE.fullmatch(str(ref)):
        return []
    owner = public.node_owner_thread(node_id, db=db)
    if owner is None:
        return []
    found: list[tuple[str, str, Path]] = []
    seen: set[Path] = set()
    for scope, scope_id, root in _scope_roots(db, owner):
        path = _guarded_file(root, str(ref))
        if path is not None and path not in seen:
            seen.add(path)
            found.append((scope, scope_id, path))
    if not found:
        return []
    expected_owner = _workflow_owner(db, owner, str(ref))
    files: list[StandardsFile] = []
    for scope, scope_id, path in found:
        expected = expected_owner or _scope_lead(db, scope, scope_id, owner)
        if expected is None or _owner_of(db, path) != expected:
            files.append(StandardsFile(scope, scope_id, str(path), attached=False))
        elif not read:
            files.append(StandardsFile(scope, scope_id, str(path)))
        else:
            files.append(_read(scope, scope_id, path))
    return files


def _read(scope: str, scope_id: str, path: Path) -> StandardsFile:
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return StandardsFile(scope, scope_id, str(path), error=READ_ERROR.format(detail="not valid UTF-8"))
    except OSError as exc:
        detail = exc.strerror or type(exc).__name__
        return StandardsFile(scope, scope_id, str(path), error=READ_ERROR.format(detail=detail))
    return StandardsFile(
        scope, scope_id, str(path), sha256=hashlib.sha256(data).hexdigest(), size=len(data), text=text,
    )


def wake_line(db: sqlite3.Connection, node_id: str) -> str | None:
    """The line a wake about ``node_id`` appends, naming its files; None when it has none.

    Names only: nothing is read or hashed, and no receipt exists for a wake.
    """
    files = [f for f in resolve_files(db, node_id, read=False) if f.attached]
    if not files:
        return None
    return WAKE_LINE.format(files=", ".join(f"{f.path} ({f.scope})" for f in files))


_Key = tuple[str, str | None, str]


def _recorded(db: sqlite3.Connection, node_id: str) -> tuple[set[_Key], dict[str, str]]:
    """A step's receipts: the ``(path, sha256, kind)`` keys, and the last revision delivered per path."""
    keys: set[_Key] = set()
    delivered: dict[str, str] = {}
    for row in db.execute(
        "SELECT path, sha256, kind FROM step_standards_receipts WHERE node_id=? ORDER BY created_at, id",
        (node_id,),
    ):
        keys.add((row["path"], row["sha256"], row["kind"]))
        if row["kind"] == "delivered" and row["sha256"]:
            delivered[row["path"]] = row["sha256"]
    return keys, delivered


def _entry(file: StandardsFile, **more: str) -> dict[str, str]:
    return {"scope": file.scope, "path": file.path, **more}


def _sent_entry(file: StandardsFile, sent: str) -> dict[str, str]:
    entry = _entry(file, revision_sent=sent[:_SHA_SHOWN])
    if file.sha256 is not None and file.sha256 != sent:
        entry["changed_since"] = CHANGED_SINCE.format(revision=file.revision)
    return entry


def listing(files: list[StandardsFile], delivered: dict[str, str]) -> dict | None:
    """The reply fragment for a read that delivers nothing: each attached file's path and the revision sent."""
    entries = [
        _sent_entry(f, delivered[f.path]) if f.path in delivered else _entry(f)
        for f in files if f.attached and f.error is None
    ]
    if not entries:
        return None
    standards: dict = {"files": entries}
    if delivered:
        standards["notice"] = NOTICE_LATER
    return standards


@dataclass
class _Plan:
    """What one delivery says and the receipt rows it needs."""

    standards: dict | None
    rows: list[tuple[StandardsFile, str, str | None]] = field(default_factory=list)


def _plan(files: list[StandardsFile], keys: set[_Key], delivered: dict[str, str], base: dict) -> _Plan:
    """Decide, for each file, whole text, named, or already sent, within the reply's remaining budget."""
    sent: list[dict] = []
    fresh: list[dict] = []
    named: list[dict] = []
    errors: list[dict] = []
    not_attached: list[dict] = []
    rows: list[tuple[StandardsFile, str, str | None]] = []

    def assemble() -> dict:
        standards: dict = {}
        shown = [*fresh, *sent]
        if shown:
            standards["notice"] = NOTICE_FIRST if fresh else NOTICE_LATER
            standards["files"] = shown
        for key, value in (("named", named), ("errors", errors), ("not_attached", not_attached)):
            if value:
                standards[key] = value
        return standards

    for file in files:
        if not file.attached:
            not_attached.append(_entry(file, reason=NOT_ATTACHED))
        elif file.error is not None:
            errors.append(_entry(file, error=file.error))
            if (file.path, None, "named") not in keys:
                rows.append((file, "named", file.error))
        elif file.path in delivered:
            sent.append(_sent_entry(file, delivered[file.path]))
        else:
            whole = _entry(file, revision=str(file.revision), text=str(file.text))
            fresh.append(whole)
            if _estimate_tokens(json.dumps({**base, "standards": assemble()}, sort_keys=True)) <= (
                HARNESS_TOOL_RESULT_BUDGET_TOKENS
            ):
                if (file.path, file.sha256, "delivered") not in keys:
                    rows.append((file, "delivered", None))
            else:
                fresh.pop()
                named.append(_entry(file, revision=str(file.revision), note=NAMED_NOTE))
                if (file.path, file.sha256, "named") not in keys:
                    rows.append((file, "named", None))
    standards = assemble()
    return _Plan(standards or None, rows)


def _insert(tx: sqlite3.Connection, *, node_id: str, thread_id: str, turn_id: str | None,
            rows: list[tuple[StandardsFile, str, str | None]]) -> None:
    """Insert the rows not recorded yet, re-reading under the lock so overlapping calls write each once."""
    keys, _ = _recorded(tx, node_id)
    for file, kind, error in rows:
        key = (file.path, file.sha256, kind)
        if key in keys:
            continue
        keys.add(key)
        tx.execute(
            """INSERT INTO step_standards_receipts
                   (id, node_id, thread_id, turn_id, scope_kind, scope_id, path, sha256, bytes, created_at, kind, error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, node_id, thread_id, turn_id, file.scope, file.scope_id, file.path,
             file.sha256, file.size, utc_now_iso(), kind, error),
        )


def _turn_id() -> str | None:
    from infra.state.context import _current_turn_identity

    turn = getattr(_current_turn_identity.get(), "turn_id", None)
    return turn if isinstance(turn, str) and turn else None


def _due(plan: _Plan) -> bool:
    """Whether a delivery still owes the doer text or news: whole text now, a named file or a read error."""
    standards = plan.standards or {}
    return bool(standards.get("named") or standards.get("errors")
                or any("text" in entry for entry in standards.get("files", ())))


class StepStandards:
    """One delivery of a step's standards into the reply ``facts`` the caller is building.

    ``prepare`` reads files before any lock; ``in_trial_draw`` hands the receipts to the
    ``trial_draw`` transaction when the reply draws trials; ``finish`` writes them in a
    transaction of their own when nothing else did, and sets ``facts['standards']``. A
    failed receipt write is reported in the reply and never retried.
    """

    def __init__(self, db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
        self._db, self._facts, self._thread_id, self._node_id = db, facts, thread_id, node_id
        self._files: list[StandardsFile] = []
        self._keys: set[_Key] = set()
        self._delivered: dict[str, str] = {}
        self._plan: _Plan | None = None
        self._in_trial_draw = False
        self._receipt_failed = False

    def prepare(self) -> bool:
        """Find and read the step's files; False when it has none and the reply stays as it is."""
        self._files = resolve_files(self._db, self._node_id)
        if not self._files:
            return False
        self._keys, self._delivered = _recorded(self._db, self._node_id)
        return True

    def _decide(self, base: dict) -> _Plan:
        if self._plan is None:
            self._plan = _plan(self._files, self._keys, self._delivered, base)
        return self._plan

    def in_trial_draw(self, delivered_trials: list[dict[str, str]]) -> Callable[[sqlite3.Connection], None] | None:
        """The receipts' write for the ``trial_draw`` transaction, sized after the trials this reply carries."""
        base = {**self._facts, **({"trial_lessons": delivered_trials} if delivered_trials else {})}
        plan = self._decide(base)
        if not plan.rows:
            return None
        self._in_trial_draw = True
        return lambda tx: self._write_in(tx, plan)

    def _write_in(self, tx: sqlite3.Connection, plan: _Plan) -> None:
        """Insert inside the caller's transaction as a savepoint: a refused insert never undoes the trials."""
        from infra.database import write_transaction

        try:
            with write_transaction(tx, scope="standards_receipts") as inner:
                _insert(inner, node_id=self._node_id, thread_id=self._thread_id, turn_id=_turn_id(), rows=plan.rows)
        except Exception:  # noqa: BLE001 - a receipt failure is reported, never raised
            logger.exception("standards receipt write failed for step {}", self._node_id)
            self._receipt_failed = True

    def finish(self, *, only_due: bool = False) -> None:
        """Write receipts nothing else wrote, then put the fragment (and any receipt error) in the reply.

        ``only_due`` leaves the reply alone unless some file's text, or news of one, is still owed.
        """
        plan = self._decide(self._facts)
        if only_due and not _due(plan):
            return
        if plan.rows and not self._in_trial_draw:
            self._write_alone(plan)
        if plan.standards is not None:
            self._facts["standards"] = plan.standards
            if self._receipt_failed:
                self._facts["receipt_error"] = RECEIPT_ERROR

    def _write_alone(self, plan: _Plan) -> None:
        from infra.database import write_transaction

        try:
            with write_transaction(self._db, scope="standards_receipts") as tx:
                _insert(tx, node_id=self._node_id, thread_id=self._thread_id, turn_id=_turn_id(), rows=plan.rows)
        except Exception:  # noqa: BLE001 - a receipt failure is reported, never raised
            logger.exception("standards receipt write failed for step {}", self._node_id)
            self._receipt_failed = True

    def trial_draw_failed(self) -> None:
        """The ``trial_draw`` transaction that was to carry the receipts failed: they were not saved, and not retried."""
        if self._in_trial_draw:
            self._receipt_failed = True


def attach_listing(db: sqlite3.Connection, facts: dict, *, node_id: str) -> None:
    """Add the later-read form (paths and the revision sent) to a read of a step; a failure never fails the read."""
    try:
        if "standards" in facts:
            return
        files = resolve_files(db, node_id)
        if not files:
            return
        _, delivered = _recorded(db, node_id)
        fragment = listing(files, delivered)
        if fragment is not None:
            facts["standards"] = fragment
    except Exception:  # noqa: BLE001 - standards never fail a plan read
        logger.exception("standards listing failed for step {}", node_id)


def deliver_alone(
    db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str, only_due: bool = False,
) -> None:
    """Deliver at a point that draws no trials: the doer's first read or plan call after a wake."""
    try:
        delivery = StepStandards(db, facts, thread_id=thread_id, node_id=node_id)
        if delivery.prepare():
            delivery.finish(only_due=only_due)
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards delivery failed for step {}", node_id)
        facts["receipt_error"] = RECEIPT_ERROR


def _doing(db: sqlite3.Connection, thread_id: str, node_id: str | None) -> str | None:
    """The workflow step ``thread_id`` runs in its own plan: ``node_id``, or its current task when None."""
    from plans.public import attributed_selection

    if node_id is not None and db.execute(
        "SELECT 1 FROM plan_nodes WHERE id=? AND workflow_ref IS NOT NULL", (node_id,),
    ).fetchone() is None:
        return None
    selected = attributed_selection(db, thread_id)
    current = None if selected is None else str(selected["node_id"])
    if current is None or (node_id is not None and current != node_id):
        return None
    if node_id is None and db.execute(
        "SELECT 1 FROM plan_nodes WHERE id=? AND workflow_ref IS NOT NULL", (current,),
    ).fetchone() is None:
        return None
    return current


def attach_at_own_read(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str | None) -> None:
    """Add a step's standards to a read of the caller's own plan.

    The doer's first read of its current step after a wake, slot return or watch
    return delivers them (a status read only when they are due); any other read
    of a step lists its files and the revision sent. Draws no trials.
    """
    try:
        current = _doing(db, thread_id, node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan read
        logger.exception("standards attribution failed for {}", node_id)
        return
    if current is not None:
        deliver_alone(db, facts, thread_id=thread_id, node_id=current, only_due=node_id is None)
    elif node_id is not None:
        attach_listing(db, facts, node_id=node_id)


def attach_at_call(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str) -> None:
    """Add a step's standards to the doer's first plan call on it, when the result carries none yet."""
    if "standards" in facts:
        return
    try:
        current = _doing(db, thread_id, node_id)
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards attribution failed for {}", node_id)
        return
    if current is not None:
        deliver_alone(db, facts, thread_id=thread_id, node_id=current, only_due=True)


def run_with_standards(db: sqlite3.Connection, facts: dict, *, thread_id: str, node_id: str, draw: Callable):
    """Run the trial ``draw`` with this step's standards riding in its transaction; return the draw's result.

    ``draw(extra)`` is the trial draw, given the receipts' write (or None). The standards are read before
    its transaction opens, and a failure of theirs never fails the draw or the plan call.
    """
    standards: StepStandards | None = None
    try:
        standards = StepStandards(db, facts, thread_id=thread_id, node_id=node_id)
        if not standards.prepare():
            standards = None
    except Exception:  # noqa: BLE001 - standards never fail a plan call
        logger.exception("standards delivery failed for step {}", node_id)
        standards = None
    try:
        return draw(None if standards is None else standards.in_trial_draw)
    except Exception:
        if standards is not None:
            standards.trial_draw_failed()
        raise
    finally:
        if standards is not None:
            try:
                standards.finish()
            except Exception:  # noqa: BLE001 - standards never fail a plan call
                logger.exception("standards delivery failed for step {}", node_id)
