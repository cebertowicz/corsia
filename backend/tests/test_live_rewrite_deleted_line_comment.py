"""A whole-file rewrite that deletes a commented line leaves its comment 'text gone' where the line was.

The live document follows a comment through the diff of the rewrite. The diff must not keep a
character of the deleted line as a character of a neighbouring line, or the comment lands there.
"""
from time import perf_counter

import pytest

from doceditor import live_diff
from doceditor.comment_anchoring import resolve_threads
from doceditor.live_document import LiveDocument
from doceditor.live_text import apply_text, create, follow_spans, utf16_slice

HEAD = "# Plan\n\n- keep one\n"
TAIL = "- keep two\n"


def _comment(old: str, quote: str) -> dict:
    start = old.index(quote)
    end = start + len(quote)
    return {"id": "c", "parent_id": None, "review": False, "anchor_text": quote, "from_off": start, "to_off": end,
            "anchor_prefix": old[max(0, start - 32):start], "anchor_suffix": old[end:end + 32],
            "decision": None, "replacement": None}


def _after_rewrite(old: str, new: str, quote: str) -> dict:
    """The comment's state after a live write replaces ``old`` with ``new``, as the lane and the browser see it."""
    comment = _comment(old, quote)
    span = (comment["from_off"], comment["to_off"])
    doc = create(old)
    text = doc["text"]
    before = str(text)
    moved: list[tuple[int, int]] = []
    text.observe(lambda event: moved.append(follow_spans([span], before, event.delta, set())[0][0]))
    apply_text(doc, new)
    assert str(text) == new
    resolve_threads([comment], new, ranges={"c": moved[-1] if moved else span})
    return comment


def _gone_where_it_was(comment: dict, line_start: int) -> None:
    assert comment["orphaned"] is True
    assert comment["from_off"] == comment["to_off"] == line_start


def test_the_next_line_starting_with_the_same_words_does_not_take_the_comment():
    old = HEAD + "- deploy queue merge\n- deploy docs test\n" + TAIL
    new = HEAD + "- deploy docs test\n" + TAIL
    _gone_where_it_was(_after_rewrite(old, new, "deploy queue merge"), len(HEAD))


def test_a_word_the_next_line_shares_in_the_same_column_does_not_take_the_comment():
    old = HEAD + "- deploy queue merge\n- deploy docs test\n" + TAIL
    new = HEAD + "- deploy docs test\n" + TAIL
    comment = _after_rewrite(old, new, "deploy")
    next_word = new.index("deploy", len(HEAD))
    assert (comment["from_off"], comment["to_off"]) != (next_word, next_word + len("deploy"))
    _gone_where_it_was(comment, len(HEAD))


def test_a_deleted_line_beside_an_edited_one_does_not_leave_its_letters_in_the_edited_line():
    old = HEAD + "- audit test index cache\n- audit build docs deploy\n" + TAIL
    new = HEAD + "- audit review docs deploy\n" + TAIL
    _gone_where_it_was(_after_rewrite(old, new, "audit test index cache"), len(HEAD))


def test_a_comment_on_the_edited_line_stays_on_it_when_the_line_before_is_deleted():
    old = HEAD + "- audit test index cache\n- audit build docs deploy\n" + TAIL
    new = HEAD + "- audit build docs deploy now\n" + TAIL
    comment = _after_rewrite(old, new, "audit build docs deploy")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "audit build docs deploy"


def test_an_edit_inside_the_commented_line_keeps_the_comment_on_its_words():
    old = HEAD + "- first part of a sentence here\n" + TAIL
    new = HEAD + "- first part of a longer sentence here\n" + TAIL
    comment = _after_rewrite(old, new, "sentence here")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "sentence here"


def _list(prefix: str, count: int, tag: str) -> str:
    return "".join(f"- {prefix} {number} {tag}\n" for number in range(count))


def _dev_changes(old: str, new: str) -> list[tuple[int, int, str]]:
    """What the diff was before line pairing: the character diff of each changed block of lines."""
    prefix, old_end, new_end = live_diff._trim(old, new)
    before = old[prefix:old_end].splitlines(keepends=True)
    after = new[prefix:new_end].splitlines(keepends=True)
    old_edges, new_edges = live_diff._edges(before), live_diff._edges(after)
    result, cursor, byte_cursor = [], 0, 0
    for tag, first, last, new_first, new_last in live_diff._line_opcodes(before, after):
        if tag == "equal":
            continue
        start, end = prefix + old_edges[first], prefix + old_edges[last]
        replacement = new[prefix + new_edges[new_first]:prefix + new_edges[new_last]]
        for first, last, inserted in live_diff._character_changes(old[start:end], replacement, start):
            byte_cursor += len(old[cursor:first].encode("utf-8"))
            end_byte = byte_cursor + len(old[first:last].encode("utf-8"))
            result.append((byte_cursor, end_byte, inserted))
            cursor, byte_cursor = last, end_byte
    return result


def _never_paired(monkeypatch) -> list[int]:
    """Count the line comparisons pairing makes; a test that expects none asserts the list is empty."""
    calls: list[int] = []
    real = live_diff._alike

    def counted(left: str, right: str) -> float:
        calls.append(1)
        return real(left, right)
    monkeypatch.setattr(live_diff, "_alike", counted)
    return calls


def test_a_large_rewritten_block_is_not_paired_and_is_diffed_as_it_was_before_pairing(monkeypatch):
    """Pairing is one comparison per line pair, so a block past the bound must not be paired at all."""
    calls = _never_paired(monkeypatch)
    rows = 100  # 10,000 line pairs, but short lines: only the line-pair bound stops the pairing
    old = "".join(f"{number % 10}\n" for number in range(rows))
    new = "".join(f"{(number * 7 + 3) % 10}x\n" for number in range(rows))
    assert rows * rows > live_diff.MAX_LINE_PAIRS
    assert len(old) < live_diff.MAX_CHARACTER_BLOCK and len(new) < live_diff.MAX_CHARACTER_BLOCK
    assert live_diff.text_changes(old, new) == _dev_changes(old, new)
    assert calls == []


def test_a_block_just_inside_the_bound_is_still_paired(monkeypatch):
    side = int(live_diff.MAX_LINE_PAIRS ** .5)
    old, new = _list("audit", side, "a"), _list("audit", side, "b")
    calls = _never_paired(monkeypatch)
    changes = live_diff.text_changes(old, new)
    assert calls and len(changes) == side  # one letter per line, not one replaced block


def test_a_few_long_lines_past_the_work_bound_are_not_paired_and_are_diffed_as_before_pairing(monkeypatch):
    """Three lines a side is nine line pairs and under the character cap: only the work bound stops the pairing."""
    calls = _never_paired(monkeypatch)
    old = "".join(f"{'ab ' * 130}{number}\n" for number in range(3))
    new = "".join(f"{'ba ' * 130}{number}\n" for number in range(3))
    assert len(old.splitlines()) ** 2 <= live_diff.MAX_LINE_PAIRS
    assert len(old) < live_diff.MAX_CHARACTER_BLOCK and len(new) < live_diff.MAX_CHARACTER_BLOCK
    assert live_diff._pair_work(old.splitlines(True), new.splitlines(True)) > live_diff.MAX_PAIR_WORK
    assert live_diff.text_changes(old, new) == _dev_changes(old, new)
    assert calls == []


def test_a_long_edited_item_beside_many_inserted_lines_keeps_the_words_as_it_did_before_pairing(monkeypatch):
    """One edited line next to more inserted lines than the bound allows still keeps its later words."""
    calls = _never_paired(monkeypatch)
    item = " ".join(f"word{number}" for number in range(35))
    inserted = "".join(f"- inserted item {number} with some padding text here\n" for number in range(live_diff.MAX_LINE_PAIRS + 6))
    old = HEAD + "- " + item + "\n" + TAIL
    new = HEAD + "- " + item.replace("word2 ", "wordX ", 1) + "\n" + inserted + TAIL
    assert len(inserted.splitlines()) > live_diff.MAX_LINE_PAIRS
    assert live_diff.text_changes(old, new) == _dev_changes(old, new)
    assert calls == []
    comment = _after_rewrite(old, new, "word20 word21 word22")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "word20 word21 word22"


PARAGRAPH = " ".join(f"word{number} common" if number % 7 == 0 else f"word{number}" for number in range(90))


def test_a_one_word_edit_in_a_long_paragraph_keeps_a_comment_on_its_words():
    """One line replaced by one line is never replaced whole by the pairing bounds (dev kept these comments)."""
    old = HEAD + PARAGRAPH + "\n" + TAIL
    new = HEAD + PARAGRAPH.replace("common", "usual", 1) + "\n" + TAIL
    assert len(PARAGRAPH) > 400
    comment = _after_rewrite(old, new, "word40 word41 word42")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "word40 word41 word42"


def test_a_long_line_split_in_two_keeps_a_comment_on_the_words_that_moved_to_the_second_line():
    words = PARAGRAPH.split()
    half = len(words) // 2
    first, second = " ".join(words[:half]), " ".join(words[half:])
    old = HEAD + f"{first} {second}\n" + TAIL
    new = HEAD + f"{first}\n{second}\n" + TAIL
    quote = " ".join(words[half + 3:half + 8])
    assert old.count(quote) == 1 and 180 < len(first) and len(old) > 360
    comment = _after_rewrite(old, new, quote)
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == quote


PARTIAL_OLD = HEAD + "- deploy queue merge soon\n- other thing here\n" + TAIL


def test_a_few_words_that_survive_in_a_line_rewritten_to_under_half_alike_are_text_gone_live():
    new = HEAD + "the queue drains nightly\n- different words entirely\n" + TAIL
    live = _after_rewrite(PARTIAL_OLD, new, "queue")
    _gone_where_it_was(live, len(HEAD))
    rest = _comment(PARTIAL_OLD, "queue")
    resolve_threads([rest], new)
    assert rest["orphaned"] is True  # reopened from disk the words are not at their old place either


@pytest.mark.asyncio
async def test_a_real_live_document_leaves_the_next_lines_word_alone(tmp_path):
    old = HEAD + "- deploy queue merge\n- deploy docs test\n" + TAIL
    new = HEAD + "- deploy docs test\n" + TAIL
    path = tmp_path / "doc.md"
    path.write_text(old)
    live = await LiveDocument.open(path, tmp_path / "state")
    try:
        comment = _comment(old, "deploy")
        live.track_range("c", comment["from_off"], comment["to_off"])
        apply_text(live.doc, new)
        assert live.text == new
        assert live.ranges["c"] == (len(HEAD), len(HEAD))
    finally:
        live.close()


def test_a_line_split_in_two_keeps_a_comment_on_the_words_that_moved_to_the_second_line():
    old = HEAD + "foo bar baz qux\n" + TAIL
    new = HEAD + "foo bar\nbaz qux\n" + TAIL
    comment = _after_rewrite(old, new, "baz qux")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "baz qux"


def test_three_lines_joined_into_one_keep_a_comment_on_the_middle_line():
    old = HEAD + "a1 x\nb2 y\nc3 z\n" + TAIL
    new = HEAD + "a1 x b2 y c3 z\n" + TAIL
    comment = _after_rewrite(old, new, "b2 y")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "b2 y"


def test_a_paragraph_reflowed_to_other_line_breaks_keeps_a_comment_on_a_word_in_it():
    old = HEAD + "one two three\nfour five six\nseven eight nine\n" + TAIL
    new = HEAD + "one two three four\nfive six seven\neight nine\n" + TAIL
    comment = _after_rewrite(old, new, "five six")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "five six"


def _applied(old: str, changes: list[tuple[int, int, str]]) -> str:
    units = old.encode()
    for first, last, inserted in reversed(changes):
        units = units[:first] + inserted.encode() + units[last:]
    return units.decode()


def test_lines_added_or_removed_whole_are_one_change_each_not_one_per_line():
    """A pure insert or delete of N lines sends one operation, as the block diff did, whatever N is."""
    lines = "".join(f"- item {number} with some padding text here\n" for number in range(5000))
    for old, new in ((HEAD + TAIL, HEAD + lines + TAIL), (HEAD + lines + TAIL, HEAD + TAIL)):
        changes = live_diff.text_changes(old, new)
        assert len(changes) == 1 and len(_dev_changes(old, new)) == 1
        assert _applied(old, changes) == new


def test_a_run_of_unpaired_lines_beside_an_edited_one_is_one_change_per_run():
    old = HEAD + "- audit build docs deploy\n" + TAIL
    inserted = "".join(f"- zz{number} qq{number}\n" for number in range(5))
    new = HEAD + "- audit build docs deploy now\n" + inserted + TAIL
    changes = live_diff.text_changes(old, new)
    assert len(changes) == 2 and changes[1][2] == inserted


@pytest.mark.parametrize("count", [1, 2, 7, 64, 65, 400])
def test_a_pure_insert_or_delete_of_whole_lines_matches_the_diff_without_pairing(count):
    lines = "".join(f"- item {number} with some padding text here\n" for number in range(count))
    for old, new in ((HEAD + TAIL, HEAD + lines + TAIL), (HEAD + lines + TAIL, HEAD + TAIL)):
        changes = live_diff.text_changes(old, new)
        assert _applied(old, changes) == new
        assert len(changes) == len(_dev_changes(old, new)) == 1


def test_a_pure_insert_or_delete_of_whole_lines_is_never_paired(monkeypatch):
    def paired(before, after):
        raise AssertionError("a block with one empty side has nothing to pair")
    monkeypatch.setattr(live_diff, "_pair_lines", paired)
    lines = "".join(f"- item {number}\n" for number in range(100))
    for old, new in ((HEAD + TAIL, HEAD + lines + TAIL), (HEAD + lines + TAIL, HEAD + TAIL)):
        assert _applied(old, live_diff.text_changes(old, new)) == new


def test_a_pure_insert_or_delete_of_fifty_thousand_lines_costs_linear_time():
    """Joining the run's lines one at a time copied the text collected so far: seconds at this size, and 45 s at 200,000 lines."""
    lines = "".join(f"- item {number} with some padding text here\n" for number in range(50_000))
    for old, new in ((HEAD + TAIL, HEAD + lines + TAIL), (HEAD + lines + TAIL, HEAD + TAIL)):
        started = perf_counter()
        changes = live_diff.text_changes(old, new)
        assert perf_counter() - started < 0.5  # linear takes about 10 ms; the per-line join took about 3 s
        assert len(changes) == 1 and _applied(old, changes) == new


def test_one_line_rewritten_to_an_unrelated_line_keeps_none_of_its_letters():
    """One line for one line used to be paired without the alike test, so letters the two lines happen to share survived."""
    old = HEAD + "- quartz maple ridge falcon\n" + TAIL
    new = HEAD + "- lantern brook sparrow ember\n" + TAIL
    assert live_diff._alike("- quartz maple ridge falcon\n", "- lantern brook sparrow ember\n") == 0
    changes = live_diff.text_changes(old, new)
    assert _applied(old, changes) == new
    # The old line goes whole and the new one comes in whole: no stretch of it is a survivor of the old one.
    assert changes == [(len(HEAD), len(HEAD) + len("- quartz maple ridge falcon\n"), ""),
                       (len(HEAD) + len("- quartz maple ridge falcon\n"), len(HEAD) + len("- quartz maple ridge falcon\n"), "- lantern brook sparrow ember\n")]
    _gone_where_it_was(_after_rewrite(old, new, "ridge falcon"), len(HEAD))


def test_one_line_rewritten_to_an_unrelated_line_is_one_delete_then_one_insert():
    unrelated = "- lantern brook sparrow ember\n"
    one = live_diff.text_changes(HEAD + "- quartz maple ridge falcon\n" + TAIL, HEAD + unrelated + TAIL)
    assert len(one) == 2 and one[0][2] == "" and one[1][2] == unrelated


def test_a_typo_fix_in_one_line_stays_paired_and_keeps_the_comment_on_its_words():
    old = HEAD + "- the marker was lefft beside the gate\n" + TAIL
    new = HEAD + "- the marker was left beside the gate\n" + TAIL
    changes = live_diff.text_changes(old, new)
    assert len(changes) == 1 and changes[0][2] == ""  # one letter out, the rest of the line untouched
    comment = _after_rewrite(old, new, "beside the gate")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "beside the gate"


def test_a_line_half_changed_but_still_more_than_half_alike_stays_paired():
    old = HEAD + "- red green blue yellow orange purple\n" + TAIL
    new = HEAD + "- red green blue yellow brown black\n" + TAIL
    assert live_diff._alike("- red green blue yellow orange purple\n", "- red green blue yellow brown black\n") > 0
    comment = _after_rewrite(old, new, "red green")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "red green"


def test_a_line_past_the_character_cap_is_not_compared_for_likeness(monkeypatch):
    """A line this long is replaced as a block anyway; the quadratic likeness test must not run on it (#2887's bound)."""
    def compared(left, right):
        raise AssertionError("a line past the character cap is paired without the likeness test")
    monkeypatch.setattr(live_diff, "_alike", compared)
    old = HEAD + ("x" * (live_diff.MAX_CHARACTER_BLOCK + 10)) + "\n" + TAIL
    new = HEAD + ("y" * (live_diff.MAX_CHARACTER_BLOCK + 10)) + "\n" + TAIL
    assert _applied(old, live_diff.text_changes(old, new)) == new


def test_a_long_single_line_edited_in_one_word_is_still_paired():
    old = HEAD + PARAGRAPH + "\n" + TAIL
    new = HEAD + PARAGRAPH.replace("common", "usual", 1) + "\n" + TAIL
    changes = live_diff.text_changes(old, new)
    assert len(changes) == 1 and _applied(old, changes) == new


def test_a_short_line_inside_a_longer_word_is_not_kept():
    """'a' is inside 'the cat sat' only as a letter of other words, so it is not the old line carried inside the new one."""
    assert not live_diff._keeps_text("a\n", "the cat sat\n")
    assert live_diff._pair_lines(["a\n"], ["the cat sat\n"]) == [("a\n", None), (None, "the cat sat\n")]


def test_a_short_line_is_kept_only_at_word_edges():
    assert live_diff._keeps_text("a b\n", "PREFIX \U0001f680 a b!\n")
    assert live_diff._keeps_text("cat\n", "the cat sat\n")
    assert not live_diff._keeps_text("cat\n", "the concatenation\n")
    assert not live_diff._keeps_text("cat\n", "the cats\n")
    assert live_diff._keeps_text("- cat\n", "x- cat y\n")  # a non-word edge needs no boundary
    assert not live_diff._keeps_text("\n", "anything\n") and not live_diff._keeps_text("  \n", "any  thing\n")


def test_containment_is_a_substring_never_a_subsequence():
    """'cat' is a subsequence of this line (c-a-t scattered through other words), but not inside it."""
    new = "counts the green tips a pine row gets when the soil is still damp\n"
    assert not live_diff._keeps_text("cat\n", new)
    old = HEAD + "cat\n" + TAIL
    changes = live_diff.text_changes(old, HEAD + new + TAIL)
    assert _applied(old, changes) == HEAD + new + TAIL
    _gone_where_it_was(_after_rewrite(old, HEAD + new + TAIL, "cat"), len(HEAD))


def test_a_short_line_inside_a_new_line_over_two_hundred_characters_keeps_a_comment_on_exactly_its_own_characters():
    """The character diff runs SequenceMatcher with its default junk heuristic, which drops common letters of a line this long."""
    filler = "the pine rows stand in the dry soil and the green tips wait on the ridge until the damp comes in again "
    old = HEAD + "kiln fire\n" + TAIL
    new = HEAD + filler + "kiln fire" + " and the soil stays still" + filler + "\n" + TAIL
    assert len(new.split("\n")[3]) > 200
    comment = _after_rewrite(old, new, "kiln fire")
    assert comment["orphaned"] is False
    assert new[comment["from_off"]:comment["to_off"]] == "kiln fire"
    assert comment["from_off"] == new.index("kiln fire")


def _kept_where_it_was(old: str, new: str, quote: str) -> str:
    """The text the comment holds after the rewrite; it must not be orphaned."""
    comment = _after_rewrite(old, new, quote)
    assert comment["orphaned"] is False, comment
    return new[comment["from_off"]:comment["to_off"]]


def test_words_typed_inside_and_around_a_short_line_keep_a_comment_on_its_own_word():
    """A short line typed into on both sides within one write is still that line: its word is kept, not the line rewritten."""
    old = HEAD + "- milk\n" + TAIL
    new = HEAD + "- oat milk, eggs, bread\n" + TAIL
    changes = live_diff.text_changes(old, new)
    assert _applied(old, changes) == new
    assert all(first == last for first, last, _ in changes), "only insertions: nothing of the line is deleted"
    assert _kept_where_it_was(old, new, "milk") == "milk"


def test_a_short_line_inside_a_line_over_two_hundred_characters_with_a_junk_letter_keeps_its_own_characters():
    """The matcher's junk heuristic anchored the old line's only rare letter on the 'g' of 'big' earlier in the new line."""
    words = "the a to of and on in at it was we he she men tan hat mat red cat sat pond calm farm barn near path soon then fire sleep rest lamp".split()
    filler = " ".join(words[(index * 7) % len(words)] for index in range(60))
    old = HEAD + "dog ran\n" + TAIL
    new = HEAD + "the big " + filler + " dog ran soon then the fire\n" + TAIL
    assert len(new) - len(HEAD) - len(TAIL) > 200
    changes = live_diff.text_changes(old, new)
    assert _applied(old, changes) == new
    assert all(first == last for first, last, _ in changes), "only insertions: 'dog ran' is carried whole"
    assert _kept_where_it_was(old, new, "dog ran") == "dog ran"


def test_a_line_whose_words_survive_in_order_with_other_text_between_them_is_kept():
    old = HEAD + "zq xv\n" + TAIL
    new = HEAD + "PREFIX zq \U0001f680 and other words xv!\n" + TAIL
    assert _applied(old, live_diff.text_changes(old, new)) == new
    for quote in ("zq", "xv"):
        comment = _after_rewrite(old, new, quote)
        assert comment["orphaned"] is False
        # Offsets are UTF-16 units; the rocket is two.
        assert utf16_slice(new, comment["from_off"], comment["to_off"]) == quote


def test_an_unrelated_line_that_holds_the_old_words_in_order_takes_the_comment_over_the_words_between():
    """The class of line the words-in-order test newly pairs, pinned so it is intended.

    The old line's words are all there, in order, each a whole word, so the line is carried and the comment keeps
    its words; text that now sits between them is inside the comment's span, as text typed inside a comment is.
    Words that are not all there, or only inside other words, pair nothing (see the cases above).
    """
    old = HEAD + "- the cat\n" + TAIL
    new = HEAD + "- we saw the big dog and the black cat nap\n" + TAIL
    assert _applied(old, live_diff.text_changes(old, new)) == new
    assert _kept_where_it_was(old, new, "the cat") == "the black cat"
    missing = HEAD + "- we saw the big dog and a cow nap\n" + TAIL
    _gone_where_it_was(_after_rewrite(old, missing, "the cat"), len(HEAD))


def test_earlier_copies_of_the_old_words_are_not_pulled_into_the_comment():
    """The words are taken where they sit closest together, so an earlier 'the' does not stretch the comment.

    Reported on the review of 3392d9251: the first 'the' was taken, and the comment covered 'the big dog and the cat'.
    """
    old = HEAD + "- the cat\n" + TAIL
    new = HEAD + "- we saw the big dog and the cat nap\n" + TAIL
    assert _applied(old, live_diff.text_changes(old, new)) == new
    assert _kept_where_it_was(old, new, "the cat") == "the cat"
    assert live_diff._kept_runs("a b c\n", "a x a b y b c\n") == [(0, 1, 4), (2, 3, 10), (4, 5, 12)]


def test_a_pair_kept_by_its_words_is_never_handed_to_the_matcher(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("a kept pair's changes are read from its words' positions")
    monkeypatch.setattr(live_diff, "SequenceMatcher", refused)
    old = HEAD + "- milk\n" + TAIL
    new = HEAD + "- oat milk, eggs, bread\n" + TAIL
    assert _applied(old, live_diff.text_changes(old, new)) == new


def test_the_words_of_a_long_line_are_found_in_one_forward_scan():
    """Hundreds of words, each present in a new line twice the size: the whole answer is a few milliseconds."""
    old = " ".join(f"w{number}" for number in range(300)) + "\n"
    new = " ".join(f"x{number} w{number}" for number in range(300)) + "\n"
    assert len(old) < live_diff.MAX_CHARACTER_BLOCK and len(new) < live_diff.MAX_CHARACTER_BLOCK
    started = perf_counter()
    changes = live_diff.text_changes(old, new)
    assert perf_counter() - started < 1
    assert _applied(old, changes) == new
