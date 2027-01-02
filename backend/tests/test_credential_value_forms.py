"""A value given to a credential name is hidden whole, however its string is written. Made-up words only."""

import json
import time

import pytest

from host_access.credential_sanitizer import (
    REDACTION_MARKER, contains_credential, credential_spans, sanitize_credential_data, sanitize_credential_text,
)
from host_access.source_redaction import sanitize_source


ONE, TWO = "Alpha7Quartz3Zed", "Bravo8Lumen4Yak"
Q, S, B, D = '"', "'", "`", chr(36)
Q3, S3 = Q * 3, S * 3
KEYS = ("pass" + "word", "api" + "_key", "db_" + "tok" + "en")
COOKIE, AUTH = "coo" + "kie", "Author" + "ization"

# What stands after the name: how the value starts and ends, and the files it is written in.
STRINGS = {
    "plain": (f" = {Q}{ONE} {TWO}{Q}", ".py .ts .toml"),
    "raw": (f" = r{Q}{ONE} {TWO}{Q}", ".py"),
    "bytes": (f" = b{Q}{ONE},{TWO}{Q}", ".py"),
    "raw_bytes": (f" = Rb{S}{ONE} {TWO}{S}", ".py"),
    "formatted": (f" = f{Q}{ONE}{{user}}{TWO}{Q}", ".py"),
    "formatted_single": (f" = f{S}{{a + b}} {ONE}-{{user}}-{TWO}{S}", ".py"),
    "formatted_item": (f" = f{Q}{ONE}{{d[{S}x{S}]}}{TWO}{Q}", ".py"),
    "triple": (f" = {Q3}{ONE} {TWO}{Q3}", ".py .toml"),
    "triple_lines": (f" = {Q3}{ONE}\n{TWO}\n{Q3}", ".py .toml"),
    "triple_single": (f" = {S3}\n{ONE}\n{TWO}{S3}", ".py .toml"),
    "triple_formatted": (f" = f{Q3}{ONE}{{user}}\n{Q}{TWO}{Q} {Q3}", ".py"),
    "template": (f" = {B}{ONE}{D}{{user}}{TWO}{B};", ".ts .js"),
    "template_words": (f" = {B}{ONE} {TWO}{B};", ".ts .js"),
    "template_lines": (f" = {B}\n{ONE}\n{TWO}{B};", ".ts .js"),
    "template_raw": (f" = String.raw{B}{ONE} {TWO}{B};", ".ts .js"),
    "escaped_quote": (f" = {Q}{ONE}\\{Q}{TWO}{Q}", ".py .ts .toml"),
    "escaped_quote_first": (f" = {S}\\{S}{ONE} {TWO}{S}", ".py .ts"),
    "escaped_backslash_then_quote": (f" = {Q}{ONE}\\\\\\{Q}{TWO}{Q}", ".py .ts .toml"),
    "doubled_quote": (f": {S}{ONE}{S}{S}{TWO}{S}", ".yaml"),
    "shell_dollar_single": (f"={D}{S}{ONE} {TWO}{S}", ".sh"),
    "shell_dollar_double": (f"={D}{Q}{ONE} {TWO}{Q}", ".sh"),
    "shell_glued": (f"={Q}{ONE}{Q}{TWO}", ".sh"),
    "glued_open": (f"=f{Q}{ONE}{Q}{Q}{TWO}\\n{Q}", ".py"),
    "shell_dollar_glued": (f"={D}{S}{ONE}{S}{TWO}", ".sh"),
    "shell_two_strings": (f"={D}{S}{ONE}{S}{Q}{TWO}{Q}", ".sh"),
    "joined": (f" = f{Q}{ONE}{Q}+{Q}{TWO}{Q}", ".py .js"),
    "joined_lines": (f" = {Q}{ONE}{Q} +\n  {Q}{TWO}{Q};", ".js"),
    "joined_template": (f" = {B}{ONE}{B}+{Q}{TWO}{Q};", ".js"),
    "joined_in_brackets": (f" = ({Q}{ONE}{Q}+{Q}{TWO}{Q})", ".js"),
    "template_nested": (f" = {B}{ONE}{D}{{a ? {B}b{B} : {B}c{B}}} {TWO}{B};", ".ts"),
    "typed": (f": str = {Q}{ONE} {TWO}{Q}", ".py"),
    "typed_union": (f": str | None = f{Q}{ONE}{{user}}{TWO}{Q}", ".py"),
    "typed_generic": (f": Final[str] = {Q}{ONE} {TWO}{Q}", ".py"),
    "typed_script": (f": string = {Q}{ONE} {TWO}{Q};", ".ts"),
    "typed_script_union": (f": string | undefined = {B}{ONE} {TWO}{B};", ".ts"),
    "typed_deep": (f": dict[str, list[str]] = {Q}{ONE} {TWO}{Q}", ".py"),
    "typed_script_deep": (f": Map<string, Array<string>> = {Q}{ONE} {TWO}{Q};", ".ts"),
    "typed_list": (f": list[str] = [{Q}{ONE}{Q}, {Q}{TWO}{Q}]", ".py"),
    "typed_script_list": (f": string[] = [{Q}{ONE}{Q}, {Q}{TWO}{Q}];", ".ts"),
    "typed_lines": (f": str = (\n    {Q}{ONE}{Q}\n    {Q}{TWO}{Q}\n)", ".py"),
    "bracketed_lines": (f" = (\n    {Q}{ONE}{Q}\n    f{Q}{{user}}{TWO}{Q}\n)", ".py"),
    "bracketed_open": (f" = ({Q}{ONE}{Q}{Q}{TWO}\\n{Q}", ".py"),
    "bracketed_triple": (f" = ({Q3}{ONE}\n{TWO}{Q3})", ".py"),
    "pair": (f" = ({Q}{ONE}{Q}, {S}{TWO}{S})", ".py"),
    "list": (f": [{Q}{ONE}{Q}, {Q}{TWO}{Q}]", ".yaml"),
    "list_lines": (f": [\n  {Q}{ONE}{Q},\n  {Q}{TWO}{Q}\n]", ".yaml"),
    "list_comments": (f" = [\n  {Q}{ONE}{Q},  # it{S}s one\n  {Q}{TWO}{Q},\n]", ".py .toml"),
    "list_comment_first": (f" = [\n  # one\n  {Q}{ONE}{Q},\n  {Q}{TWO}{Q},\n]", ".py .toml"),
    "list_script_comments": (f" = [\n  {Q}{ONE}{Q}, // one ]\n  {Q}{TWO}{Q},\n];", ".js"),
    "list_nested": (f" = [[{Q}{ONE}{Q}], [{Q}{TWO}{Q}]]", ".py"),
    "list_mixed": (f" = [{Q}{ONE}{Q}, None, 3, {Q}{TWO}{Q}]", ".py"),
    "short_declaration": (f" := {Q}{ONE} {TWO}{Q}", ".go"),
    "arrow": (f" => {S}{ONE} {TWO}{S}", ".rb"),
    "compared": (f" == {Q}{ONE} {TWO}{Q}", ".rb"),
    "block": (f": |\n  {ONE}\n  {TWO}", ".yaml .yml"),
    "block_folded": (f": >-\n\n    {ONE}\n\n      {TWO}", ".yaml"),
    "block_number": (f": |2\n      {ONE}\n  {TWO}", ".yaml"),
    "block_windows": (f": |+\r\n  {ONE}\r\n  {TWO}", ".yaml"),
}
CASES = [
    pytest.param(f"{key}{after}\nuser = 1\n", suffix, id=f"{key}-{name}{suffix}")
    for key in KEYS for name, (after, files) in STRINGS.items() for suffix in ("", *files.split())
]


def _shown(text: str | None) -> list[str]:
    return [] if text is None else [word for word in (ONE, TWO) if word in text]


def _read(text: str, suffix: str) -> str:
    """What a file read shows: the source path, or the text rules where it doesn't apply."""
    source = sanitize_source(text, suffix) if suffix else None
    return sanitize_credential_text(text) if source is None else source


@pytest.mark.parametrize(("text", "suffix"), CASES)
def test_a_value_is_hidden_whole_however_its_string_is_written(text, suffix):
    read = _read(text, suffix)

    assert _shown(read) == []
    assert contains_credential(text)
    assert len(read.splitlines()) == len(text.splitlines())
    assert read.endswith("\nuser = 1\n")


@pytest.mark.parametrize("key", [*KEYS, COOKIE, "Set-" + COOKIE.title(), AUTH, "proxy-" + AUTH.lower()])
@pytest.mark.parametrize("value", [
    f"{Q}{ONE} {TWO}{Q}", f"{S}{ONE}=1; {TWO}{S}", f"f{Q}{ONE}{{user}}{TWO}{Q}", f"{Q3}{ONE}\n{TWO}{Q3}",
    f"{Q}Bearer {ONE} {TWO}{Q}", f"f{Q}Bearer {ONE}{{user}}{TWO}{Q}", f"{Q}Digest {ONE}, {TWO}{Q}",
], ids=["words", "pairs", "formatted", "triple", "bearer", "bearer_formatted", "digest"])
@pytest.mark.parametrize("name_quote", [Q, S])
def test_a_quoted_name_hides_its_whole_string(key, value, name_quote):
    text = f"h = {{{name_quote}{key}{name_quote}: {value}, 'user': 1}}\n"

    assert _shown(sanitize_credential_text(text)) == []
    assert _shown(_read(text, ".py")) == []
    assert sanitize_credential_text(text).endswith(", 'user': 1}\n")


@pytest.mark.parametrize("key", [*KEYS, COOKIE, AUTH])
@pytest.mark.parametrize("value", [
    f"{ONE} {TWO}", f'{ONE}"{TWO}', f'"{ONE} {TWO}', f'{ONE}"mid"{TWO}', f'{ONE}\\"{TWO}\\', f'{ONE}\n{TWO}', f"{ONE}\\\\",
], ids=["words", "quote", "quote_first", "quotes", "backslashes", "line", "backslashes_last"])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_json_inside_json_strings_hides_its_whole_value(key, value, depth):
    text = {key: value, "user": "ann"}
    for _ in range(depth):
        text = json.dumps(text)
    safe = sanitize_credential_text(text)

    assert _shown(safe) == []
    for _ in range(depth):
        safe = json.loads(safe)
    assert safe == {key: REDACTION_MARKER, "user": "ann"}


@pytest.mark.parametrize("indent", [None, 2])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_list_in_json_inside_json_strings_is_hidden_whole(depth, indent):
    text = {KEYS[0]: [ONE, f'a"{TWO}'], "user": "ann"}
    for _ in range(depth):
        text = json.dumps(text, indent=indent)
    safe = sanitize_credential_text(text)

    assert _shown(safe) == []
    assert "ann" in safe


@pytest.mark.parametrize("value", [
    f"{Q}{ONE}{Q}+{S}{TWO}{S}", f"{S}{ONE}{S} + {Q}{TWO}{Q}", f"{Q}{ONE}{Q}+{B}{TWO}{B}", f"{B}{ONE}{B} + {S}{TWO}{S}",
    f"{Q}{ONE}{Q}{S}{TWO}{S}", f"{S}{ONE}{S}{Q}{TWO}{Q}", f"{Q}{ONE}{Q}{B}{TWO}{B}", f"{Q}{ONE}{Q}f{Q}{TWO}{Q}",
    f"{S}{ONE}{S}\\{S}{S}{TWO}{S}", f"{S}{ONE}{S}{Q}{S}{Q}{S}{TWO}{S}", f"{D}{S}{ONE}{S}{Q}a {TWO}{Q}",
    *(f"{quote}{ONE}{quote}{between}{quote}{TWO}{quote}" for quote in (Q, S) for between in (
        "+name+", "+str(n)+", f"+f({Q}k{Q})+", "+a.b+", ".concat(", "||name||", "+a+b+",
    )),
])
@pytest.mark.parametrize("name", [KEYS[0], COOKIE])
@pytest.mark.parametrize("depth", [0, 1, 2, 3])
def test_strings_joined_with_other_quotes_are_hidden_together(value, name, depth):
    text = f"don't\nexport {name}={value}\nuser=ann\n"
    for _ in range(depth):
        text = json.dumps([text])
    safe = sanitize_credential_text(text)

    assert _shown(safe) == [] and "user=ann" in safe


@pytest.mark.parametrize("rest", [
    *(f"{between}{Q}{TWO}{Q}" for between in ("+get(k=1)+", "+f(a==b)+", "+(a?b:c)+", "+a::b()+", "+p->f()+")),
    *(f"{mark}{TWO}" for mark in "-/.@#:+%~^*!?=|"),
    *(f"{mark}\\{quote}{TWO}" for mark in ("", "-", "+", "x", "\\\\", f"{Q}x{Q}") for quote in (Q, S, B)),
    *(f"\\\\{quote}{TWO}{quote}" for quote in (Q, S, B)), f"\\{Q}{TWO}\\{Q}", f"{S}{S}{S}{TWO}{S}", f"{Q}{Q}{Q}{TWO}{Q}",
])
@pytest.mark.parametrize("name", [KEYS[0], COOKIE])
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_in_a_json_string_what_follows_with_no_space_is_hidden_with_the_value(rest, name, depth):
    text = f"export {name}={Q}{ONE}{Q}{rest}\nuser=ann\n"
    for _ in range(depth):
        text = json.dumps([text])
    safe = sanitize_credential_text(text)

    assert _shown(safe) == [] and "user=ann" in safe
    for _ in range(depth):
        safe = json.loads(safe)[0]


@pytest.mark.parametrize("after", [f">{TWO}</a>", f"/>{TWO}", f":\n{TWO}", f"):\n{TWO}", f": {TWO}", f", b={Q}{TWO}{Q}"])
@pytest.mark.parametrize("depth", [0, 1, 2, 3])
def test_in_a_json_string_what_ends_a_tag_or_a_line_is_not_hidden_with_the_value(after, depth):
    text = f"<a {KEYS[0]}={Q}{ONE}{Q}{after}\n"
    for _ in range(depth):
        text = json.dumps([text])

    assert _shown(sanitize_credential_text(text)) == [TWO]


@pytest.mark.parametrize(("before", "after"), [
    (f"f({S}", f"{S}, {S}b{S}, {S}c{S})\n"), (f"[{B}a{B}, {S}", f"{S},{S}b{S}]\n"), (f"Use {B}", f"{B} and {B}b{B} here\n"),
    ("f(", f")+{Q}b{Q}\n"), ("f(", f").g({Q}b{Q})\n"), ("", f" b={Q}c{Q}\n"), ("", f"|b={Q}c{Q}\n"), (f"{S}f(", f"){S}+{S}b{S}\n"),
    (S3, f"{S3} + {S}b{S}\n"), (f"<x y={S}", f"{S}>b</x><y z={S}c{S}>\n"), (f"{S}a{S}.b({S}", f"{S}b{S}c{S})\n"),
])
def test_text_after_a_value_that_is_no_part_of_it_stays_as_written(before, after):
    assert sanitize_credential_text(f"{before}{KEYS[0]}={Q}{ONE}{Q}{after}").endswith(after)


@pytest.mark.parametrize("gap", [" ", "\n    ", " \\\n    "])
@pytest.mark.parametrize("kind", [
    "str", f"&{S}static str", f"Option<&{S}static str>", f"{Q}str{Q}", f"{S}str | None{S}", f"Literal[{Q}a{Q}]",
    "Annotated[str, Field(min_length=1)]", "readonly string[]", "Array<{a: string}>", "Map<string, Array<string>>",
    "std::string", "a::b<c::d>", "&mut String", f"&{S}a mut String", "keyof T", "typeof x",
    "[u8; 4]", "[string, string]", "{a: string}", "() => string",
])
@pytest.mark.parametrize("depth", [0, 1, 2])
def test_a_value_after_a_type_is_hidden_also_on_the_next_line(kind, gap, depth):
    text = f"const {KEYS[0]}: {kind} ={gap}{Q}{ONE} {TWO}{Q}\nuser = {Q}ann{Q}\n"
    for _ in range(depth):
        text = json.dumps([text])
    safe = sanitize_credential_text(text)

    assert _shown(safe) == [] and "ann" in safe


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_yaml_block_in_a_json_string_is_hidden_to_its_last_line(depth):
    text = {"content": f"db:\n  {KEYS[0]}: |\n    {ONE}\n\n    {TWO}\n  user: ann\n"}
    for _ in range(depth):
        text = json.dumps(text)
    safe = sanitize_credential_text(text)

    assert _shown(safe) == []
    for _ in range(depth):
        safe = json.loads(safe)
    assert safe["content"].endswith("\n  user: ann\n")


@pytest.mark.parametrize("marks", ["++++", " -+ "])
def test_a_yaml_block_in_a_diff_is_hidden_to_its_last_line(marks):
    lines = (f"  {KEYS[0]}: |", f"    {ONE}", f"    {TWO}", "  user: ann")
    safe = sanitize_credential_text("".join(f"{mark}{line}\n" for mark, line in zip(marks, lines, strict=True)))

    assert _shown(safe) == []
    assert safe.endswith(f"{marks[3]}  user: ann\n") and safe.count("\n") == 4


@pytest.mark.parametrize("value", [f"{Q}{ONE} {TWO}{Q}", f"{S}Digest {ONE} {TWO}{S}", f"str = {Q}{ONE}{Q}", f"[{Q}{ONE}{Q}]"])
@pytest.mark.parametrize("name", [AUTH, AUTH.lower(), COOKIE, "set-" + COOKIE, f"{Q}{AUTH}{Q}", f"{Q}{COOKIE}{Q}"])
def test_a_header_name_before_a_colon_hides_the_string_after_it(name, value):
    safe = sanitize_credential_text(f"{name}: {value}\nuser: ann\n")

    assert _shown(safe) == [] and safe.endswith("\nuser: ann\n")


def test_a_template_after_one_that_ended_on_its_line_is_hidden():
    text = f"f({B}one\ntwo{B}, {{ {KEYS[0]}: {B}{ONE} {TWO}{B} }});\n"

    assert _shown(sanitize_credential_text(text)) == []


def test_a_list_cut_before_its_end_is_hidden_over_its_strings_and_comments():
    text = f"{KEYS[0]} = [\n  {Q}{ONE}{Q},\n  # two\n  {Q}{TWO}{Q},\nuser: ann\n"
    safe = sanitize_credential_text(text)

    assert _shown(safe) == [] and safe.endswith("\nuser: ann\n")


@pytest.mark.parametrize(("value", "safe"), [
    ("Bearer", REDACTION_MARKER), ("basic ", REDACTION_MARKER), (f"Digest {ONE}", REDACTION_MARKER),
    (f"Bearer {ONE}", f"Bearer {REDACTION_MARKER}"), (f"Bearer {ONE}\n{TWO}", f"Bearer {REDACTION_MARKER}"),
])
def test_a_header_in_a_mapping_is_hidden_also_when_it_is_one_word(value, safe):
    assert sanitize_credential_data({AUTH: value}) == {AUTH: safe}


def test_a_cookie_setting_is_hidden_with_and_without_its_first_word():
    for name in (COOKIE, "set-" + COOKIE, "Set-" + COOKIE.title()):
        assert _shown(sanitize_credential_text(f"{name}={Q}{ONE}=1; {TWO}{Q}\n")) == []


@pytest.mark.parametrize("suffix", [".yaml", ".yml"])
@pytest.mark.parametrize("text", [
    "db: {%s: %s}\n", "db: {user: app, %s: %s}\n", "db: {\n  user: app,\n  %s: %s\n}\n", 'db: {"%s": %s}\n',
    "- {name: a, %s: %s}\n", "db: {%s: &shared %s}\n", "db: {%s: !!str %s}\n",
], ids=["one", "second", "lines", "quoted_name", "in_a_list", "anchored", "tagged"])
@pytest.mark.parametrize("key", KEYS)
def test_a_value_in_inline_yaml_is_hidden_in_a_file_read(suffix, text, key):
    safe = sanitize_source(text % (key, ONE), suffix)

    assert safe is not None and _shown(safe) == []
    assert key in safe and safe.count("\n") == text.count("\n")


@pytest.mark.parametrize(("text", "suffix"), [
    (f"{KEYS[0]} = f{Q}{{name}}{Q}\n", ""),
    (f"{KEYS[0]} = f{Q}{{self.name}}{Q}\n", ".py"),
    (f"{KEYS[0]} = {B}{D}{{name}}{B};\n", ""),
    (f"{KEYS[0]}: str = {Q}{Q}\n", ".py"),
    (f"{KEYS[0]} = {Q3}{Q3}\n", ".py"),
    (f"{Q}{AUTH}{Q}: f{Q}Bearer {{name}}{Q}\n", ""),
    (f"{Q}{AUTH}{Q}: {Q}Bearer {Q} + name\n", ""),
    (f"db: {{{KEYS[0]}: *shared, user: app}}\n", ".yaml"),
    (f"The {B}{KEYS[0]}:{B} field and the {B}user{B} field\n", ".md"),
    (f"Set {B}{AUTH}={B} and the {B}user{B} field\n", ""),
    (f"{KEYS[0]} = (user.name)\n", ".py"),
    (f"if {KEYS[2]} == {Q}--{Q} or {KEYS[2]} == {S}not_found{S}:\n    pass\n", ".py"),
    (f"rows.map({KEYS[2]} => {KEYS[2]}.id)\n", ".ts"),
    (f"rows.map({KEYS[2]} =>\n  save(user),\n  next(user),\n)\n", ".ts"),
    (f"if {KEYS[0]} == other:\n    pass\n", ".py"),
    (f"{{{KEYS[0]}: {{a: string}}, b: {Q}c{Q}}}\n", ".ts"),
    (f"{KEYS[0]}: () => load(user),\nb = {Q}c{Q}\n", ".ts"),
])
def test_references_and_names_stay_as_written(text, suffix):
    assert _read(text, suffix) == text


def test_inline_code_that_ends_in_a_name_hides_nothing_after_its_closing_mark():
    after = f" field and the {B}user{B} field\n"

    assert sanitize_credential_text(f"The {B}{KEYS[0]}:{B}{after}").endswith(after)


@pytest.mark.parametrize("quote", [Q, S, f"\\{Q}"])
@pytest.mark.parametrize("value", [f"{ONE}=", f"{ONE}=b", f"{ONE}=="])
@pytest.mark.parametrize("name", [KEYS[0], "cookie", "Set-Cookie"])
def test_the_quote_that_closes_a_labels_own_string_opens_no_value(quote, value, name):
    after = f", {quote}Accept: a{quote}, {quote}user{quote}]\n"
    safe = sanitize_credential_text(f"[{quote}{name}: {value}{quote}{after}")

    assert safe.endswith(after)


@pytest.mark.parametrize("before", [Q3, S3, "", f"{Q}a{Q}, "])
def test_a_typed_name_that_opens_a_long_string_still_hides_its_value(before):
    assert _shown(sanitize_credential_text(f"{before}{KEYS[0]}: str=b{before[:1] or Q}{ONE} {TWO}{before[:1] or Q}\n")) == []


@pytest.mark.parametrize("opening", [Q3, S3, B, f"f{Q3}", f"({Q3}", f"[f{S3}", f"({B}"])
def test_a_long_string_cut_before_its_end_is_hidden_to_the_end_of_the_line(opening):
    text = f"{KEYS[0]} = {opening}{ONE} {TWO}\nuser: ann\n"

    assert _shown(sanitize_credential_text(text)) == []
    assert sanitize_credential_text(text).endswith("\nuser: ann\n")


def test_the_quotes_and_prefix_stay_around_a_hidden_value():
    for opening, closing in ((f"f{Q}", Q), (f"r{S}", S), (f"b{Q3}", Q3), (B, B), (f"\\{Q}", f"\\{Q}")):
        text = f"{KEYS[0]} = {opening}{ONE} {TWO}{closing}, user"
        assert sanitize_credential_text(text) == f"{KEYS[0]} = {opening}{REDACTION_MARKER}{closing}, user"
        start = text.index(ONE)
        assert credential_spans(text) == [(start, text.index(TWO) + len(TWO))]


def test_a_hidden_comparison_reads_the_same_the_second_time():
    safe = sanitize_credential_text(f"if {KEYS[2]} == {Q}{ONE}{Q}:\n")

    assert safe == f"if {KEYS[2]} == {Q}{REDACTION_MARKER}{Q}:\n"
    assert sanitize_credential_text(safe) == safe


REPEATED = [
    f"{KEYS[0]}={B}\\", f"{KEYS[0]}={Q3}", f"{KEYS[0]}={S3}\\", f"{KEYS[0]}={Q}\\\\", f"{KEYS[0]}: a | ", f"{KEYS[0]}: a.",
    f"{KEYS[0]}: |\n  ", f"{Q}{AUTH}{Q}: {Q}", f"{KEYS[0]}={S}a{S}{S}", f"{KEYS[0]}=({Q}a{Q}",
    f"{KEYS[0]}=&", f"{KEYS[0]}=&user=1&", f"{KEYS[0]}: a[", f"{KEYS[0]}: a<b, ", f"{KEYS[0]}: | #", f"{KEYS[0]}: | # a ",
    f"{KEYS[0]}={B}{D}{{", f"{KEYS[0]}=[{Q}a{Q}, # ", f"{KEYS[0]}={Q}a{Q}+", f"{KEYS[0]}: |\\n  ",
    f"{KEYS[0]}=({Q3}", f"{KEYS[0]}=({B}\\", f"{KEYS[0]} == {Q}a", f"{KEYS[0]}=[\\{Q}", f"{KEYS[0]}=(, , ", "\\" * 40 + Q,
    f"{KEYS[0]}: !", f"&{KEYS[0]}: ", f"{KEYS[0]}: >\\r ", f"{KEYS[0]}: a[{Q}b{Q}, ", f"{KEYS[0]}: {Q}a{Q}|", f"{KEYS[0]}={S}a{S}{Q}b{Q}",
    f"{KEYS[0]}=\\{Q}{Q}, ", f"{KEYS[0]}: \\{S}{S}, ", f"{KEYS[0]}=(\\\\{S}{S}", f"{KEYS[0]}: [{{(",
    f"{KEYS[0]}=\\{Q}a\\{Q}+f(k=1)+",
]
OPENED = [f"{KEYS[0]}={B}", f"{KEYS[0]}=[{Q}a{Q}", f"{KEYS[0]}: a[", "- " * 40_000]


@pytest.mark.parametrize(("start", "unit"), [
    *(("", unit) for unit in REPEATED),
    *((start, unit) for start in OPENED for unit in ("\\" * 40 + Q, f"{KEYS[0]}: |\\n  ", f"{KEYS[0]}={S}a{S}{Q}b{Q}")),
])
def test_the_time_grows_with_the_text_not_its_square(start, unit):
    # 200,000 characters take under 1 s; a rule that reads to the end at every name takes over 20 s.
    text = start + unit * (200_000 // len(unit))
    started = time.perf_counter()
    sanitize_credential_text(text)

    assert time.perf_counter() - started < 5
