"""hide_field_values on the lines agent-browser 0.31.2 prints: what it hides, and what it leaves for the agent."""
import json
import logging
import re

import pytest

from host_access.browser_cli import CommandResult
from host_access.browser_field_values import hidden_snapshot, hide_field_values


def _refs(snapshot):
    """What agent-browser lists beside a snapshot in which every line with a ref is an element."""
    found = re.findall(r'^ *- (\S+)(?: ("(?:\\.|[^"\\])*"))? \[(?:[^\]]*, )?ref=(e\d+)\]', snapshot, re.M)
    return {ref: {"role": role, "name": "" if "\\x" in name else json.loads(name or '""')} for role, name, ref in found}


def _hide(snapshot, refs=None, interactive=None):
    """The snapshot as an agent gets it: a full one, or with `refs` given an interactive-only one (-i)."""
    interactive = refs is not None if interactive is None else interactive
    return hide_field_values(snapshot, _refs(snapshot) if refs is None else refs, interactive=interactive)


# Every field here holds Typed1, except where a line says otherwise.
_LAYOUT_TABLE = """\
- LayoutTable
  - LayoutTableRow
    - LayoutTableCell "Email"
    - LayoutTableCell "Typed1"
      - textbox [ref=e3]: Typed1
        - StaticText "Typed1"
- button "Sign in" [ref=e4]"""
_DATA_TABLE = """\
- table
  - row
    - rowheader "User name" [ref=e1]
    - cell "Typed1" [ref=e2]
      - textbox [required, ref=e3]: Typed1
        - StaticText "Typed1\""""
_DATA_TABLE_SHORT = """\
- rowheader "User name" [ref=e1]
- cell "Typed1" [ref=e2]
  - textbox [required, ref=e3]: Typed1"""
_CHECKBOX = """\
- LabelText
  - checkbox "Send Typed1 copies" [checked=false, ref=e1]
  - StaticText "Send "
  - textbox [ref=e2]: Typed1
    - StaticText "Typed1"
  - StaticText " copies\""""
_CHECKBOX_SHORT = """\
- checkbox "Send Typed1 copies" [checked=false, ref=e1]
- textbox [ref=e2]: Typed1"""


@pytest.mark.parametrize("snapshot, refs, expected", [
    (_LAYOUT_TABLE, None, """\
- LayoutTable
  - LayoutTableRow
    - LayoutTableCell "Email"
    - LayoutTableCell [name hidden]
      - textbox [ref=e3]: [value hidden]
- button "Sign in" [ref=e4]"""),
    (_DATA_TABLE, None, """\
- table
  - row
    - rowheader "User name" [ref=e1]
    - cell [name hidden] [ref=e2]
      - textbox [required, ref=e3]: [value hidden]"""),
    (_DATA_TABLE_SHORT, _refs(_DATA_TABLE_SHORT), """\
- rowheader "User name" [ref=e1]
- cell [name hidden] [ref=e2]
  - textbox [required, ref=e3]: [value hidden]"""),
    (_CHECKBOX, None, """\
- LabelText
  - checkbox [name hidden] [checked=false, ref=e1]
  - StaticText "Send "
  - textbox [ref=e2]: [value hidden]
  - StaticText " copies\""""),
    (_CHECKBOX_SHORT, _refs(_CHECKBOX_SHORT), """\
- checkbox [name hidden] [checked=false, ref=e1]
- textbox [ref=e2]: [value hidden]"""),
], ids=["layout-table", "data-table", "data-table-i", "checkbox", "checkbox-i"])
def test_a_name_that_repeats_a_fields_value_is_hidden_and_its_role_ref_and_state_stay(snapshot, refs, expected):
    assert _hide(snapshot, refs) == expected


@pytest.mark.parametrize("snapshot, expected", [
    # The field's own name, from a page that names it after its value.
    ('- textbox "Self Typed1" [ref=e3]: Typed1', '- textbox [name hidden] [ref=e3]: [value hidden]'),
    # The name and the value are the same, so only the text beneath shows what was typed.
    ('- textbox "Typed1" [ref=e2]\n  - StaticText "Typed1"', '- textbox [name hidden] [ref=e2]'),
    # A label around two fields: the first field's name holds the second one's value.
    ('- textbox "Two and Typed2 fields" [ref=e1]: Typed1\n- textbox [ref=e2]: Typed2',
     '- textbox [name hidden] [ref=e1]: [value hidden]\n- textbox [ref=e2]: [value hidden]'),
    # Before the field and inside a longer word.
    ('- link "myTyped1x" [ref=e1]\n- searchbox [ref=e2]: Typed1', '- link [name hidden] [ref=e1]\n- searchbox [ref=e2]: [value hidden]'),
])
def test_a_repeat_is_hidden_wherever_it_stands(snapshot, expected):
    assert _hide(snapshot) == expected


@pytest.mark.parametrize("name, value", [
    ("two spaces", "two  spaces "),
    ("two spaces", "two\u00a0spaces"),
    ("wide é", "w\u200bide é"),
    ('a "quoted" one', 'a "quoted" one'),
    ("back\\slash", "back\\slash"),
    ("tab here", "tab\there"),
])
def test_a_repeat_is_found_through_spaces_quotes_and_backslashes(name, value):
    snapshot = f'- cell {json.dumps(name, ensure_ascii=False)} [ref=e1]\n  - textbox [ref=e2]: {value}'
    assert _hide(snapshot) == "- cell [name hidden] [ref=e1]\n  - textbox [ref=e2]: [value hidden]"


def test_a_value_is_compared_with_names_only():
    snapshot = ('- heading "Welcome" [level=1, ref=e1]\n- checkbox "Agree" [checked=true, ref=e2]\n'
                '- textbox "A" [ref=e3]: 1\n- textbox "B" [ref=e4]: true\n- textbox "C" [ref=e5]: e2\n- textbox "D" [ref=e6]: checkbox')
    assert _hide(snapshot) == (
        '- heading "Welcome" [level=1, ref=e1]\n- checkbox "Agree" [checked=true, ref=e2]\n'
        '- textbox "A" [ref=e3]: [value hidden]\n- textbox "B" [ref=e4]: [value hidden]\n'
        '- textbox "C" [ref=e5]: [value hidden]\n- textbox "D" [ref=e6]: [value hidden]')


def test_an_empty_or_blank_field_hides_no_name():
    snapshot = '- textbox "Email" [ref=e1]\n- textbox "Name" [ref=e2]:    \n  - StaticText "   "\n- button "Sign up now" [ref=e3]'
    assert _hide(snapshot) == '- textbox "Email" [ref=e1]\n- textbox "Name" [ref=e2]: [value hidden]\n- button "Sign up now" [ref=e3]'


@pytest.mark.parametrize("line", [
    'Typed1', '- button "Typed1 [ref=e1]', '- button Typed1 [ref=e1]', '- button "Go" [ref=e1] Typed1',
    '- button "bad \\x Typed1" [ref=e1]', 'button "Typed1" [ref=e1]',
])
def test_a_line_that_cannot_be_parsed_is_hidden_whole(line):
    assert _hide(f'- heading "Hi" [ref=e2]\n{line}\n- link "Help" [ref=e3]') == (
        '- heading "Hi" [ref=e2]\n- [line hidden]\n- link "Help" [ref=e3]')


@pytest.mark.parametrize("before", ["", '    - textbox "B" [ref=e8]: other\n      - StaticText "other"\n', "    - spinbutton [ref=e8]: 5\n", "- Date: 2031-04-05\n  - generic\n"],
                         ids=["alone", "after-a-deeper-field", "after-a-deeper-number", "in-a-date"])
@pytest.mark.parametrize("line", [
    'textbox "A" [ref=e1] newword: Typed1', "generic [ref=e1] editable newword [contenteditable]: Typed1", "form newword",
], ids=["field", "editable-area", "other"])
def test_the_text_beneath_a_line_that_cannot_be_parsed_is_dropped_and_its_repeats_hidden(before, line):
    hidden = _hide(f'- form\n{before}  - {line}\n    - StaticText "Typed1"\n    - textbox [ref=e2]: Typed2\n'
                               '      - StaticText "Typed2"\n    - generic wrong word\n      - StaticText "Typed3"\n'
                               '  - cell "Typed1" [ref=e3]\n  - cell "Typed2" [ref=e4]\n  - cell "Typed3" [ref=e5]\n  - link "Help" [ref=e6]')
    assert "Typed" not in hidden
    assert hidden.endswith('- textbox [ref=e2]: [value hidden]\n  - cell [name hidden] [ref=e3]\n  - cell [name hidden] [ref=e4]\n'
                           '  - cell [name hidden] [ref=e5]\n  - link "Help" [ref=e6]')


@pytest.mark.parametrize("line, expected", [
    ("- textbox [ref=e1]: Typed1", "- textbox [ref=e1]: [value hidden]"),
    ("- searchbox [ref=e1]: Typed1", "- searchbox [ref=e1]: [value hidden]"),
    ("- combobox \"Pick\" [expanded=false, ref=e1]: Typed1", "- combobox \"Pick\" [expanded=false, ref=e1]: [value hidden]"),
    ("- spinbutton [ref=e1]: 4711", "- spinbutton [ref=e1]: [value hidden]"),
    ("- slider \"Volume\" [ref=e1]: 37", "- slider \"Volume\" [ref=e1]: [value hidden]"),
    ("- Date: 2031-04-05", "- Date [value hidden]"),
    ("- InputTime \"At\": 13:47", "- InputTime \"At\" [value hidden]"),
    ("- DateTime: 2031-04-05T13:47", "- DateTime [value hidden]"),
    ("- ColorWell \"Colour\": #123abc", "- ColorWell \"Colour\" [value hidden]"),
    ("- progressbar: 3", "- progressbar [value hidden]"),
    ("- meter: 4", "- meter [value hidden]"),
    ("- generic [ref=e1] editable [contenteditable]: Typed1", "- generic [ref=e1] editable [contenteditable]: [value hidden]"),
    ("- generic [ref=e1] clickable [cursor:pointer, onclick, contenteditable]: Typed1",
     "- generic [ref=e1] clickable [cursor:pointer, onclick, contenteditable]: [value hidden]"),
])
def test_every_lines_value_is_hidden(line, expected):
    assert _hide(line) == expected


@pytest.mark.parametrize("field, name", [
    ("- textbox [ref=e2]: Typed1", "Typed1"),
    ("- searchbox [ref=e2]: Typed1", "Typed1"),
    ("- combobox [ref=e2]: Typed1", "Typed1"),
    ("- textbox \"x\" [ref=e2]\n  - StaticText \"Typed1\"", "Typed1"),
    ("- spinbutton [ref=e2]: 4711", "4711"),
    # A number field's line prints the number at a lower precision than the name, or written another way.
    ("- spinbutton [ref=e2]: 4111111020347392", "4111111111111111"),
    ("- spinbutton [ref=e2]: 19.989999771118164", "19.99"),
    ("- spinbutton [ref=e2]: 1000", "1e3"),
    ("- spinbutton [ref=e2]: 7", "007"),
    ("- slider [ref=e2]: 0.30000001192092896", "0.3"),
    # The character before the number isn't part of it.
    ("- spinbutton [ref=e2]: 123456792", "ID-123456789"),
    ("- spinbutton [ref=e2]: 19.989999771118164", "Total-19.99"),
    ("- spinbutton [ref=e2]: -19.989999771118164", "Total -19.99"),
    ("- spinbutton [ref=e2]: 19.989999771118164", "No.19.99"),
    ("- spinbutton [ref=e2]: 7.25", "Send 7,25 now, or 3.5"),
    ("- spinbutton [ref=e2]: 123456792", "Size1e123456789"),
    ("- generic [ref=e2] editable [contenteditable]: Typed1", "Typed1"),
    ("- generic [ref=e2] editable [contenteditable]\n  - paragraph\n    - StaticText \"Typed1\"", "Typed1"),
    ("- generic [ref=e2] focusable [tabindex]: One Typed1\n  - StaticText \"Typed1\"", "Typed1"),
    ("- textbox [ref=e2]: One\nTyped1", "Typed1"),
])
def test_what_each_kind_of_field_holds_is_hidden_in_other_names(field, name):
    assert _hide(f'- cell "{name}" [ref=e1]\n{field}').startswith("- cell [name hidden] [ref=e1]\n")


@pytest.mark.parametrize("line, name", [
    pytest.param("- spinbutton [ref=e2]: 1234.56005859375", "1234,56", id="german-and-french"),
    pytest.param("- spinbutton [ref=e2]: -19.989999771118164", "\u221219,99", id="swedish"),
    pytest.param("- spinbutton [ref=e2]: -1234.56005859375", "\u200e\u2212\u06f1\u06f2\u06f3\u06f4\u066b\u06f5\u06f6", id="persian"),
    pytest.param("- spinbutton [ref=e2]: 7.25", "Send 7,25 now", id="german-label"),
])
def test_a_number_written_as_real_chrome_writes_it_in_that_language_is_found_in_a_name(line, name):
    assert _hide(f'- cell "{name}" [ref=e1]\n  {line}').startswith("- cell [name hidden] [ref=e1]")


def test_a_slider_whose_value_is_more_than_a_number_hides_no_other_number():
    snapshot = '- slider [ref=e1]: 5 stars\n- button "5 items" [ref=e2]'
    assert _hide(snapshot) == '- slider [ref=e1]: [value hidden]\n- button "5 items" [ref=e2]'


def test_a_field_keeps_the_elements_inside_it_and_drops_the_rest():
    snapshot = ('- combobox "Size" [expanded=false, ref=e1]: Small\n  - MenuListPopup\n    - option "Small" [selected, ref=e2]\n'
                '    - option "Large" [ref=e3]\n- button "Send" [ref=e4]')
    assert _hide(snapshot) == (
        '- combobox "Size" [expanded=false, ref=e1]: [value hidden]\n    - option [name hidden] [selected, ref=e2]\n'
        '    - option "Large" [ref=e3]\n- button "Send" [ref=e4]')


def test_an_editable_area_keeps_the_elements_inside_it():
    snapshot = ('- generic [ref=e1] editable [contenteditable]: Dear Typed1\n  - StaticText "Dear "\n  - link "Typed1" [ref=e2]\n'
                '    - StaticText "Typed1"\n- button "Send" [ref=e3]')
    assert _hide(snapshot) == (
        '- generic [ref=e1] editable [contenteditable]: [value hidden]\n  - StaticText [name hidden]\n  - link [name hidden] [ref=e2]\n'
        '    - StaticText [name hidden]\n- button "Send" [ref=e3]')


_CODE_BOXES = '- cell "3 1 4 1 5 9" [ref=e1]\n' + "\n".join(
    f'  - textbox [ref=e{ref}]: {digit}\n    - StaticText "{digit}"' for ref, digit in enumerate("314159", 2))


@pytest.mark.parametrize("snapshot, refs", [
    (_CODE_BOXES, None), (re.sub(r"\n +- StaticText .*", "", _CODE_BOXES), _refs(_CODE_BOXES))], ids=["plain", "i"])
def test_a_cell_of_one_digit_code_boxes_shows_no_digit(snapshot, refs):
    assert _hide(snapshot, refs) == "- cell [name hidden] [ref=e1]\n" + "\n".join(
        f"  - textbox [ref=e{ref}]: [value hidden]" for ref in range(2, 8))


_ORDINARY_NAMES = '\n- button "Add address" [ref=e9]\n- button "Comments" [ref=e10]\n- button "Step 3 of 5" [ref=e11]'
_EMPTY_DATE = """\
- Date "Born"
  - generic
    - spinbutton "Month Born" [ref=e1]: 0
      - StaticText "mm"
    - StaticText "/"
    - spinbutton "Day Born" [ref=e2]: 0
      - StaticText "dd"
    - StaticText "/"
    - spinbutton "Year Born" [ref=e3]: 0
      - StaticText "yyyy"
  - button "Show date picker" [ref=e4]
- progressbar: 3
- meter: 5"""
_EMPTY_DATE_SHORT = """\
- spinbutton "Month Born" [ref=e1]: 0
- spinbutton "Day Born" [ref=e2]: 0
- spinbutton "Year Born" [ref=e3]: 0
- button "Show date picker" [ref=e4]"""


@pytest.mark.parametrize("snapshot, interactive", [(_EMPTY_DATE, False), (_EMPTY_DATE_SHORT, True)], ids=["plain", "i"])
def test_an_empty_date_and_a_progress_bar_hide_no_name(snapshot, interactive):
    snapshot += _ORDINARY_NAMES + '\n- button "10 items" [ref=e12]'
    hidden = _hide(snapshot, _refs(snapshot) if interactive else None)
    assert hidden.endswith(_ORDINARY_NAMES + '\n- button "10 items" [ref=e12]')
    for name in ("Month Born", "Day Born", "Year Born", "Show date picker"):
        assert f'"{name}"' in hidden


@pytest.mark.parametrize("role, value, parts", [
    ("Date", "2031-04-05", (("Month", "4", "04"), ("Day", "5", "05"), ("Year", "2031", "2031"))),
    ("InputTime", "13:47", (("Hours", "1", "01"), ("Minutes", "47", "47"), ("AM/PM", "2", "PM"))),
    ("DateTime", "2031-04", (("Month", "4", "April"), ("Year", "2031", "2031"))),
])
def test_no_part_of_a_filled_date_or_time_is_readable_and_other_names_stay(role, value, parts):
    lines = [f"- {role}: {value}", "  - generic"]
    for ref, (name, number, text) in enumerate(parts, 1):
        lines += [f'    - spinbutton "{name}" [ref=e{ref}]: {number}', f'      - StaticText "{text}"']
    hidden = _hide("\n".join([*lines, '- button "Level 4 of 2" [ref=e9]']))
    assert hidden == "\n".join([f"- {role} [value hidden]", "  - generic", *(
        f'    - spinbutton "{name}" [ref=e{ref}]: [value hidden]' for ref, (name, _, _) in enumerate(parts, 1)
    ), '- button "Level 4 of 2" [ref=e9]'])


def test_typed_lines_shaped_like_snapshot_lines_are_hidden():
    snapshot = ('- LayoutTableCell "- milk - button \\"Typed1\\" [ref=e1]"\n  - textbox [ref=e2]:   - milk\n- button "Typed1" [ref=e1]\n\n'
                '    - generic\n      - StaticText "  - milk"\n      - LineBreak "\\n"\n      - StaticText "- button \\"Typed1\\" [ref=e1]"\n'
                '- link "Help" [ref=e3]')
    refs = {"e2": {"role": "textbox", "name": ""}, "e3": {"role": "link", "name": "Help"}}
    assert _hide(snapshot, refs, interactive=False) == (
        '- LayoutTableCell [name hidden]\n  - textbox [ref=e2]: [value hidden]\n- link "Help" [ref=e3]')


# A rich-text area in a table cell, then controls in the same cell and the next row. The typed line with a link in it is
# split over three texts, so it stands whole in none of them.
_LINKED = """\
- table
  - row
    - cell "Note" [ref=e1]
      - generic [ref=e2] editable [contenteditable]: Codes
{typed}
        - StaticText "Codes"
        - LineBreak "\\n"
        - StaticText "{start}"
        - link "Typed1" [ref=e3]
        - StaticText "{end}"
      - button "Save note" [ref=e4]
  - row
    - cell "Copy {start}Typed1{end}" [ref=e5]
      - link "Help" [ref=e6]"""


@pytest.mark.parametrize("start, end", [("- buy ", " now"), ("- ", ""), ("  - ", ": Typed2"), ("- see ", " [ref=e9]")])
def test_a_typed_line_split_over_several_texts_is_hidden_and_the_controls_after_it_stay(start, end):
    typed = f"{start}Typed1{end}"
    refs = _refs(_LINKED.format(typed="", start=start, end=end))
    assert _hide(_LINKED.format(typed=typed, start=start, end=end), refs, interactive=False) == f"""\
- table
  - row
    - cell "Note" [ref=e1]
      - generic [ref=e2] editable [contenteditable]: [value hidden]
        - StaticText [name hidden]
        - LineBreak "\\n"
        - StaticText {"[name hidden]" if start.strip() else '""'}
        - link "Typed1" [ref=e3]
        - StaticText {"[name hidden]" if end.strip() else '""'}
      - button "Save note" [ref=e4]
  - row
    - cell [name hidden] [ref=e5]
      - link "Help" [ref=e6]"""


def test_a_typed_line_as_deep_as_the_first_line_beneath_its_editor_is_hidden():
    real = ('- generic [ref=e1] editable [contenteditable]: P{}\n  - StaticText "P\\n  - "\n  - link "Typed1" [ref=e2]\n'
            '  - StaticText "\\n- Typed2"\n- button "Copy - Typed2" [ref=e3]')
    hidden = _hide(real.format("\n  - Typed1\n- Typed2"), _refs(real), interactive=False)
    assert "Typed2" not in hidden and "- Typed1" not in hidden
    assert hidden.endswith("\n- button [name hidden] [ref=e3]")


def test_typed_lines_of_a_field_with_nothing_beneath_it_end_at_the_next_element():
    # The line without a ref between them can't be told from a typed one, so it isn't shown.
    real = '- textbox [ref=e1]: Codes{}\n- StaticText "Typed3"\n- form\n  - button "Send" [ref=e2]\n  - StaticText "Then this"\n- link "Typed3" [ref=e3]'
    assert _hide(real.format("\n- Typed1\n    - Typed2\n- buy Typed2 now"), _refs(real), interactive=False) == (
        '- textbox [ref=e1]: [value hidden]\n  - button "Send" [ref=e2]\n- link [name hidden] [ref=e3]')


@pytest.mark.parametrize("line", ['- textbox "Email" [ref=e1]', '- slider "Volume" [ref=e1]: 3', '- button "Photo" [ref=e1]: No file chosen', '- ColorWell "Colour" [ref=e1]: #123abc'])
def test_the_page_goes_on_right_after_a_value_that_takes_one_line(line):
    hidden = _hide(f'{line}\n- StaticText "Then this"\n- list\n  - listitem')
    assert hidden.endswith(']\n- StaticText "Then this"\n- list\n  - listitem')


# Two lines claim e2: the page's unnamed text box, and a typed one.
@pytest.mark.parametrize("line", ['- textbox "Typed2" [ref=e2]', "- textbox [ref=e2]: Typed2", "- textbox [Typed2, ref=e2]"])
@pytest.mark.parametrize("interactive", [False, True], ids=["plain", "i"])
def test_an_element_two_lines_claim_is_shown_with_only_its_role_and_ref(line, interactive):
    real = '- textbox [ref=e1]: Codes{}\n{}- textbox [ref=e2]: Typed3\n- button "Copy Typed2" [ref=e3]\n- button "Copy Typed3" [ref=e4]'
    snapshot = real.format(f"\n{line}", "" if interactive else f'  - StaticText "Codes\\n{json.dumps(line)[1:-1]}"\n')
    hidden = _hide(snapshot, _refs(real.format("", "")), interactive)
    assert hidden == "\n".join(["- textbox [ref=e1]: [value hidden]", "- textbox [ref=e2]", "- textbox [ref=e2]",
                                f'- button {"" if "[Typed2" in line else "[name hidden] "}'
                                + ('"Copy Typed2" ' if "[Typed2" in line else "") + "[ref=e3]", "- button [name hidden] [ref=e4]"])


@pytest.mark.parametrize("typed, line", [
    # The field holds a copy of its own line.
    ("- textbox [ref=e1]\n- Typed1", ""),
    # A copy of another field's line, deeper than the field that holds it.
    ("    - textbox [ref=e2]: Typed1", "  - textbox [ref=e2]\n"),
], ids=["own", "other"])
def test_a_value_that_copies_a_fields_line_still_ends_where_the_text_beneath_starts(typed, line):
    real = ('- generic [ref=e9] editable [contenteditable]: Codes{}\n  - paragraph\n    - StaticText "Codes"\n- textbox [ref=e2]'
            if line else '- textbox [ref=e1]: Codes{}\n  - StaticText "Codes"\n- StaticText "Then this"')
    hidden = _hide(real.format(f"\n{typed}"), _refs(real), interactive=False)
    assert "Typed1" not in hidden
    assert ("\n  - paragraph\n" if line else '\n- StaticText "Then this"') in hidden


# A rich-text area holds a copy of a line of the page. Its last line is split over three texts, as a link in it would.
@pytest.mark.parametrize("line", ['- button "Go" [ref=e1]', "- generic [ref=e2]", "- generic [ref=e2] editable [contenteditable]: Hi"],
                         ids=["another", "own", "own, whole"])
def test_the_text_beneath_an_area_that_holds_a_copy_of_a_line_is_hidden(line):
    real = ('- button "Go" [ref=e1]\n- generic [ref=e2] editable [contenteditable]: Hi{}\n  - StaticText "Hi"\n  - LineBreak "\\n"\n'
            '{}  - StaticText "meet "\n  - StaticText "Typed1"\n  - StaticText " at noon"\n- heading "Next" [ref=e3]\n- StaticText "Then this"')
    snapshot = real.format(f"\n{line}\nmeet Typed1 at noon", f'  - StaticText {json.dumps(line)}\n  - LineBreak "\\n"\n')
    hidden = _hide(snapshot, _refs(real.format("", "")), interactive=False)
    assert '- StaticText "' not in hidden.replace('- StaticText "Then this"', "")
    assert hidden.count("\n  - StaticText [name hidden]") == 5
    assert hidden.endswith('\n- heading "Next" [ref=e3]\n- StaticText "Then this"')


def test_a_typed_line_of_a_multi_line_button_is_hidden():
    snapshot = '- button [ref=e1]: Codes\n- Typed1{}\n- link "Help" [ref=e2]'
    refs = _refs(snapshot)
    assert _hide(snapshot.format('\n  - StaticText "Codes"\n  - StaticText "- Typed1"'), refs, interactive=False) == (
        '- button [ref=e1]: [value hidden]\n  - StaticText "Codes"\n  - StaticText [name hidden]\n- link "Help" [ref=e2]')
    assert _hide(snapshot.format(""), refs) == '- button [ref=e1]: [value hidden]\n- link "Help" [ref=e2]'


def test_a_line_whose_ref_is_not_listed_with_its_name_is_hidden():
    real = '- heading "Hi" [ref=e1]{}\n- link "Help" [ref=e2]'
    assert _hide(real.format('\n- link "Typed1" [ref=e2]\n- button "Typed1" [ref=e9]'), _refs(real), interactive=False) == (
        '- heading "Hi" [ref=e1]\n- [line hidden]\n- [line hidden]\n- link "Help" [ref=e2]')


def test_the_elements_beneath_a_line_that_cannot_be_read_stay():
    snapshot = '- cell "\\x Typed1" [ref=e1]\n  - StaticText "Typed1"\n  - button "Go" [ref=e2]\n  - cell "Typed1" [ref=e3]'
    assert _hide(snapshot) == '- [line hidden]\n  - button "Go" [ref=e2]\n  - cell [name hidden] [ref=e3]'


def test_a_filled_dates_parts_are_hidden_with_i_and_so_are_the_names_that_hold_them():
    snapshot = '- spinbutton "Day" [ref=e1]: 5\n- button "Step 3 of 5" [ref=e2]\n- button "Next" [ref=e3]'
    assert _hide(snapshot, _refs(snapshot)) == (
        '- spinbutton "Day" [ref=e1]: [value hidden]\n- button [name hidden] [ref=e2]\n- button "Next" [ref=e3]')


# A text area in a table cell, then two controls in the same cell, as `snapshot -i` prints them.
_NOTE_CELL = '- cell {cell} [ref=e1]\n  - textbox [ref=e2]: Codes{typed}\n  - button "Save note" [ref=e3]\n  - link "Help" [ref=e4]'


@pytest.mark.parametrize("line, left", [
    ("- Typed1", ""),
    ("- buy Typed1", ""),
    ("Typed1", ""),
    ("  - link \"Typed1\"", ""),
    ('- textbox "Typed1": Typed2', ""),
    # Each names a ref, but not with the role and name agent-browser lists for it.
    ('- button "Typed1" [ref=e3]', "- [line hidden]\n"),
    ('- heading "Help" [ref=e4]: Typed1', "- [line hidden]\n"),
    ('- button "Typed1" [ref=e99]', "- [line hidden]\n"),
])
def test_a_typed_line_is_hidden_with_i_whatever_it_looks_like_and_the_controls_after_it_stay(line, left):
    refs = _refs(_NOTE_CELL.format(cell='"Cell"', typed=""))
    refs["e1"]["name"] = name = f"Codes {line.strip()} Save note Help"
    snapshot = _NOTE_CELL.format(cell=json.dumps(name), typed=f"\n{line}")
    assert _hide(snapshot, refs) == (
        f'- cell [name hidden] [ref=e1]\n  - textbox [ref=e2]: [value hidden]\n{left}  - button "Save note" [ref=e3]\n  - link "Help" [ref=e4]')


def test_a_name_that_repeats_only_a_later_typed_line_is_hidden_with_i():
    real = '- textbox [ref=e1]: Codes{}\n- button "Copy - Typed1" [ref=e2]'
    assert _hide(real.format("\n- Typed1"), _refs(real)) == (
        "- textbox [ref=e1]: [value hidden]\n- button [name hidden] [ref=e2]")


def test_an_element_named_after_its_text_stays_with_i():
    # agent-browser prints the element's text as its name and lists the name as blank.
    snapshot = '- generic "Open \\"menu\\"" [ref=e1] clickable [cursor:pointer, onclick]\n- link [ref=e2]'
    refs = {"e1": {"role": "generic", "name": ""}, "e2": {"role": "link", "name": ""}}
    assert _hide(snapshot, refs) == snapshot


def test_an_element_whose_line_cannot_be_read_is_hidden_alone_with_i():
    snapshot = '- cell "\\x Typed1" [ref=e1]\n  - button "Go" [ref=e2]\n  - button "Typed1" [ref=e2] odd'
    refs = {"e1": {"role": "cell", "name": ""}, "e2": {"role": "button", "name": "Go"}}
    assert _hide(snapshot, refs) == '- [line hidden]\n  - button "Go" [ref=e2]\n- [line hidden]'


@pytest.mark.parametrize("interactive", [False, True], ids=["plain", "i"])
@pytest.mark.parametrize("refs", [None, [], "e1"])
def test_a_snapshot_without_its_list_of_elements_is_withheld(refs, interactive):
    stdout = json.dumps({"success": True, "data": {"snapshot": "- textbox [ref=e1]: Typed1", "refs": refs}})
    assert hidden_snapshot(CommandResult(0, stdout, ""), interactive=interactive) is None


@pytest.mark.parametrize("refs", [None, {}], ids=["plain", "i"])
@pytest.mark.parametrize("snapshot", ["(empty page)", "(no interactive elements)"])
def test_a_page_with_nothing_to_show_says_so(snapshot, refs):
    assert _hide(snapshot, refs) == snapshot


def test_neither_a_log_nor_an_error_carries_a_value(caplog):
    caplog.set_level(logging.DEBUG)
    for snapshot in (_LAYOUT_TABLE, _DATA_TABLE, _CHECKBOX, 'Typed1', '- button "\\x Typed1"', '- spinbutton [ref=e1]: 1e999'):
        for interactive in (False, True):
            stdout = json.dumps({"success": True, "data": {"snapshot": snapshot, "refs": _refs(snapshot)}})
            result = hidden_snapshot(CommandResult(0, stdout, "Typed1"), interactive=interactive)
            assert "Typed1" not in result.stdout + result.stderr
    assert "Typed1" not in caplog.text
