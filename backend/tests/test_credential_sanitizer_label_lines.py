"""A label may stand where another label's value would: then the value after it is hidden too."""
from itertools import product
import json
import time

import pytest

from host_access.credential_sanitizer import REDACTION_MARKER, credential_spans, sanitize_credential_text

WORD = "pass" + "word"
NAME = "api" + "_key"
SHOWN = "Zebra9" + "Quartz7" + "Lumen4"

NESTED = {
    "yaml": f"credentials:\n  {WORD}: {SHOWN}\n",
    "yaml_quoted_value": f"credentials:\n  {WORD}: '{SHOWN}'\n",
    "yaml_quoted_label": f"credentials:\n  \"{WORD}\": {SHOWN}\n",
    "yaml_single_quoted_label": f"credentials:\n  '{WORD}': '{SHOWN}'\n",
    "quoted_label_same_line": f"credentials: \"{WORD}\": \"{SHOWN}\"",
    "escaped_label": f"credentials: \\\"{WORD}\\\": \\\"{SHOWN}\\\"",
    "json": f'{{"credentials": {{"{WORD}": "{SHOWN}"}}}}',
    "json_tight": f'{{"credentials":{{"{WORD}":"{SHOWN} {SHOWN}"}}}}',
    "json_escaped": f'{{\\"credentials\\": {{\\"{WORD}\\": \\"{SHOWN}\\"}}}}',
    "named_group": f"credentials: {{db: {{{WORD}: {SHOWN}}}}}",
    "blank_line": f"token:\n\n{WORD}: {SHOWN}",
    "windows_lines": f"token:\r\n{WORD}: {SHOWN}\r\n",
    "equals": f"token =\n{WORD} = {SHOWN}",
    "heading": f"## {WORD}:\n\n{NAME}: {SHOWN}",
    "same_line": f"{WORD}: {NAME}: {SHOWN}",
    "after_a_glued_equals": f"token:\n{NAME}= {WORD}: {SHOWN}",
    "three_deep": f"secret:\n  token:\n    {WORD}: {SHOWN}",
    "inline_code": f"credentials: `{WORD}: {SHOWN}`",
    "angle_bracket": f"credentials: <{WORD}: {SHOWN}>",
    "dollar_sign": f"token = ${WORD} = {SHOWN}",
    "dotted_name": f"self.token = self.{WORD} = {SHOWN}",
    "bearer": f"Authorization: Bearer\n{WORD}: {SHOWN}",
    "bearer_in_words": f"authorization bearer\n{WORD}: {SHOWN}",
    "oauth": f"OAuth-token\n{WORD}: {SHOWN}",
    "netrc_heading": f"Default {WORD}\n\n{NAME}: {SHOWN}",
    "bearer_again": f"Authorization: Bearer\nAuthorization: Bearer {SHOWN}",
    "bearer_in_words_again": f"authorization bearer\nauthorization bearer {SHOWN}",
    "oauth_again": f"oauth_token\noauth_token {SHOWN}",
    "netrc_again": f"default {WORD}\ndefault {WORD} {SHOWN}",
    "cookie_again": f"cookie = cookie = {SHOWN}",
}


def _is_hidden(text: str) -> bool:
    at = text.index(SHOWN)
    return SHOWN not in sanitize_credential_text(text) and any(
        start <= at and at + len(SHOWN) <= end for start, end in credential_spans(text)
    )


@pytest.mark.parametrize("text", NESTED.values(), ids=NESTED)
def test_the_value_under_the_second_label_is_hidden(text):
    assert REDACTION_MARKER in sanitize_credential_text(text)
    assert _is_hidden(text)


def test_every_way_of_writing_one_label_under_another_is_hidden():
    left = [
        text
        for outer, inner, opening, separator, gap, value in product(
            ("", '"', "'"), ("", '"', "'", '\\"'), ("", "{", "[{", "(", "`", "$", "<", "self."),
            (":", ": ", "=", " = "), ("", " ", "\n", "\n  ", "\r\n"), ("", '"', "'"),
        )
        if not _is_hidden(
            text := f"{outer}credentials{outer}:{gap}{opening}{inner}{WORD}{inner}{separator}{value}{SHOWN}{value}\n"
        )
    ]
    assert left == []


@pytest.mark.parametrize("inner", [
    json.dumps({NAME: SHOWN}),
    json.dumps({"user": "ann", NAME: SHOWN}),
    json.dumps({"list": [{NAME: f"{SHOWN} {SHOWN}"}]}),
    f'say {NAME}: "{SHOWN}" twice',
], ids=["label_first", "label_second", "in_a_list", "in_words"])
def test_a_label_inside_a_quoted_value_hides_its_own_value(inner):
    under_a_group = json.dumps({"credentials": {WORD: inner}})
    under_a_yaml_group = f"credentials:\n  {WORD}: {json.dumps(inner)}\n"
    for text in (under_a_group, under_a_yaml_group, json.dumps({WORD: inner})):
        assert SHOWN not in sanitize_credential_text(text)
        assert _is_hidden(text)


@pytest.mark.parametrize(("before", "value"), [
    (f"{WORD}:\n", SHOWN),
    (f"{WORD}: ", f"token:{SHOWN}"),
    (f"{WORD}=", f"secret={SHOWN}"),
    (f"{WORD}: ", f"({SHOWN}"),
], ids=["on_the_next_line", "holding_a_label", "holding_an_equals", "opening_with_a_bracket"])
def test_a_value_of_the_label_itself_is_hidden_whole(before, value):
    for end in ("", "\n", "\r\nnext line"):
        assert sanitize_credential_text(before + value + end) == before + REDACTION_MARKER + end


@pytest.mark.parametrize("before", [
    f"{WORD}=", f"{WORD}: ", f"{WORD}:\n", f"{WORD}\n: ", "Authorization: Bearer ", f"default login bob {WORD} ",
])
@pytest.mark.parametrize("after", [": failed for bob", ":\nnext", " = other", "=", "=\"", "\n: other"])
def test_a_value_that_reads_like_a_label_stays_hidden(before, after):
    value = f"{SHOWN}-secret"

    assert SHOWN not in sanitize_credential_text(before + value + after)


def test_a_quoted_label_straight_after_a_hidden_value_still_hides_its_own():
    assert _is_hidden(f"Authorization: Bearer abc\"{WORD}\": {SHOWN}")


def test_what_stands_around_a_nested_value_stays_readable():
    text = f"user: ann\ncredentials:\n  {WORD}: {SHOWN}\n  user: bob\n"

    assert sanitize_credential_text(text) == (
        f"user: ann\ncredentials:\n  {REDACTION_MARKER} {REDACTION_MARKER}\n  user: bob\n"
    )


def test_text_without_a_second_label_keeps_what_is_around_the_value():
    text = f"{WORD}: {SHOWN}, user: bob\n{NAME}: ${{NAME}}\n"

    assert sanitize_credential_text(text) == text.replace(SHOWN, REDACTION_MARKER)


@pytest.mark.parametrize("unit", [
    '{"token": ', '{"token":', "token:{{{{{{{{", "token:\n", "token:", "cookie=", "authorization bearer ",
    f"{WORD}:\\", f"{WORD}=x\\", "cookie=\\\\\"",
], ids=["nested_json", "nested_json_tight", "open_brackets", "empty_labels", "glued_labels", "cookies", "bearer",
        "backslashes", "backslashes_after_a_value", "escaped_cookies"])
def test_the_time_for_label_after_label_grows_with_the_text_not_its_square(unit):
    # 200,000 characters take under 0.2 s; reading on from every label again takes over 20 s.
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    sanitize_credential_text(text)

    assert time.perf_counter() - started < 5
