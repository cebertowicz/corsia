"""A label with no value of its own is followed by the next label, never read as having it for a value."""
import pytest

from host_access.credential_sanitizer import REDACTION_MARKER, credential_spans, sanitize_credential_text

WORD = "pass" + "word"
NAME = "api" + "_key"
SHOWN = "Zebra9" + "Quartz7" + "Lumen4"

NESTED = {
    "yaml": f"credentials:\n  {WORD}: {SHOWN}\n",
    "yaml_quoted": f"credentials:\n  {WORD}: '{SHOWN}'\n",
    "json": f'{{"credentials": {{"{WORD}": "{SHOWN}"}}}}',
    "json_tight": f'{{"credentials":{{"{WORD}":"{SHOWN} {SHOWN}"}}}}',
    "json_escaped": f'{{\\"credentials\\": {{\\"{WORD}\\": \\"{SHOWN}\\"}}}}',
    "named_group": f"credentials:{{db:{{{WORD}: {SHOWN}}}}}",
    "blank_line": f"token:\n\n{WORD}: {SHOWN}",
    "windows_lines": f"token:\r\n{WORD}: {SHOWN}\r\n",
    "equals": f"token =\n{NAME} = {SHOWN}",
    "heading": f"## {WORD}:\n\n{NAME}: {SHOWN}",
    "same_line": f"{WORD}: {NAME}: {SHOWN}",
    "after_a_glued_equals": f"token:\ntoken= {WORD}: {SHOWN}",
    "three_deep": f"secret:\n  token:\n    {WORD}: {SHOWN}",
    "bearer": f"Authorization: Bearer\n{WORD}: {SHOWN}",
    "bearer_in_words": f"authorization bearer\n{WORD}: {SHOWN}",
    "oauth": f"OAuth-token\n{WORD}: {SHOWN}",
}


@pytest.mark.parametrize("text", NESTED.values(), ids=NESTED)
def test_the_value_under_the_second_label_is_hidden(text):
    safe = sanitize_credential_text(text)

    assert SHOWN not in safe and REDACTION_MARKER in safe
    at = text.index(SHOWN)
    assert any(start <= at and at + len(SHOWN) <= end for start, end in credential_spans(text))


def test_both_labels_stay_readable():
    assert sanitize_credential_text(NESTED["yaml"]) == f"credentials:\n  {WORD}: {REDACTION_MARKER}\n"


@pytest.mark.parametrize(("before", "value"), [
    (f"{WORD}:\n", SHOWN),
    (f"{WORD}: ", f"token:{SHOWN}"),
    (f"{WORD}=", f"secret={SHOWN}"),
    (f"{WORD}: ", f"({SHOWN}"),
    (f"{WORD}: ", f"{SHOWN}_token="),
    (f"{WORD}:\n", f"{NAME}= {SHOWN}"),
], ids=[
    "on_the_next_line", "holding_a_label", "holding_an_equals", "opening_with_a_bracket",
    "ending_in_a_label_and_equals", "after_a_glued_equals",
])
def test_a_value_of_the_label_itself_is_hidden_whole(before, value):
    for end in ("", "\n", "\r\nnext line"):
        assert sanitize_credential_text(before + value + end) == before + REDACTION_MARKER + end
