"""Startup conversion of repository pins saved in Git's short form to branch names.

Before #1000 a repository linked while a tag shared its branch's name saved its pin
as ``heads/<branch>``, because Git then shortened HEAD to that name. Pins now compare
exactly, so such a pin is rewritten here to the branch name.

This runs on every start, not in the schema migration ladder, because each row's
outcome depends on the repository at that moment. A row converts only while all three
hold: the pin is ``heads/`` plus the checkout's branch, no branch is literally named
the pin, and Git still shortens HEAD to the pin. A row that does not qualify, or whose
repository cannot be read, keeps its stored pin and is read again at the next start,
so a checkout that is off its branch today converts once it is back on it. A pin that
does not start with ``heads/`` is skipped without reading Git, so the pass is one
query once every such pin has converted. Remove it once every supported install has
started a release that contains it (#4236).
"""

from __future__ import annotations

from loguru import logger

from infra.project_repo_policy import repo_policies_by_project, short_form_pin_branch
from infra.project_repo_policy_writes import replace_pinned_branch


def convert_short_form_pins(*, db=None) -> int:
    """Rewrite each pin saved in Git's short form to its branch name; return how many."""
    converted = 0
    for policies in repo_policies_by_project(db=db).values():
        for policy in policies:
            pinned = policy.pinned_branch
            if pinned is None or not pinned.startswith("heads/"):
                continue
            try:
                branch = short_form_pin_branch(policy.path, pinned)
            except ValueError as exc:
                logger.warning(
                    "short-form pin conversion: project_id={} repo_name={} unreadable, "
                    "pin {!r} kept: {}",
                    policy.project_id, policy.repo_name, pinned, exc,
                )
                continue
            if branch is not None and replace_pinned_branch(
                policy.project_id, policy.repo_name, pinned, branch, db=db,
            ):
                converted += 1
                logger.info(
                    "short-form pin conversion: project_id={} repo_name={} "
                    "pin {!r} is now {!r}",
                    policy.project_id, policy.repo_name, pinned, branch,
                )
    return converted
