"""Standards files delivered with a workflow step, and one receipt per file.

A workflow step (a plan task with a ``workflow_ref``) is governed by up to three
files, widest scope first: ``shared/standards/<workflow_ref>.md`` in the
workspace, in the project, and in the agent that owns the plan (never a worker
attached to the step). The doer receives each attached file whole in the plan
reply it gets when it starts the step, under its own ``standards`` key beside
``trial_lessons``. Later reads of the step list the paths and the revision sent.

Rules this module keeps (the reply's wording is in ``core.step_standards_reply``; the attach
points are in ``core.step_standards_attach``):

- Never in a wake: a wake can be dropped before any Turn reads it, and only a
  reply a Turn received writes a receipt.
- The path comes from an opaque value, so the name must match the skill-name
  pattern and the resolved file must stay inside that scope's ``shared/standards/``.
- A file is attached only when its registered owner is allowed for it. The rule and its
  one read of the workflow's owner are registry.instruction_owners'; an ownership change
  asks the same question of the same file and gets the same answer.
- Files are read, hashed and owner-checked before any write lock is taken, with no
  subprocess in it. A receipt is written only for a ``(node, path, sha256, kind)``
  not already recorded, re-read under the lock.
- Whole files only, while they fit the budget left in the reply (kept by ``_plan`` in
  ``core.step_standards_reply``, which sizes the reply). A file that does not fit is
  named by path and receipted ``named``. Nothing is cut.
- Nothing here writes plan tables, and nothing about standards fails a plan call.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import sqlite3
from typing import Callable
import uuid

from loguru import logger

from core.skill_validation import _SKILL_DIR_RE
from core.step_standards_reply import _SHA_SHOWN, Others, _Plan, _due, _plan
from core.step_standards_told import told_of_others
from infra.time import utc_now_iso

READ_ERROR = "Could not be read ({detail}). Carry on without it and say in your result that this standard was missing."
RECEIPT_ERROR = (
    "The text above was sent, but the record that you received it was not saved. Nothing for you to do."
)

#: The scopes a step's files come from, widest first.
SCOPES = ("workspace", "project", "agent")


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
    from infra.conductor import WORKSPACE_SCOPE
    from infra.config import WORKSPACE

    workspace = resolve_workspace_root(WORKSPACE)
    roots: list[tuple[str, str, Path]] = [("workspace", WORKSPACE_SCOPE, workspace)]
    row = db.execute("SELECT project_id FROM threads WHERE id=?", (owner,)).fetchone()
    project_id = row["project_id"] if row is not None else None
    scope_root = workspace
    if project_id:
        project_root = resolve_project_root(WORKSPACE, str(project_id), db=db)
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


def _workflow_ref(db: sqlite3.Connection, node_id: str) -> str | None:
    """The step's workflow ref, or None for an unknown node, a plain task, or a ref outside the name pattern.

    Read through ``plans.public.node_row``, the facade's whole-node read; an unknown node is not a step.
    """
    from plans import public

    try:
        ref = public.node_row(db, node_id)["workflow_ref"]
    except public.PlanError:
        return None
    return str(ref) if ref and _SKILL_DIR_RE.fullmatch(str(ref)) else None


def _candidate_paths(db: sqlite3.Connection, owner: str, ref: str) -> list[tuple[str, str, Path]]:
    """The scope files that exist for a step's ref, widest scope first, each path once. Nothing is read."""
    found: list[tuple[str, str, Path]] = []
    seen: set[Path] = set()
    for scope, scope_id, root in _scope_roots(db, owner):
        path = _guarded_file(root, ref)
        if path is not None and path not in seen:
            seen.add(path)
            found.append((scope, scope_id, path))
    return found


def resolve_files(db: sqlite3.Connection, node_id: str, *, read: bool = True) -> list[StandardsFile]:
    """The standards files for a step, widest scope first; empty for a task that is no workflow step.

    Reads, hashes and owner-checks each file; call it before any write lock. ``read=False`` stops
    after the owner check, for naming the files without their text.
    """
    from plans import public

    ref = _workflow_ref(db, node_id)
    if ref is None:
        return []
    owner = public.node_owner_thread(node_id, db=db)
    if owner is None:
        return []
    found = _candidate_paths(db, owner, ref)
    if not found:
        return []
    from registry.instruction_owners import InstructionFile, is_allowed_owner, recorded_owner

    files: list[StandardsFile] = []
    for scope, scope_id, path in found:
        file = InstructionFile(path, scope, scope_id, scope_id if scope == "project" else None, ref)
        if not is_allowed_owner(recorded_owner(path, db=db), file, db=db):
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


_Key = tuple[str, str | None, str]


@dataclass
class Recorded:
    """A step's receipts: the ``(path, sha256, kind)`` keys, and the last revision delivered per path.

    ``delivered_to`` is the thread that last revision went to. ``named_to`` holds the ``(path, thread)``
    pairs of the files too long to send, for the threads that were only told where they are.
    """

    keys: set[_Key] = field(default_factory=set)
    delivered: dict[str, str] = field(default_factory=dict)
    delivered_to: dict[str, str] = field(default_factory=dict)
    named_to: set[tuple[str, str]] = field(default_factory=set)


def _recorded(db: sqlite3.Connection, node_id: str) -> Recorded:
    recorded = Recorded()
    for row in db.execute(
        "SELECT path, sha256, kind, thread_id FROM step_standards_receipts WHERE node_id=? ORDER BY created_at, id",
        (node_id,),
    ):
        recorded.keys.add((row["path"], row["sha256"], row["kind"]))
        if row["kind"] == "delivered" and row["sha256"]:
            recorded.delivered[row["path"]] = row["sha256"]
            recorded.delivered_to[row["path"]] = row["thread_id"]
        elif row["sha256"]:
            recorded.named_to.add((row["path"], row["thread_id"]))
    return recorded


def attached_revisions(db: sqlite3.Connection, node_id: str) -> list[tuple[str, str | None]]:
    """Each attached file's path, widest scope first, with the revision this step was sent, or None.

    No file's text is read. The owner check reads workflows from disk, so no caller runs
    this inside a write transaction.
    """
    files = [file for file in resolve_files(db, node_id, read=False) if file.attached]
    if not files:
        return []
    delivered = _recorded(db, node_id).delivered
    return [(f.path, delivered[f.path][:_SHA_SHOWN] if f.path in delivered else None) for f in files]


def candidate_files(db: sqlite3.Connection, node_id: str) -> list[tuple[str, str, Path]]:
    """The standards files that exist for a step, widest scope first; empty for a task that is no workflow step.

    Names them only: nothing is read, hashed or owner-checked.
    """
    from plans import public

    ref = _workflow_ref(db, node_id)
    if ref is None:
        return []
    owner = public.node_owner_thread(node_id, db=db)
    return [] if owner is None else _candidate_paths(db, owner, ref)


def may_owe(
    db: sqlite3.Connection, node_id: str, found: list[tuple[str, str, Path]] | None = None,
) -> bool:
    """Whether the step can still owe the doer text or news, answered before the full resolution.

    The request path asks this cheap question first, from receipts and each candidate file's current
    revision only: no owner scan, no workflow-owner or registry lookups, no reply sizing. It answers
    False only where the full delivery would attach nothing, because every candidate's text is
    already delivered or news of its exact revision is receipted. Anything it cannot prove owes —
    including a file the owner check alone would refuse — still pays the full resolution.
    ``found`` is the step's ``candidate_files`` when the caller already holds them.
    """
    if found is None:
        found = candidate_files(db, node_id)
    if not found:
        return False
    recorded = _recorded(db, node_id)
    keys, delivered = recorded.keys, recorded.delivered
    for _scope, _scope_id, path in found:
        name = str(path)
        if name in delivered:
            continue
        try:
            data = path.read_bytes()
            data.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            sha = None  # unreadable: its error news carries no sha, exactly as _read receipts it
        else:
            sha = hashlib.sha256(data).hexdigest()
        if (name, sha, "named") in keys:
            continue  # news of this exact revision was sent and receipted
        return True
    return False


def _insert(tx: sqlite3.Connection, *, node_id: str, thread_id: str, turn_id: str | None,
            rows: list[tuple[StandardsFile, str, str | None]]) -> None:
    """Insert the rows not recorded yet, re-reading under the lock so overlapping calls write each once."""
    keys = _recorded(tx, node_id).keys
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
        self._recorded = Recorded()
        self._others: Others | None = None
        self._plan: _Plan | None = None
        self._in_trial_draw = False
        self._receipt_failed = False

    def prepare(self) -> bool:
        """Find and read the step's files; False when it has none and the reply stays as it is."""
        self._files = resolve_files(self._db, self._node_id)
        if not self._files:
            return False
        self._recorded = _recorded(self._db, self._node_id)
        self._others = told_of_others(
            self._db, reader=self._thread_id, node_id=self._node_id, files=self._files, recorded=self._recorded)
        return True

    def _decide(self, base: dict) -> _Plan:
        if self._plan is None:
            self._plan = _plan(self._files, self._recorded.keys, self._recorded.delivered, base, self._others)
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

    def finish(self, *, only_due: bool = False, trial_lessons: list[dict] | None = None) -> None:
        """Write receipts nothing else wrote, then put the fragment (and any receipt error) in the reply.

        ``only_due`` leaves the reply alone unless some file's text, or news of one, is still owed.
        ``trial_lessons`` are the lessons the caller will add to the reply after this returns — the
        trial draw returns already-recorded text without ever consulting ``in_trial_draw`` — so the
        budget is sized against the reply as it will actually be sent.
        """
        base = {**self._facts, "trial_lessons": trial_lessons} if trial_lessons else self._facts
        plan = self._decide(base)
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
