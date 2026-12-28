"""In JSON text a line break or tab is written with a letter, which touches the name or key after it. Made-up words only."""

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
