"""The frontmatter pointer that sends a reader to a skill's ``corsia.yaml``."""

from __future__ import annotations

from pathlib import Path

POINTER = "metadata:\n  corsia-data: corsia.yaml\n  corsia-format: '1'\n"


def workflow_skill(root: Path, name: str, *, owner: str | None = None) -> Path:
    """Write a one-step workflow skill under ``root``/skills; ``owner`` becomes its ``workflow.owner`` key."""
    folder = Path(root) / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Workflow {name}.\n{POINTER}---\n# {name}\n")
    (folder / "corsia.yaml").write_text(
        "workflow:\n" + (f"  owner: {owner}\n" if owner else "")
        + "  steps:\n    - {id: review, title: Review it, required: true, check: reviewed}\n")
    return folder
