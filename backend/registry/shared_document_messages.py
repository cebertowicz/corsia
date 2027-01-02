"""Agent-facing refusal text for writes under a scope's ``shared/`` tree."""

from __future__ import annotations

from pathlib import Path

from registry.shared_principals import owner_label, scope_relative


def missing_category_message(
    category: str,
    approved: tuple[str, ...],
    conductor_id: str | None,
) -> str:
    choices = ", ".join(approved) if approved else "none"
    if conductor_id:
        next_action = (
            f"Ask conductor thread {conductor_id} to reuse an existing category "
            "or create the category and its INDEX.md."
        )
    else:
        next_action = "Ask the user to create or choose an approved shared category."
    return (
        f"Shared category {category!r} is not approved. "
        f"Approved categories: {choices}. {next_action}"
    )


def structure_owned_message(surface: str, conductor_id: str | None) -> str:
    who = f"conductor thread {conductor_id}" if conductor_id else "the scope conductor"
    return (
        f"{surface} is scope structure owned by {who} — it applies to every "
        "agent and thread in this scope. A thread may write anywhere inside "
        "its own .threads/<id>/ directory, or into an approved "
        f"shared/<category>/. Ask {who} to change scope context, skills, or structure."
    )


def _suggest_instruction(path: Path) -> str:
    return (
        "To change it, call `doc_comment_create` with "
        f"`doc_path` set to `{path}`, `quote` (the exact current text) and `replacement`; "
        "the owner applies it. To raise a point without a text change, comment instead."
    )


def owner_refusal(path: Path, scope_root: Path, owner: str, *, db) -> str:
    """The refusal for a non-owner write to an owned document."""
    label = owner_label(owner, db=db)
    editors = "Only the person edits it directly." if owner == "ui" else (
        "Only its owner, the conductor, or the person edits it directly."
    )
    return f"{scope_relative(path, scope_root)} is owned by {label}. {editors} {_suggest_instruction(path)}"


def bypass_notice(path_rel: str, owner_title: str) -> str:
    """The notice for a writer whose refused write landed anyway, outside the file tools."""
    return (
        f"You changed `{path_rel}`, owned by {owner_title}, outside the file tools; "
        f"{owner_title} has been told. Suggest changes with `doc_comment_create` instead."
    )


def accept_refusal(owner_title: str, *, person_owned: bool) -> str:
    """The refusal when an agent that may not edit the document accepts or rejects a suggestion.

    It names only who may decide (``shared_principals.may_edit_document``): the conductor may not
    on a document the person owns. Its author may still reject its own, to withdraw it
    (``doceditor.comment_permissions.check_decider``).
    """
    who = ("Only the user, who owns this document," if person_owned
           else f"Only the document's owner ({owner_title}), the conductor, or the user")
    return (
        f"{who} can accept or reject its suggestions. You can reject a suggestion of your own, "
        "one at a time with `doc_comment_update`, to withdraw it, then suggest again to replace it. "
        "To propose a change, suggest it with "
        "`doc_comment_create` (`doc_path`, `quote`, `replacement`); to raise a point, reply to the suggestion."
    )
