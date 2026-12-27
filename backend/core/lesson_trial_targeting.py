"""Trial target validation and matching for lesson admission."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from core import lesson_files
from core.placement_decide import Decision, InvalidDecision, ThreadPlace


class TrialRefused(InvalidDecision):
    """The trial cannot be placed as answered; ``code`` is the worker's reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def target(decision: Decision) -> str:
    """Return the normalized target after rejecting system projections."""
    from infra.config import WORKSPACE
    from tools.filesystem_gate import canonical_target_path

    raw = decision.case_metadata.get("new_target_path") or decision.case_metadata.get("target_file")
    value = canonical_target_path(str(raw), workspace=WORKSPACE)
    if value == ".corsia" or value.startswith(".corsia/"):
        raise TrialRefused("invalid-learning-metadata", "System projections cannot be lesson targets.")
    return value


def additive_only(decision: Decision, thread_id: str) -> None:
    """Refuse an in-context trial whose target already has its section.

    The target is a path the answer names, so it is read as ``thread_id``'s own file
    tools would: one they can't open could not be read, whatever it holds. A skill may
    have the section; its path is judged here because its step binding is read next.
    """
    from core.skill_validation import is_skill_file
    from infra.config import WORKSPACE
    from tools.filesystem_gate import resolve_path

    metadata = decision.case_metadata
    target_file = metadata.get("target_file")
    if metadata.get("new_target_path") or not target_file:
        return
    skill = is_skill_file(Path(str(target_file)))
    normalized = target(decision)
    if Path(normalized).is_absolute():
        if skill:
            return  # a skill outside the workspace binds no step, so it is never read
        raise TrialRefused("non-additive", (
            f"{target_file} is outside the workspace; a trial for a file already in "
            "context must target a workspace file"
        ))
    try:
        path = resolve_path(normalized, workspace=Path(WORKSPACE), thread_id=thread_id)
        if skill:
            return
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise TrialRefused("non-additive", (
            f"{target_file} could not be read; name a target file you can open, "
            "or place the change without trial"
        )) from None
    if lesson_files.has_section(text, str(metadata.get("target_section") or "")):
        raise TrialRefused("non-additive", (
            f"{target_file} is already in context and has a '{metadata.get('target_section')}' "
            "section; a trial there may only add a new section, so name a new target_section "
            "or place the change without trial"
        ))


def target_trials(
    db: sqlite3.Connection, place: ThreadPlace, decision: Decision,
) -> tuple[list[tuple[Path, Any]], list[tuple[Path, Any]]]:
    """Return this owner's open and retired trials for the decision's target.

    A matching trial's file is where the lesson is then saved, so a file behind a link
    the agent can't change is never read here and never offered as a match.
    """
    from core.context_links import closed_links

    if place.tray is None:
        return [], []
    open_trials, retired = [], []
    normalized = target(decision)
    listed = sorted((place.tray / "skills").glob("*/SKILL.md"))
    closed = closed_links(
        listed, root=place.tray.parent.parent, thread_id=place.thread_id, db=db, for_write=True,
    )
    for path in listed:
        if path in closed:
            continue
        current = lesson_files.read_trial(path.read_text(encoding="utf-8", errors="replace"))
        if (
            current is None
            or current.lesson.owner != place.thread_id
            or target_from_lesson(current) != normalized
        ):
            continue
        if current.lesson.state in ("watch", "trial"):
            open_trials.append((path, current))
        elif current.lesson.state in ("retired", "promoted"):
            retired.append((path, current))
    return open_trials, retired


def kept_capture(
    db: sqlite3.Connection, place: ThreadPlace, capture_id: str,
) -> lesson_files.CaptureFile | None:
    """What this entry's capture file holds now, refused when a link leads it where the agent can't write.

    A held trial is written there and an activated one marks it superseded, so the path is
    judged here, before the first read, for the answer's check and the worker's save alike.
    """
    from core.context_links import NOT_WRITABLE, closed_links

    if place.tray is None:
        return None
    path = lesson_files.capture_path(place.tray, capture_id)
    if closed_links(
        [path], root=place.tray.parent.parent, thread_id=place.thread_id, db=db, for_write=True,
    ):
        raise TrialRefused("closed-link", (
            f"the file kept for this trial {NOT_WRITABLE}; place the lesson without trial, "
            "or leave this entry as it is"
        ))
    return lesson_files.read_capture(path.read_text(encoding="utf-8")) if path.exists() else None


def same_case(current: Any, decision: Decision) -> bool:
    """Whether an existing trial has the same section and correction cause."""
    current_meta, requested = current.lesson.case_metadata, decision.case_metadata
    return (lesson_files.section_key(str(current_meta.get("target_section") or ""))
            == lesson_files.section_key(str(requested.get("target_section") or ""))
            and current_meta.get("cause") == requested.get("cause"))


def target_from_lesson(current: Any) -> str | None:
    """Return an existing trial's normalized target, if it has one."""
    from infra.config import WORKSPACE
    from tools.filesystem_gate import canonical_target_path

    metadata = current.lesson.case_metadata
    raw = metadata.get("new_target_path") or metadata.get("target_file")
    return canonical_target_path(str(raw), workspace=WORKSPACE) if raw else None
