"""The one line added to the reply when an agent saves a standards file."""
from __future__ import annotations

# Per place the file sits in: (the workflow's owner in form A and B, "no workflow here" in form C, the list's label).
WORDS = {
    "agent": ("your workflow", "Your workflow", "none of your workflows", "Your workflows"),
    "project": ("this project's workflow", "This project's workflow", "no workflow this project uses",
                "Workflows this project uses"),
    "workspace": ("this workspace's workflow", "This workspace's workflow", "no workflow this workspace uses",
                  "Workflows this workspace uses"),
}


def standards_save_outcome(name: str, names: list[str] | None, *, owner_ok: bool = True) -> str:
    """Which of the line's four forms these facts give: the one place that decides it."""
    if names is None:
        return "not_checked"
    if name not in names:
        return "unused_name"
    return "standard" if owner_ok else "owner_mismatch"


def standards_save_line(
    name: str, scope: str, names: list[str] | None, *, owner_ok: bool = True, local_only: bool = False,
) -> str:
    """``names`` is every workflow the place's lead can run, or None when that could not be read."""
    owner, owner_first, none_here, label = WORDS[scope]
    outcome = standards_save_outcome(name, names, owner_ok=owner_ok)
    if outcome == "not_checked":
        return (f'CORSIA could not check whether a workflow uses the name "{name}", '
                "so it can't tell whether agents are handed this file. "
                "A standard under another name may already hold lines: read it before you write to it.")
    if outcome == "standard":
        return f'This file is a standard of {owner} "{name}".'
    if outcome == "owner_mismatch":
        return (f'{owner_first} "{name}" exists, but this file is not one of its standards as it stands: '
                "its registered owner is not that workflow's owner. No agent is handed it.")
    line = f'Nothing uses this name yet: {none_here} is named "{name}", so no agent is handed this file.'
    if names:
        line += f" {label}: {', '.join(sorted(names))}."
        if not local_only:
            line += (" If you meant one of those, that workflow's standard may already hold lines: "
                     "read it before you write to it.")
    return line
