"""Skill discovery, duplicate detection, and precedence helpers."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from loguru import logger

from core.context_links import LEFT_OUT
from core.lesson_files import trial_from_validation
from core.role_context_sources import RoleName, RoleScopeRoot
from core.skill_registry_types import SkillRow, SkillScope
from core.skill_validation import _SKILL_DIR_RE, frontmatter_span, validate_skill_file

# A frontmatter ``name`` key with all of its value: the rest of its line and any blank or indented lines after it.
_NAME_KEY = re.compile(r"""^["']?name["']?[ \t]*:(.*(?:\n(?:[ \t].*)?$)*)""", re.MULTILINE)


def skill_files(root: Path) -> list[Path]:
    """Return direct ``skills/<name>/SKILL.md`` files in deterministic order."""
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return []
    return sorted(
        path
        for path in skills_dir.glob("*/SKILL.md")
        if path.is_file() and path.parent.parent == skills_dir
    )


def plain_name(path: Path) -> str | None:
    """The name a ``SKILL.md`` declares in one plain ``name: word`` line, read without parsing its YAML.

    None when it is written any other way (quoted, repeated, over several lines) or can't be read:
    only :func:`validate_skill_file` can tell then.
    """
    try:
        text = path.read_text(encoding="utf-8")
        span = frontmatter_span(text)
    except (OSError, ValueError):
        return None
    values = _NAME_KEY.findall(text[span[0]:span[1]]) if span else []
    value = values[0].strip() if len(values) == 1 else ""
    return value if _SKILL_DIR_RE.fullmatch(value) else None


@dataclass(frozen=True, slots=True)
class WantedSkills:
    """The few skills one agent is asked about, by the names they declare, whatever their folders are called.

    Agents looked up in one request are asked about through :meth:`naming`, which shares the two dicts: a
    root they share is read once, and the System files are checked once. Neither is kept longer than that.
    """

    names: frozenset[str] = frozenset()
    #: Each root's files with the plain name each declares.
    declared: dict[Path, list[tuple[Path, str | None]]] = field(default_factory=dict)
    #: Each workspace's checked System root, or None when it isn't available.
    system: dict[Path, Path | None] = field(default_factory=dict)

    def naming(self, names: Iterable[str]) -> WantedSkills:
        """The same request's reads, for another agent's skills."""
        return replace(self, names=frozenset(names))

    def system_root(self, workspace: Path, check: Callable[[Path], Path | None]) -> Path | None:
        """What ``check`` finds for the workspace, which reads every System file, asked once."""
        if workspace not in self.system:
            self.system[workspace] = check(workspace)
        return self.system[workspace]

    def files(self, root: Path) -> list[Path]:
        """The root's skill files that declare a wanted name, or whose name only validation can tell."""
        if root not in self.declared:
            self.declared[root] = [(path, plain_name(path)) for path in skill_files(root)]
        return [path for path, name in self.declared[root] if name is None or name in self.names]


def scan_scope(
    root: Path,
    scope: SkillScope,
    scope_id: str,
    *,
    role: RoleName | None = None,
    wanted: WantedSkills | None = None,
) -> list[SkillRow]:
    """Read and validate skills physically present at one scope root, or only those ``wanted``."""
    rows: list[SkillRow] = []
    for path in wanted.files(root) if wanted else skill_files(root):
        validation = validate_skill_file(path)
        if validation.ok and validation.name and validation.description:
            rows.append(
                SkillRow(
                    name=validation.name,
                    description=validation.description,
                    scope=scope,
                    scope_id=scope_id,
                    path=path.resolve(strict=False),
                    body_path=path.resolve(strict=False),
                    metadata=validation.metadata,
                    status="included",
                    role=role,
                    corsia=validation.corsia,
                    trial=trial_from_validation(validation),
                    raw_sha256=validation.raw_sha256,
                    source_data=validation.source_data,
                    found_at=path,
                )
            )
        else:
            rows.append(
                SkillRow(
                    name=validation.name or path.parent.name,
                    description=validation.description or "",
                    scope=scope,
                    scope_id=scope_id,
                    path=path.resolve(strict=False),
                    body_path=path.resolve(strict=False),
                    metadata=validation.metadata,
                    status="error",
                    errors=validation.errors,
                    role=role,
                    corsia=validation.corsia,
                    found_at=path,
                )
            )
    return [row for row in rows if row.name in wanted.names] if wanted else rows


def mark_duplicate_scope_errors(rows: list[SkillRow]) -> list[SkillRow]:
    """Move duplicate names within one scope and role into the error bucket."""
    by_key: dict[tuple[str, str, RoleName | None, str], list[SkillRow]] = {}
    for row in rows:
        if row.status == "error":
            continue
        by_key.setdefault(
            (row.scope, row.scope_id, row.role, row.name),
            [],
        ).append(row)
    duplicate_ids: set[tuple[str, str, RoleName | None, Path]] = set()
    for (scope, _scope_id, role, name), dupes in by_key.items():
        if len(dupes) <= 1:
            continue
        role_label = f" {role} role" if role else ""
        logger.warning(
            "duplicate skill name in {}{} scope: {}",
            scope,
            role_label,
            name,
        )
        duplicate_ids.update(
            (row.scope, row.scope_id, row.role, row.path) for row in dupes
        )
    marked: list[SkillRow] = []
    for row in rows:
        if (row.scope, row.scope_id, row.role, row.path) not in duplicate_ids:
            marked.append(row)
            continue
        marked.append(
            SkillRow(
                name=row.name,
                description=row.description,
                scope=row.scope,
                scope_id=row.scope_id,
                path=row.path,
                body_path=row.body_path,
                metadata=row.metadata,
                status="error",
                errors=[
                    "duplicate skill name in "
                    f"{row.scope}{' ' + row.role + ' role' if row.role else ''} "
                    f"scope: {row.name}"
                ],
                role=row.role,
                corsia=row.corsia,
                trial=row.trial,
                raw_sha256=row.raw_sha256,
                source_data=row.source_data,
                found_at=row.found_at,
            )
        )
    return marked


def role_skill_root_error(
    scope_root: RoleScopeRoot,
    role: RoleName,
    error: RuntimeError,
) -> SkillRow:
    """Expose an unavailable role skill root through the normal error surface."""
    path = scope_root.root / "context" / "roles" / role
    return SkillRow(
        name=f"{role}-role-skills",
        description="",
        scope=scope_root.scope,
        scope_id=scope_root.scope_id,
        path=path,
        body_path=path,
        metadata={"provider": "skills", "role": role},
        status="error",
        errors=[f"role skill root unavailable: {error}"],
        role=role,
    )


def closed_skill_row(row: SkillRow) -> SkillRow:
    """The omitted row for a skill whose file the agent can't open: its folder's name, nothing read from it."""
    return SkillRow(
        name=row.found_at.parent.name,
        description="",
        scope=row.scope,
        scope_id=row.scope_id,
        path=row.found_at,
        body_path=row.found_at,
        metadata={},
        status="omitted",
        errors=[LEFT_OUT],
        role=row.role,
        found_at=row.found_at,
    )


def omitted_row(row: SkillRow, reason: str, overrides: str | None = None) -> SkillRow:
    """Copy a row into the omitted bucket carrying its reason."""
    return SkillRow(
        name=row.name,
        description=row.description,
        scope=row.scope,
        scope_id=row.scope_id,
        path=row.path,
        body_path=row.body_path,
        metadata=row.metadata,
        status="omitted",
        errors=[reason],
        overrides=overrides,
        role=row.role,
        corsia=row.corsia,
        trial=row.trial,
        raw_sha256=row.raw_sha256,
        source_data=row.source_data,
        found_at=row.found_at,
    )


def resolve_winners(
    valid: list[SkillRow],
    unread_system_names: frozenset[str] = frozenset(),
) -> tuple[list[SkillRow], list[SkillRow]]:
    """Apply System shadowing then most-specific-scope-wins precedence."""
    winner_by_name: dict[str, SkillRow] = {}
    omitted: list[SkillRow] = []
    for row in valid:
        if row.name in unread_system_names:
            omitted.append(omitted_row(row, "shadowed by System"))
            continue
        previous = winner_by_name.get(row.name)
        if previous is None:
            winner_by_name[row.name] = row
            continue
        if previous.scope == "system":
            omitted.append(omitted_row(row, "shadowed by System"))
            continue
        omitted.append(
            omitted_row(
                previous,
                "overridden by a more specific skill",
                overrides=row.name,
            )
        )
        winner_by_name[row.name] = row
    return list(winner_by_name.values()), omitted
