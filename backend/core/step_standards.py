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
    expected_owner = _workflow_owner(db, owner, ref)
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


def may_owe(db: sqlite3.Connection, node_id: str) -> bool:
    """Whether the step can still owe the doer text or news, answered before the full resolution.

    The request path asks this cheap question first, from receipts and each candidate file's current
    revision only: no owner scan, no workflow-owner or registry lookups, no reply sizing. It answers
    False only where the full delivery would attach nothing, because every candidate's text is
    already delivered or news of its exact revision is receipted. Anything it cannot prove owes —
    including a file the owner check alone would refuse — still pays the full resolution.
    """
    from plans import public

    ref = _workflow_ref(db, node_id)
    if ref is None:
        return False
    owner = public.node_owner_thread(node_id, db=db)
    if owner is None:
        return False
    keys, delivered = _recorded(db, node_id)
    for _scope, _scope_id, path in _candidate_paths(db, owner, ref):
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
            standards["files"] = shown
            if fresh:
                standards["notice"] = NOTICE_FIRST
            elif any("revision_sent" in entry for entry in sent):
                standards["notice"] = NOTICE_LATER
        for key, value in (("named", named), ("errors", errors), ("not_attached", not_attached)):
            if value:
                standards[key] = value
        return standards

    for file in files:
        if not file.attached:
            not_attached.append(_entry(file, reason=NOT_ATTACHED))
        elif file.error is not None:
            if (file.path, None, "named") in keys:
                continue  # the error was reported and receipted: later reads list nothing, as the listing never listed it
            errors.append(_entry(file, error=file.error))
            rows.append((file, "named", file.error))
        elif file.path in delivered:
            sent.append(_sent_entry(file, delivered[file.path]))
        elif (file.path, file.sha256, "named") in keys:
            sent.append(_entry(file))  # the named note was sent and receipted at this revision: the path only now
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
    """Whether a delivery still owes the doer text or news: whole text now, or news whose receipt is unwritten.

    ``_plan`` only puts a file into ``named``/``errors`` while its news is still owed, so counting those
    entries is enough: once the receipt is written the news counts as delivered at that revision.
    """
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
