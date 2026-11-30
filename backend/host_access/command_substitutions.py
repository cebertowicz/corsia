"""Which credential expansions a reviewed shell command may carry."""

from __future__ import annotations

import re

from host_access.command_items import SUBSTITUTION_RE as _ITEM_SUBSTITUTION_RE

_SIMPLE_PARAMETER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_KEYCHAIN_SUBSTITUTION_RE = re.compile(
    r"\$\(\s*(?:/usr/bin/)?security\s+"
    r"find-(?:generic|internet)-password\b"
    r"[^();&|`<>\r\n]*\)",
)


class CommandRedactionError(ValueError):
    """A command cannot be represented safely for independent review."""


def _validate_credential_expansions(
    command: str,
    *,
    has_credential_value: bool,
) -> None:
    """Fail closed when shlex cannot safely preserve credential provenance."""
    if not has_credential_value:
        return
    if "$'" in command or '$"' in command or "`" in command:
        raise CommandRedactionError(
            "credential expansion cannot be safely represented"
        )

    without_simple_parameters = _SIMPLE_PARAMETER_RE.sub(
        "",
        command,
    )
    if "${" in without_simple_parameters:
        raise CommandRedactionError(
            "credential parameter expansion cannot be safely represented"
        )

    without_keychain = _ITEM_SUBSTITUTION_RE.sub(
        "", _KEYCHAIN_SUBSTITUTION_RE.sub("", command)
    )
    if "$(" in without_keychain:
        raise CommandRedactionError(
            "credential command substitution cannot be safely represented"
        )
