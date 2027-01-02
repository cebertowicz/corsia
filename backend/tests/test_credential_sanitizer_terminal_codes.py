"""Coloured output is read as a terminal shows it. Made-up words only."""

import json
import time

import pytest

from host_access.browser_output_blanking import BLANK, blank
from host_access.credential_sanitizer import REDACTION_MARKER, credential_spans, sanitize_credential_text


SHOWN = "Alpha1Bravo2Charlie3Delta4Echo5"
WORD, AUTH, COOKIE = "pass" + "word", "Author" + "ization", "Coo" + "kie"
ON, OFF = "\x1b[1;32m", "\x1b[0m"
PARTS = {
    "equals": (WORD, "=", SHOWN),
    "colon": (WORD, ": ", SHOWN),
    "json_name": (f'"{WORD}"', ": ", f'"{SHOWN}"'),
    "header": (AUTH, ": ", "Bearer ", SHOWN),
    "cookie_header": (COOKIE, ": ", "a=", SHOWN),
    "netrc": ("default login ann ", f"{WORD} ", SHOWN),
    "address": ("https://", "ann:", SHOWN, "@host.example"),
    "github_key": ("gh" + "p_" + SHOWN,),
    "service_key": ("s" + "k-" + SHOWN,),
}
CODES = {
    "colour": ON,
    "erase_line": "\x1b[K",
    "private_mode": "\x1b[?25l",
    "one_byte": "\x9b32m",
    "character_set": "\x1b(B\x1b[m",
    "link": "\x1b]8;;https://docs.example/a\x1b\\",
    "title": "\x1b]0;build\x07",
}


def in_json(text, depth):
    for _ in range(depth):
        text = json.dumps(text)[1:-1]
    return text


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("code", CODES.values(), ids=CODES)
@pytest.mark.parametrize("parts", PARTS.values(), ids=PARTS)
def test_a_code_anywhere_around_a_name_or_key_hides_what_plain_text_hides(parts, code, depth):
    plain = in_json("say " + "".join(parts) + " ann", depth)
    plain_safe = sanitize_credential_text(plain)
    assert SHOWN not in plain_safe
    # A cookie line is hidden to its end, with or without codes.
    tail = " ann" if plain_safe.endswith(" ann") else REDACTION_MARKER
    for at in range(len(parts) + 1):
        text = in_json("say " + "".join((*parts[:at], code, *parts[at:])) + " ann", depth)
        safe = sanitize_credential_text(text)

        assert SHOWN not in safe, text
        assert safe.startswith("say ") and safe.endswith(tail) and REDACTION_MARKER in safe
        assert sanitize_credential_text(safe) == safe
        start = text.index(SHOWN)
        assert any(first <= start and start + len(SHOWN) <= last for first, last in credential_spans(text))
    every = in_json("say " + code + code.join(parts) + code + " ann", depth)
    assert SHOWN not in sanitize_credential_text(every)


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("code", CODES.values(), ids=CODES)
@pytest.mark.parametrize("value", ["kq7vz2", SHOWN, "4929381", "maple river9 stone"])
def test_a_saved_value_is_hidden_wherever_a_code_stands(value, code, depth):
    for at in range(len(value) + 1):
        text = in_json(f"got {value[:at]}{code}{value[at:]}{OFF} end", depth)
        hidden = blank(text, [value])

        assert hidden.startswith("got ") and hidden.endswith(" end") and BLANK in hidden
        assert value not in hidden.replace(in_json(code, depth), "").replace(in_json(OFF, depth), "")
    assert blank(in_json(f"{ON}other{OFF} words", depth), [value]) == in_json(f"{ON}other{OFF} words", depth)


def test_a_saved_value_that_looks_like_a_code_is_still_hidden_whole():
    assert blank("got ab\\e[1mcd end", ["ab\\e[1mcd"]) == f"got {BLANK} end"


@pytest.mark.parametrize("escape", ["\\033", "\\x1b", "\\x1B", "\\u001b", "\\e"])
def test_a_code_as_source_code_writes_it_counts_too(escape):
    safe = sanitize_credential_text(f'echo "{escape}[32m{WORD}={SHOWN}{escape}[0m"')

    assert safe == f'echo "{escape}[32m{WORD}={REDACTION_MARKER}'  # the last quote goes too, as in plain text


@pytest.mark.parametrize("depth", range(3))
def test_a_value_with_a_code_inside_is_hidden_whole(depth):
    text = in_json(f"{ON}{WORD}{OFF}={SHOWN[:12]}{ON}{SHOWN[12:]}{OFF} ann", depth)
    safe = sanitize_credential_text(text)

    assert SHOWN[:12] not in safe and SHOWN[12:] not in safe and safe.endswith(" ann")


def test_only_the_value_changes_and_lines_are_kept():
    text = f"{ON}ok{OFF} 1\n{ON}{WORD}{OFF}={SHOWN}{ON} next{OFF}\n{ON}done{OFF}\n"

    assert sanitize_credential_text(text) == text.replace(SHOWN, REDACTION_MARKER)
    assert [text[first:last] for first, last in credential_spans(text)] == [SHOWN]


@pytest.mark.parametrize("text", [
    f"{ON}PASS{OFF} tests/test_login.py 12 passed",
    f"{ON}{WORD}{OFF}=$DB_VALUE",
    f"{ON}{WORD}{OFF}: <unset>",
    f"{ON}tokens used{OFF} 412",
    f"https://host.example/{ON}a{OFF}",
    "C:\\e\\x1b\\033 \x1b",
    "\x1b[32",
])
def test_coloured_text_with_nothing_to_hide_is_unchanged(text):
    assert sanitize_credential_text(text) == text
    assert credential_spans(text) == []


@pytest.mark.parametrize("unit", [
    f"{ON}{WORD}{OFF}={SHOWN}\n", f"{ON}x{OFF} ", "\x1b]8;;a", "\\", "\\u001b]a", "\x1b[" + "1;" * 8, "\x1b[\x1b[0m31m",
])
def test_the_time_grows_with_the_text(unit):
    def seconds(size):
        text = unit * (size // len(unit))
        runs = []
        for _ in range(3):
            started = time.perf_counter()
            sanitize_credential_text(text)
            runs.append(time.perf_counter() - started)
        return min(runs)

    small, large = seconds(20_000), seconds(160_000)
    assert large < max(small, 0.002) * 30
