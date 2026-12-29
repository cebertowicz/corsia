"""In JSON text a line break or tab is written with a letter, which touches the name or key after it. Made-up words only."""

import itertools
import json
import time

import pytest

from host_access.credential_sanitizer import REDACTION_MARKER, credential_spans, sanitize_credential_text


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


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_a_name_or_key_straight_after_an_escaped_break_is_found(case):
    for depth, line_break in itertools.product(range(4), ("\n", "\t", "\r", "\r\n", "\n\t")):
        before = f"x{line_break}"
        text = before + case
        for _ in range(depth):
            before, text = json.dumps([before])[:-2], json.dumps([text, "ann"])
        safe = sanitize_credential_text(text)

        start = text.index(SHOWN[:5].upper() if case == CASES["cloud_key"] else SHOWN[:5])
        assert SHOWN.casefold() not in safe.casefold(), text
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


@pytest.mark.parametrize("case", UNQUOTED.values(), ids=UNQUOTED)
def test_the_line_after_an_unquoted_value_stays_as_it_does_outside_json(case):
    for depth, after in itertools.product((1, 2, 3), ("\nstatus: ready now", "\r\nstatus: ready now", "\n\nstatus: ready")):
        text = f"x\t{case}{after}"
        safe = sanitize_credential_text(in_json(text, depth))

        assert safe == in_json(sanitize_credential_text(text), depth)
        assert SHOWN not in safe and safe.endswith(in_json(after, depth))


# A quote ends the string around it, and a value may end with backslashes of its own.
@pytest.mark.parametrize("case", UNQUOTED.values(), ids=UNQUOTED)
def test_the_string_around_an_unquoted_value_and_the_field_after_it_stay(case):
    for depth, after, ending in itertools.product((1, 2, 3), ("", "\tstatus: ready", "\nstatus: ready"), ("", "\\", "\\\\")):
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
def test_a_value_left_empty_or_open_ends_with_the_string_around_it(name):
    for value, gap, depth, indent in itertools.product(UNFINISHED, "\n\t", (1, 2, 3), (None, 2)):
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


# A name inside a header's value, and a value that is only opened there: both rules read on from the same place.
@pytest.mark.parametrize("header", [
    f"{COOKIE.title()}: a=", f"Set-{COOKIE.title()}: a=", f"{COOKIE.title()}: {TOKEN}=", f"{COOKIE.title()}: b=1; {TOKEN}=",
    f"x {COOKIE.title()}: a=",
])
def test_a_header_on_the_first_line_goes_no_further_than_the_string_around_it(header):
    for depth, value in itertools.product((1, 2, 3), ("(", "[", f"({SHOWN}", f"[{SHOWN}")):
        text = f"{header}{value}"
        for _ in range(depth):
            text = json.dumps({"log": text, "state": "fine"})
        safe = sanitize_credential_text(text)

        assert SHOWN not in safe
        for _ in range(depth):
            outer = json.loads(safe)
            safe = outer["log"]
            assert outer["state"] == "fine"
        assert safe.startswith(header.split("=")[0])


@pytest.mark.parametrize("after", ["a \"b\" c", 1, -2.5, True, None, [], {}, ["b"], {"b": [1]}, [[2]], [True, 2], [False], [None, 2]], ids=repr)
def test_whatever_json_value_follows_that_string_stays(after):
    for depth, indent, header, value in itertools.product(
        (1, 2, 3), (None, 2), (COOKIE.title(), f"Set-{COOKIE.title()}"), ("(", f"({SHOWN}", f"[{SHOWN}"),
    ):
        for held in (
            {"h": f"{header}: a={value}", "next": after, "state": "fine"}, [f"{header}: {TOKEN}={value}", after, "fine"],
        ):
            text = json.dumps(held, indent=indent)
            for _ in range(depth - 1):
                text = json.dumps(text)
            safe = sanitize_credential_text(text)

            assert SHOWN not in safe
            for _ in range(depth):
                safe = json.loads(safe)
            assert list(safe.values() if isinstance(held, dict) else safe)[1:] == [after, "fine"]


@pytest.mark.parametrize("gap", [0, 1, 39, 40, 41, 400])
def test_the_space_before_a_string_changes_nothing(gap):
    safe = sanitize_credential_text("note" + " " * gap + f'"{COOKIE.title()}: a=({SHOWN}", "next": "fine"')

    assert SHOWN not in safe and safe.endswith('", "next": "fine"')


# The header stops at the value's own quote. The name in front of it still has the whole value hidden.
@pytest.mark.parametrize("value", [f'("a", "{SHOWN}")', f"a'{SHOWN}", f'a"{SHOWN}', f'b"a {SHOWN}"', f'"a" + "{SHOWN}"'])
@pytest.mark.parametrize("header", [f"{COOKIE.title()}: ", f"{COOKIE.title()}: a=1; ", f"Set-{COOKIE.title()}: "])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_quoted_value_named_in_a_header_after_a_tab_is_hidden_whole(depth, header, value):
    text = f"x\t{header}{TOKEN}={value}"
    for _ in range(depth):
        text = json.dumps({"log": text, "state": "fine"})

    assert SHOWN not in sanitize_credential_text(text)


@pytest.mark.parametrize("name", [f"{WORD}=", f"{WORD}: ", f"{TOKEN}=", f"{AUTH}: Bearer ", f"default {WORD} ", f"oauth_{TOKEN} "])
def test_a_value_of_only_backslashes_is_hidden_and_the_field_after_it_stays(name):
    for depth, count, gap in itertools.product((1, 2, 3), (1, 2, 3), "\n\t"):
        after = f"{gap}state is good"
        text = f"x\t{name}" + "\\" * count + after
        for _ in range(depth):
            text = json.dumps({"log": text, "state": "fine"})
        safe = sanitize_credential_text(text)

        for _ in range(depth):
            safe = json.loads(safe)["log"]
        # After an authorization scheme a lone backslash is no value, in JSON or outside it.
        assert safe == f"x\t{name}" + ("\\" * count if name.startswith(AUTH) else REDACTION_MARKER) + after


# Each looks as if a string were open before the name. None is JSON there, so nothing says where the value ends.
LEFT_OPEN = [
    "it's ", "rock 'n roll ", 'say " ', 'say: "', '{"x": "', 'f("a", "', '["', "{'a': \"", 'log: \\"', "curl -H '", 'curl -H "',
]
NAMED_THERE = [f"{AUTH}: Bearer {TOKEN}=", f"default {WORD} {TOKEN}=", f"{WORD}={COOKIE}=", f"{TOKEN}={AUTH}="]


@pytest.mark.parametrize("name", [
    f"machine host login ann {WORD} ", f"default {WORD} ", f"oauth_{TOKEN} ", f"{AUTH}: Bearer ", f"{AUTH.lower()} bearer ",
])
def test_a_word_that_ends_in_backslashes_is_hidden_as_far_as_outside_json(name):
    values = [word + "\\" * count for word in (SHOWN, "a\\b", "") for count in range(5) if word or count]
    after = ("", '" more', "' more", "\nnext", "\r\nnext", "\tnext", '", "state": "fine"}')
    for value, rest, gap, depth in itertools.product(values, after, "\n\t", (1, 2, 3)):
        text = f"x{gap}{name}{value}{rest}"
        safe = text
        for _ in range(depth):
            safe = json.dumps(safe)
        safe = sanitize_credential_text(safe)
        for _ in range(depth):
            safe = json.loads(safe)

        assert safe == sanitize_credential_text(text), (value, rest, depth)


@pytest.mark.parametrize("value", [
    f'["", "{SHOWN}"]', f'("", "{SHOWN}"', f"('a\", ', '{SHOWN}')", f'("a", "{SHOWN}")', f'"a" + "{SHOWN}"', f"\"a'{SHOWN}\"",
    # What JSON writes after a string, inside the value.
    f"'a\", \"{SHOWN}'", f"'a\"}}{SHOWN}'", f"'a\": 1{SHOWN}'", f"['a\"}}', '{SHOWN}'", f"('a\", \"b', '{SHOWN}')",
    f"'a\", \"{SHOWN}\", \"b'", f"'a\"}}, {SHOWN}'", f"('a\", 1, ', '{SHOWN}')", f"`a\", [1], {SHOWN}`", f'[", ", "{SHOWN}"]',
])
def test_a_quote_left_open_before_a_name_shows_none_of_its_value(value):
    for before, name, depth in itertools.product(LEFT_OPEN, NAMED_THERE, range(3)):
        text = f"{before}{name}{value}"
        for _ in range(depth):
            text = json.dumps({"log": text, "state": "fine"})

        assert SHOWN not in sanitize_credential_text(text), text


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


@pytest.mark.parametrize("unit", [
    f"{COOKIE}: a=(", f"{COOKIE}: {TOKEN}=[", f'"{COOKIE}: a=(", ', f'\\"{COOKIE}: {TOKEN}=(', f'["{COOKIE}: a=" ',
    f'"{COOKIE}: a=(", "' + "b" * 60, f'"{COOKIE}: a=(", "\\\\',
    f"\"{COOKIE}: a='\", 1, ", f"{COOKIE}: a\\n{WORD}=", f"\\t{COOKIE}: a=",
])
@pytest.mark.parametrize("start", ["", '{"log": "'], ids=["plain", "in_json"])
def test_the_time_after_a_cookie_header_grows_with_the_text(start, unit):
    text = start + unit * (200_000 // len(unit))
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
