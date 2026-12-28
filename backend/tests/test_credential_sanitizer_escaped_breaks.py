"""In JSON text a line break or tab is written with a letter, which touches the name or key after it. Made-up words only."""

import itertools
import json
import time

import pytest

from host_access.credential_sanitizer import credential_spans, sanitize_credential_text


SHOWN = "Alpha1Bravo2Charlie3Delta4Echo5"
WORD, TOKEN = "pass" + "word", "tok" + "en"
AUTH, COOKIE = "Author" + "ization", "coo" + "kie"
JWT = ".".join(("ey" + "J" + "a" * 12, "ey" + "J" + "b" * 12, SHOWN))

CASES = {
    "equals": f"{WORD}={SHOWN}",
    "colon": f"{WORD}: {SHOWN}",
    "string": f'{WORD} = "{SHOWN}"',
    "hyphen": f"api-key={SHOWN}",
    "header": f"{AUTH}: Bearer {SHOWN}",
    "proxy_header": f"Proxy-{AUTH}: Basic {SHOWN}",
    "header_string": f"{AUTH} = 'Digest {SHOWN}'",
    "header_words": f"{AUTH.lower()} bearer {SHOWN}",
    "short_header": f"auth: Basic {SHOWN}",
    "cookie_header": f"{COOKIE.title()}: a={SHOWN}",
    "cookie_setting": f"{COOKIE}={SHOWN}",
    "netrc_machine": f"machine host login ann {WORD} {SHOWN}",
    "netrc_default": f"default login ann {WORD} {SHOWN}",
    "oauth": f"oauth_{TOKEN} {SHOWN}",
    "github_key": "gh" + f"p_{SHOWN}",
    "service_key": "s" + f"k-{SHOWN}",
    "cloud_key": "AK" + "IA" + SHOWN.upper(),
    "signed_token": JWT,
}


@pytest.mark.parametrize("line_break", ["\n", "\t", "\r", "\r\n", "\n\t"], ids=["n", "t", "r", "rn", "nt"])
@pytest.mark.parametrize("depth", [0, 1, 2, 3])
@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_a_name_or_key_straight_after_an_escaped_break_is_found(case, depth, line_break):
    before = f"x{line_break}"
    text = before + case
    for _ in range(depth):
        before, text = json.dumps([before])[:-2], json.dumps([text, "ann"])
    safe = sanitize_credential_text(text)

    start = text.index(SHOWN[:5].upper() if case == CASES["cloud_key"] else SHOWN[:5])
    assert SHOWN.casefold() not in safe.casefold()
    assert any(first <= start < last for first, last in credential_spans(text))
    assert safe.startswith(before) and safe.count("ann") == text.count("ann")


def in_json(text, depth):
    for _ in range(depth):
        text = json.dumps(text)[1:-1]
    return text


UNQUOTED = {name: CASES[name] for name in (
    "equals", "colon", "hyphen", "header", "header_words", "cookie_header", "cookie_setting", "netrc_default", "oauth",
)} | {
    "value_on_the_next_line": f"{WORD}:\n{SHOWN}",
    "call": f"{WORD}=f(1)-{SHOWN}",
    "two": f"{WORD}={SHOWN}\n{WORD}={SHOWN}",
}


@pytest.mark.parametrize("after", ["\nstatus: ready now", "\r\nstatus: ready now", "\n\nstatus: ready"], ids=["n", "rn", "nn"])
@pytest.mark.parametrize("depth", [1, 2, 3])
@pytest.mark.parametrize("case", UNQUOTED.values(), ids=UNQUOTED)
def test_the_line_after_an_unquoted_value_stays_as_it_does_outside_json(case, depth, after):
    text = f"x\t{case}{after}"
    safe = sanitize_credential_text(in_json(text, depth))

    assert safe == in_json(sanitize_credential_text(text), depth)
    assert SHOWN not in safe and safe.endswith(in_json(after, depth))


# A quote ends the string around it, and a value may end with backslashes of its own.
@pytest.mark.parametrize("ending", ["", "\\", "\\\\"], ids=["plain", "one", "two"])
@pytest.mark.parametrize("after", ["", "\tstatus: ready", "\nstatus: ready"], ids=["string_end", "t", "n"])
@pytest.mark.parametrize("depth", [1, 2, 3])
@pytest.mark.parametrize("case", UNQUOTED.values(), ids=UNQUOTED)
def test_the_string_around_an_unquoted_value_and_the_field_after_it_stay(case, depth, after, ending):
    text = f"x\t{case}{ending}{after}"
    for _ in range(depth):
        text = json.dumps({"log": text, "state": "fine"})
    safe = sanitize_credential_text(text)

    assert SHOWN not in safe
    for _ in range(depth):
        outer = json.loads(safe)
        safe = outer["log"]
        assert outer["state"] == "fine"
    assert safe.endswith(after)


# What a report may stop at: nothing after the name, or a value that is only begun.
UNFINISHED = ["", " ", "b", "$", "\\", '"', "'", "`", '""', "''", '"" +', "''+", "(", "[", '["a",', "|\n", "!x ", "b\"a"]


@pytest.mark.parametrize("name", [
    f"{WORD}=", f"{WORD}: ", f"{TOKEN}=", f"{COOKIE.title()}: ", f"Set-{COOKIE.title()}: ", f"{AUTH}: ", f"{AUTH}: Bearer ",
    f"default login ann {WORD} ", f"oauth_{TOKEN} ",
])
@pytest.mark.parametrize("gap", ["\n", "\t"], ids=["n", "t"])
@pytest.mark.parametrize("depth", [1, 2, 3])
@pytest.mark.parametrize("indent", [None, 2], ids=["line", "indented"])
def test_a_value_left_empty_or_open_ends_with_the_string_around_it(name, gap, depth, indent):
    for value in UNFINISHED:
        text = f"x{gap}{name}{value}"
        for _ in range(depth):
            text = json.dumps({"log": text, "state": "fine"}, indent=indent)
        safe = sanitize_credential_text(text)

        assert value or safe == text
        for _ in range(depth):
            outer = json.loads(safe)
            safe = outer["log"]
            assert outer["state"] == "fine", value
        assert safe.startswith(f"x{gap}{name}".rstrip())


# Ways to hold a text in JSON, and to read it back. A string can also stand directly in another.
HELD = {
    "field": (lambda text: {"log": text, "state": "fine"}, lambda held: held["log"] if held["state"] == "fine" else None),
    "list": (lambda text: ["fine", text], lambda held: held[1] if held[0] == "fine" else None),
    "key": (lambda text: {text: "fine"}, lambda held: next(name for name, state in held.items() if state == "fine")),
    "string": (lambda text: text, lambda held: held),
}


@pytest.mark.parametrize("name", [f"{WORD}=", f"{TOKEN}: ", f"{COOKIE.title()}: a=", f"{AUTH}: Bearer ", f"oauth_{TOKEN} "])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_every_string_around_a_value_stays_closed_however_they_nest(name, depth):
    for ways, value in itertools.product(itertools.product(HELD, repeat=depth), [SHOWN, *UNFINISHED]):
        text = f"x\n{name}{value}"
        for way in ways:
            text = json.dumps(HELD[way][0](text))
        safe = sanitize_credential_text(text)

        assert SHOWN not in safe
        for way in reversed(ways):
            safe = HELD[way][1](json.loads(safe))
        assert safe.startswith("x\n" + name.split(":")[0].rstrip()), (ways, value)


@pytest.mark.parametrize("value", [f'"{SHOWN}"', f'" {SHOWN}"', f'["a", "{SHOWN}"]', f'"a" + "{SHOWN}"', f"' {SHOWN}'"])
def test_a_quote_with_no_backslash_opens_a_value_where_the_text_is_not_json(value):
    assert SHOWN not in sanitize_credential_text(rf"print(x\n{WORD}={value})")


def test_a_break_written_one_string_deeper_is_part_of_an_unquoted_value():
    safe = sanitize_credential_text(rf"x\n{WORD}=ab\\n{SHOWN}\nstatus: ready")

    assert SHOWN not in safe and safe.endswith(r"\nstatus: ready")


@pytest.mark.parametrize("quote", ['"', "'"])
@pytest.mark.parametrize("gap", ["\n", "\t", "\r\n"], ids=["n", "t", "rn"])
@pytest.mark.parametrize("before", ["\n", "\t"], ids=["after_n", "after_t"])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_name_that_a_cookie_header_runs_into_still_hides_its_value(depth, before, gap, quote):
    text = f"x{before}{COOKIE.title()}: a=one; b=two{gap}{WORD}: {quote}{SHOWN}{quote}"

    assert SHOWN not in sanitize_credential_text(in_json(text, depth))


# The two left out are hidden after any letter, or after \N and \R, with or without this rule.
BARE = {name: case for name, case in CASES.items() if name not in ("proxy_header", "cookie_header")}


@pytest.mark.parametrize("letter", "NRT")
@pytest.mark.parametrize("case", BARE.values(), ids=BARE)
def test_a_capital_letter_after_a_backslash_is_no_break(case, letter):
    text = rf"C:\{letter}{case}"
    assert sanitize_credential_text(text) == text


@pytest.mark.parametrize("text", [
    r"C:\new-name\report.txt and C:\temp\notes: open",
    r"C:\\new-name\\report.txt and C:\\temp\\notes: open",
    rf"C:\new{WORD}=1 and C:\rows{WORD}: 2",
    rf'"a\n{WORD}less: yes\n{TOKEN}izer: fast\tauthor: ann"',
    rf'"a\nmachine learning\ndefault {WORD}\nauthorization needed"',
])
def test_text_that_only_looks_like_a_break_and_a_name_stays_as_written(text):
    assert sanitize_credential_text(text) == text


@pytest.mark.parametrize("unit", [
    "\\n", "\\t\\n", "\\na-", "\\nmachine ", "\\ndefault ", f"\\n{AUTH} ", f"\\n{AUTH}: ", "\\nsk-", "\\ney" + "Jaaaaaaaaa.",
    f"\\n{COOKIE}:", f"\\n{WORD}", f"\\n{WORD}=", f"\\noauth_{TOKEN} ",
])
def test_the_time_after_escaped_breaks_grows_with_the_text_not_its_square(unit):
    text = unit * (200_000 // len(unit))
    started = time.perf_counter()
    sanitize_credential_text(text)

    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("value", ["", "a", '"a', "'"])
@pytest.mark.parametrize("after", ['"' + " " * 200_000 + "x", "\\" * 200_000 + '"'], ids=["gap", "backslashes"])
def test_the_end_of_the_string_around_many_names_is_read_once(value, after):
    text = json.dumps("x" + f"\n{TOKEN}={value}" * 20_000)[:-1] + after
    started = time.perf_counter()
    sanitize_credential_text(text)

    assert time.perf_counter() - started < 5
