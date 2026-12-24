"""Pin host-access redaction behaviour ahead of a module split."""

from __future__ import annotations

import copy

import pytest

from host_access.redaction import (
    CommandRedactionError,
    redact_process_arguments,
    redact_shell_command,
    validate_action_descriptor,
    validate_shell_command_descriptor,
)


_MEDIATED = 'curl -H "Authorization: Bearer $API_TOKEN" https://example.test'


def _command(**overrides: object) -> dict[str, object]:
    command: dict[str, object] = {
        "tokens": ["ls", "-la"],
        "redactions": 0,
        "literal_credentials": 0,
    }
    command.update(overrides)
    return command


def _bash(**overrides: object) -> dict[str, object]:
    descriptor: dict[str, object] = {
        "version": 1,
        "tool": "bash",
        "command": _command(),
        "working_directory": None,
        "timeout_seconds": 30,
        "background": False,
    }
    descriptor.update(overrides)
    return descriptor


def test_canonical_command_descriptor_is_accepted() -> None:
    assert validate_shell_command_descriptor(_command()) is None


@pytest.mark.parametrize(
    "value",
    [
        "ls -la",
        None,
        ["ls"],
        {"tokens": ["a"], "redactions": 0},
        {"tokens": ["a"], "literal_credentials": 0},
        {"redactions": 0, "literal_credentials": 0},
        _command() | {"extra": 1},
    ],
    ids=[
        "string",
        "none",
        "list",
        "missing-literal-credentials",
        "missing-redactions",
        "missing-tokens",
        "extra-key",
    ],
)
def test_command_descriptor_with_the_wrong_shape_is_refused(
    value: object,
) -> None:
    with pytest.raises(
        CommandRedactionError, match="^command descriptor shape is invalid$"
    ):
        validate_shell_command_descriptor(value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"tokens": []},
        {"tokens": "ls"},
        {"tokens": ["x"] * 1025},
        {"tokens": ["ls", 5]},
        {"tokens": ["ls", "a\x00b"]},
        {"tokens": ["a" * 16_001]},
        {"redactions": True},
        {"redactions": -1},
        {"redactions": "0"},
        {"redactions": 1.0},
        {"literal_credentials": 1},
        {"literal_credentials": True},
        {"literal_credentials": "0"},
    ],
    ids=[
        "no-tokens",
        "tokens-not-a-list",
        "too-many-tokens",
        "non-string-token",
        "nul-in-token",
        "token-too-long",
        "bool-redactions",
        "negative-redactions",
        "string-redactions",
        "float-redactions",
        "nonzero-literal-credentials",
        "bool-literal-credentials",
        "string-literal-credentials",
    ],
)
def test_command_descriptor_with_invalid_values_is_refused(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(
        CommandRedactionError, match="^command descriptor values are invalid$"
    ):
        validate_shell_command_descriptor(_command(**overrides))


def test_command_descriptor_accepts_the_token_and_length_limits() -> None:
    assert validate_shell_command_descriptor(_command(tokens=["x"] * 1024)) is None
    assert validate_shell_command_descriptor(_command(tokens=["a" * 16_000])) is None


def test_command_descriptor_with_wrong_marker_count_is_refused() -> None:
    with pytest.raises(
        CommandRedactionError, match="^command descriptor redactions are invalid$"
    ):
        validate_shell_command_descriptor(
            _command(tokens=["tool", "[REDACTED]"], redactions=0)
        )
    with pytest.raises(
        CommandRedactionError, match="^command descriptor redactions are invalid$"
    ):
        validate_shell_command_descriptor(_command(redactions=1))


def test_command_descriptor_with_raw_credential_words_is_refused() -> None:
    descriptor = _command(
        tokens=["curl", "-H", "Authorization: Bearer token-placeholder"],
        redactions=0,
    )

    with pytest.raises(
        CommandRedactionError,
        match="^command descriptor contains raw credentials$",
    ):
        validate_shell_command_descriptor(descriptor)


def test_command_descriptor_with_raw_password_option_is_refused() -> None:
    descriptor = _command(tokens=["mysql", "--password", "pw-placeholder"])

    with pytest.raises(
        CommandRedactionError,
        match="^command descriptor contains raw credentials$",
    ):
        validate_shell_command_descriptor(descriptor)


def test_descriptor_from_the_redactor_is_accepted_by_the_validator() -> None:
    redacted = redact_shell_command(_MEDIATED)

    assert redacted.redactions == 1
    assert validate_shell_command_descriptor(redacted.descriptor()) is None


def test_descriptor_edited_to_hide_a_redaction_count_is_refused() -> None:
    descriptor = copy.deepcopy(
        redact_shell_command(_MEDIATED).descriptor()
    )
    descriptor["redactions"] = 0

    with pytest.raises(
        CommandRedactionError, match="^command descriptor redactions are invalid$"
    ):
        validate_shell_command_descriptor(descriptor)


@pytest.mark.parametrize("descriptor", ["bash", None, ["bash"]])
def test_non_mapping_action_descriptor_is_refused(descriptor: object) -> None:
    with pytest.raises(
        CommandRedactionError, match="^action descriptor binding is invalid$"
    ):
        validate_action_descriptor("bash", descriptor)


@pytest.mark.parametrize(
    "overrides",
    [{"version": 2}, {"version": True}, {"version": "1"}, {"tool": "write"}],
    ids=["version-2", "bool-version", "string-version", "tool-mismatch"],
)
def test_bash_descriptor_with_a_wrong_version_or_tool_is_refused(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(
        CommandRedactionError, match="^action descriptor binding is invalid$"
    ):
        validate_action_descriptor("bash", _bash(**overrides))


def test_non_bash_descriptor_is_checked_only_for_version_and_tool() -> None:
    assert (
        validate_action_descriptor("write", {"version": 1, "tool": "write"}) is None
    )
    assert (
        validate_action_descriptor(
            "write", {"version": 1, "tool": "write", "anything": ["goes"]}
        )
        is None
    )
    with pytest.raises(
        CommandRedactionError, match="^action descriptor binding is invalid$"
    ):
        validate_action_descriptor("write", {"version": 2, "tool": "write"})
    with pytest.raises(
        CommandRedactionError, match="^action descriptor binding is invalid$"
    ):
        validate_action_descriptor("write", {"version": 1, "tool": "bash"})


@pytest.mark.parametrize(
    "working_directory",
    ["", "a\x00b", "/tmp/" + "d" * 4100, "/tmp/[REDACTED]", 5],
    ids=["empty", "nul", "too-long", "redaction-marker", "not-a-string"],
)
def test_bash_descriptor_with_an_invalid_working_directory_is_refused(
    working_directory: object,
) -> None:
    with pytest.raises(
        CommandRedactionError, match="^action working directory is invalid$"
    ):
        validate_action_descriptor(
            "bash", _bash(working_directory=working_directory)
        )


def test_working_directory_length_limit_is_4096_characters() -> None:
    assert (
        validate_action_descriptor(
            "bash", _bash(working_directory="/" + "d" * 4095)
        )
        is None
    )
    with pytest.raises(
        CommandRedactionError, match="^action working directory is invalid$"
    ):
        validate_action_descriptor(
            "bash", _bash(working_directory="/" + "d" * 4096)
        )


def test_bash_descriptor_accepts_a_plain_working_directory() -> None:
    assert (
        validate_action_descriptor("bash", _bash(working_directory="/tmp/work"))
        is None
    )


def test_bash_descriptor_with_a_credential_in_the_working_directory_is_refused() -> None:
    with pytest.raises(
        CommandRedactionError,
        match="^action working directory contains raw credentials$",
    ):
        validate_action_descriptor(
            "bash",
            _bash(working_directory="https://alice:pw-placeholder@example.test/r"),
        )


def test_bash_descriptor_with_an_invalid_command_is_refused() -> None:
    with pytest.raises(
        CommandRedactionError, match="^command descriptor values are invalid$"
    ):
        validate_action_descriptor("bash", _bash(command=_command(tokens=[])))


def test_bare_short_credential_flags_hide_the_next_argument() -> None:
    assert redact_process_arguments(("curl", "-u", "alice:pw-placeholder")) == (
        "curl",
        "-u",
        "[REDACTED]",
    )
    assert redact_process_arguments(("curl", "-H", "X-Key: pw-placeholder")) == (
        "curl",
        "-H",
        "[REDACTED]",
    )
    assert redact_process_arguments(("mysql", "-p", "pw-placeholder", "app")) == (
        "mysql",
        "-p",
        "[REDACTED]",
        "app",
    )


def test_bare_short_flag_hides_only_the_one_following_argument() -> None:
    assert redact_process_arguments(
        ("curl", "-u", "alice:pw-placeholder", "https://example.test")
    ) == ("curl", "-u", "[REDACTED]", "https://example.test")


def test_short_credential_flags_with_attached_values_are_redacted() -> None:
    assert redact_process_arguments(
        ("mysql", "-ppw-placeholder", "app")
    ) == ("mysql", "-p[REDACTED]", "app")
    assert redact_process_arguments(("curl", "-ualice:pw-placeholder")) == (
        "curl",
        "-u[REDACTED]",
    )


def test_bare_scheme_argument_is_rendered_as_a_credential_and_hides_the_next() -> None:
    assert redact_process_arguments(("tool", "Bearer", "tok-placeholder", "x")) == (
        "tool",
        "Credential [REDACTED]",
        "[REDACTED]",
        "x",
    )


def test_scheme_argument_with_a_value_is_rendered_as_a_credential() -> None:
    assert redact_process_arguments(("tool", "Bearer tok-placeholder", "x")) == (
        "tool",
        "Credential [REDACTED]",
        "x",
    )


def test_arguments_beyond_the_limit_are_counted_not_shown() -> None:
    arguments = tuple(f"arg{index}" for index in range(26))

    result = redact_process_arguments(arguments)

    assert len(result) == 25
    assert result[:24] == arguments[:24]
    assert result[-1] == "[2 more arguments omitted]"


def test_arguments_within_the_limit_have_no_omitted_marker() -> None:
    arguments = tuple(f"arg{index}" for index in range(24))

    assert redact_process_arguments(arguments) == arguments


def test_custom_argument_limit_is_honoured() -> None:
    assert redact_process_arguments(("a", "b", "c"), limit=1) == (
        "a",
        "[2 more arguments omitted]",
    )


def test_each_process_argument_is_cut_to_512_characters() -> None:
    result = redact_process_arguments(("tool", "x" * 600))

    assert result == ("tool", "x" * 512)
