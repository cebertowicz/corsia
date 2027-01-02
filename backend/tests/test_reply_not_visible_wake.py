"""A Turn that ends with nothing the person can see in Focus nudges once; the nudged Turn's words show.

The nudge is queued in the terminal write, once per person message, only for a
completed Turn with Focus on. At the nudged Turn's end its last words become the
reply unless they are exactly NO_REPLY; a nudged Turn that leaves no words of its
own (it errored, or was stopped) shows the words it was woken about. A Stop
records no Turn end, and a Turn the person stopped never earns a nudge later.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from automation.plan_liveness_terminal import on_thread_turn_complete
from automation.turn_end_effects import record_turn_end
from infra.reply_not_visible_text import comment_nudge_text, nudge_text
from infra.reply_not_visible_wake import EVENT

pytestmark = pytest.mark.focus_nudge

_THREAD = "nudge-thread"
_AT = "2026-11-03T06:19:00+00:00"


def _nudges(db) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT id,content,metadata,delivery_state FROM messages WHERE thread_id=? AND role='system' "
        "AND json_extract(metadata,'$.event_type')=?", (_THREAD, EVENT))]


def _for_user(db, message_id: str) -> bool:
    row = db.execute("SELECT metadata FROM messages WHERE id=?", (message_id,)).fetchone()
    return json.loads(row["metadata"] or "{}").get("for_user") is True


@pytest.fixture
def db(isolated_db):
    from infra.database import get_db

    connection = get_db()
    connection.execute(
        "INSERT INTO threads (id,user_id,model,created_at,updated_at) VALUES (?,?,?,?,?)",
        (_THREAD, "user-1", "oMLX/qwen", "t0", "t0"),
    )
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()


def _take_in(db, turn="t1", message="m1", **metadata) -> None:
    from infra.input_writes import begin_batch_write, settle_batch_write
    from infra.thread_driver import admit_input

    admission = admit_input(
        _THREAD, role="user", content="Say hi in two words", intent="apply_now",
        message_id=message, turn_id=turn, boot_epoch="boot-1", admitted_at=_AT,
        metadata=metadata or None, db=db,
    )
    begin_batch_write(admission.batch, attempt_id=f"w-{turn}", started_at=_AT, db=db)
    settle_batch_write(f"w-{turn}", outcome="accepted", db=db)
    db.commit()


def _say(db, text: str, turn="t1", **metadata) -> str:
    from infra.queries import insert_message

    message_id = insert_message(_THREAD, "assistant", text, {"turn_id": turn, **metadata}, db=db)
    db.commit()
    return message_id


def _take_nudge(db, turn: str) -> None:
    (nudge,) = _nudges(db)
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
        "VALUES (?,?,0,'oMLX/qwen','running',?,'boot-1')",
        (turn, _THREAD, _AT),
    )
    # As a claim's write settles it (``infra.input_sequencing``): delivered at the next seq.
    (seq,) = db.execute("SELECT next_message_seq FROM threads WHERE id=?", (_THREAD,)).fetchone()
    db.execute(
        "UPDATE messages SET active_turn_id=?,delivery_state='delivered',seq=? WHERE id=?",
        (turn, seq, nudge["id"]),
    )
    db.execute("UPDATE threads SET next_message_seq=? WHERE id=?", (seq + 1, _THREAD))
    db.commit()


async def _end(db, turn="t1", *, outcome="completed", error=None, successor=None, **more):
    from infra.thread_driver import finish_turn

    finish_turn(turn, outcome=outcome, ended_at=_AT, successor_turn_id=successor,
                boot_epoch="boot-1", error=error, db=db)
    db.commit()
    return await record_turn_end(
        on_thread_turn_complete, _THREAD, outcome=outcome, error=error, turn_id=turn, **more,
    )


def test_the_text_is_the_approved_wording() -> None:
    assert nudge_text("1:19", "Hi! Just checking in") == (
        'No reply is visible to the user after their 1:19 message. Your last words, which they '
        'did not see: "Hi! Just checking in" If you intended to send a visible response, please '
        "use post_update now. If no reply to their last message was necessary or expected, DO NOT "
        "SEND AN UPDATE. Instead, answer with exactly NO_REPLY and nothing else."
    )
    assert nudge_text("1:19", None) == (
        "No reply is visible to the user after their 1:19 message. If you intended to send a "
        "visible response, please use post_update now. If no reply to their last message was "
        "necessary or expected, DO NOT SEND AN UPDATE. Instead, answer with exactly NO_REPLY "
        "and nothing else."
    )


def test_a_long_hidden_reply_is_quoted_by_its_opening_only() -> None:
    from infra.reply_not_visible_text import QUOTE_LIMIT as _QUOTE_LIMIT
    from infra.reply_not_visible_text import first_run_nudge_text as _first_run_nudge_text

    reply = "Here is the plan.\n\n" + " ".join(f"step{n} done" for n in range(400))
    expected = ' Your last words, which they did not see, began: "Here is the plan. step0 done'
    for text in (nudge_text("1:19", reply), _first_run_nudge_text(reply)):
        quote = text.split("began: \"", 1)[1].split("…\"", 1)[0]
        assert expected in text
        assert len(quote) <= _QUOTE_LIMIT
        assert reply.replace("\n\n", " ").startswith(quote + " ")  # cut at a word
        assert "step399" not in text
        assert text.endswith("answer with exactly NO_REPLY and nothing else.")
    # A reply long only through its spacing is quoted whole, on one line.
    spaced = "Done." + " " * _QUOTE_LIMIT + "Merged."
    assert nudge_text("1:19", spaced).count('see: "Done. Merged."') == 1
    # One unbroken word is cut at the limit.
    word = "x" * (_QUOTE_LIMIT * 2)
    assert f'began: "{"x" * _QUOTE_LIMIT}…"' in nudge_text("1:19", word)


def test_a_short_word_before_a_long_run_keeps_at_least_half_the_limit() -> None:
    from infra.reply_not_visible_text import QUOTE_LIMIT as _QUOTE_LIMIT

    # A short word then an unbroken run: cutting at the last space would keep
    # almost nothing, so the cut falls back to the limit.
    reply = "See " + "https://corsia.ai/" + "a" * 300
    text = nudge_text("1:19", reply)
    quote = text.split("began: \"", 1)[1].split("…\"", 1)[0]
    assert quote == ("See " + "https://corsia.ai/" + "a" * 300)[: _QUOTE_LIMIT]
    assert len(quote) >= _QUOTE_LIMIT // 2

    # Same when the long run has no spaces at all, as in Chinese prose.
    reply = "Summary " + "中文报告内容" * 80
    text = nudge_text("1:19", reply)
    quote = text.split("began: \"", 1)[1].split("…\"", 1)[0]
    assert quote == ("Summary " + "中文报告内容" * 80)[: _QUOTE_LIMIT]
    assert len(quote) >= _QUOTE_LIMIT // 2


def test_the_comment_wake_names_the_comments_and_asks_for_a_tagged_update() -> None:
    assert comment_nudge_text(["c4.1"]) == (
        "Your answer to the comment [c4.1] is not in its thread. Send it with post_update, "
        "starting with [c4.1] and then your answer."
    )
    assert comment_nudge_text(["c4.1", "c4.2"]) == (
        "Your answers to the comments [c4.1] [c4.2] are not in their threads. Send them with "
        "post_update, each starting with its own tag ([c4.1] first, then a blank line and [c4.2])."
    )
    assert comment_nudge_text(["c4.1", "c4.2", "c4.3"]).endswith(
        "each starting with its own tag ([c4.1] first, then a blank line and [c4.2], and so on)."
    )


@pytest.mark.asyncio
async def test_a_turn_that_ends_with_only_hidden_words_queues_one_nudge(db, monkeypatch) -> None:
    import infra.reply_not_visible_wake as wake

    monkeypatch.setattr(wake, "_clock", lambda created_at: "1:19")
    _take_in(db)
    _say(db, "Hi! Just checking in")

    effects = await _end(db)

    (nudge,) = _nudges(db)
    assert nudge["content"] == f"[EVENT: {EVENT}]\nSummary: " + nudge_text("1:19", "Hi! Just checking in")
    assert json.loads(nudge["metadata"])["person_message_id"] == "m1"
    assert effects.drives.count(_THREAD) == 1


def test_the_clock_is_twelve_hour_with_no_am_pm_on_the_host_zone(monkeypatch) -> None:
    import time

    from infra.reply_not_visible_wake import _clock

    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        assert _clock("2026-11-03T06:19:00+00:00") == "10:19"
        assert _clock("2026-11-03T08:05:00Z") == "12:05"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


@pytest.mark.asyncio
async def test_a_turn_with_no_text_at_all_nudges_without_the_quote(db) -> None:
    _take_in(db)

    await _end(db)

    (nudge,) = _nudges(db)
    assert "Your last words" not in nudge["content"]


@pytest.mark.asyncio
async def test_a_sent_reply_queues_nothing(db) -> None:
    _take_in(db)
    _say(db, "Hi there", for_user=True)

    effects = await _end(db)

    assert _nudges(db) == []
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_focus_off_queues_nothing(db) -> None:
    from infra.settings import set_setting

    set_setting("features", {"focus_mode": False}, db=db)
    db.commit()
    _take_in(db)
    _say(db, "Hi")

    await _end(db)

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_an_error_queues_no_nudge(db) -> None:
    _take_in(db)
    _say(db, "Hi")

    await _end(db, outcome="error", error="provider exploded")

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_a_message_from_an_agent_queues_nothing(db) -> None:
    _take_in(db, sender_kind="agent", from_thread="other")
    _say(db, "Noted")

    await _end(db)

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_a_later_turn_does_not_nudge_the_same_message_again(db) -> None:
    _take_in(db)
    _say(db, "Hi")
    await _end(db)
    _take_nudge(db, "t2")  # It says nothing, so a repeat nudge would carry the same words.

    effects = await _end(db, turn="t2")

    assert len(_nudges(db)) == 1
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_a_new_person_message_gets_its_own_nudge(db) -> None:
    _take_in(db)
    await _end(db)
    _take_nudge(db, "t2")
    await _end(db, turn="t2")
    _take_in(db, turn="t3", message="m2")

    await _end(db, turn="t3")

    assert len(_nudges(db)) == 2


@pytest.mark.asyncio
async def test_a_stopped_turn_never_earns_a_nudge_later(db) -> None:
    from infra.thread_driver import finish_turn

    _take_in(db)
    _say(db, "Working on it")
    finish_turn("t1", outcome="cancelled", ended_at=_AT, successor_turn_id=None,
                boot_epoch="boot-1", db=db)
    db.commit()
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
        "VALUES ('t2',?,0,'oMLX/qwen','running',?,'boot-1')", (_THREAD, _AT),
    )
    db.commit()

    await _end(db, turn="t2")

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_a_queued_person_message_holds_the_nudge(db) -> None:
    from infra.thread_driver import admit_input

    _take_in(db)
    admit_input(
        _THREAD, role="user", content="also this", intent="queue_after_turn", message_id="m2",
        turn_id=None, boot_epoch="boot-1", admitted_at=_AT, db=db,
    )
    db.commit()

    await _end(db, successor="t2")

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_a_later_turn_already_answering_holds_the_nudge(db) -> None:
    from infra.thread_driver import finish_turn

    # An external harness records its end after the terminal, when a successor
    # may already have taken in the person's next message.
    _take_in(db)
    _say(db, "Hi")
    finish_turn("t1", outcome="completed", ended_at=_AT, successor_turn_id=None,
                boot_epoch="boot-1", db=db)
    db.commit()
    _take_in(db, turn="t2", message="m2")

    await record_turn_end(on_thread_turn_complete, _THREAD, outcome="completed", turn_id="t1")

    assert _nudges(db) == []


@pytest.mark.asyncio
async def test_the_nudged_turns_hidden_words_become_its_reply(db) -> None:
    _take_in(db)
    _say(db, "Portland: EST or PST?")
    await _end(db)
    _take_nudge(db, "t2")
    hidden = _say(db, "Portland: EST or PST?", turn="t2")

    await _end(db, turn="t2")

    assert _for_user(db, hidden)
    assert db.execute(
        "SELECT kind FROM thread_updates WHERE source_id=?", (hidden,),
    ).fetchone()["kind"] == "marked"


@pytest.mark.asyncio
async def test_the_shown_row_reaches_an_open_client(db, monkeypatch) -> None:
    import infra.state as state

    sent: list[dict] = []
    monkeypatch.setattr(state, "broadcast_to_thread", lambda thread_id, payload, **_: sent.append(payload))
    _take_in(db)
    await _end(db)
    _take_nudge(db, "t2")
    hidden = _say(db, "Here you go", turn="t2")

    await _end(db, turn="t2")

    assert any(
        payload.get("message", {}).get("id") == hidden
        and payload["message"].get("metadata", {}).get("for_user") is True
        for payload in sent
    )


@pytest.mark.parametrize("answer", ["NO_REPLY", "  NO_REPLY\n"])
@pytest.mark.asyncio
async def test_no_reply_stays_hidden(db, answer) -> None:
    _take_in(db)
    await _end(db)
    _take_nudge(db, "t2")
    hidden = _say(db, answer, turn="t2")

    await _end(db, turn="t2")

    assert not _for_user(db, hidden)


@pytest.mark.asyncio
async def test_a_nudged_turn_that_errors_still_shows_its_words(db) -> None:
    _take_in(db)
    await _end(db)
    _take_nudge(db, "t2")
    hidden = _say(db, "Which devices do you use?", turn="t2")

    await _end(db, turn="t2", outcome="error", error="provider exploded")

    assert _for_user(db, hidden)


async def _stop(db, turn: str) -> None:
    from infra.thread_driver import finish_turn

    # A Stop settles the Turn and records no Turn end.
    finish_turn(turn, outcome="cancelled", ended_at=_AT, successor_turn_id=None,
                boot_epoch="boot-1", db=db)
    db.commit()


async def _errors(db, turn: str) -> None:
    await _end(db, turn=turn, outcome="error", error="provider stream truncated")


@pytest.mark.parametrize("ending", [_errors, _stop], ids=["errors", "is_stopped"])
@pytest.mark.asyncio
async def test_a_nudged_turn_with_no_words_of_its_own_shows_the_words_it_was_woken_about(
    db, ending,
) -> None:
    _take_in(db)
    answer = _say(db, "Which devices do you use?")
    await _end(db)
    _take_nudge(db, "t2")

    await ending(db, "t2")

    assert _for_user(db, answer)


@pytest.mark.parametrize("ending", [_errors, _stop], ids=["errors", "is_stopped"])
@pytest.mark.asyncio
async def test_a_no_reply_it_was_woken_about_stays_hidden(db, ending) -> None:
    _take_in(db)
    answer = _say(db, "NO_REPLY")
    await _end(db)
    _take_nudge(db, "t2")

    await ending(db, "t2")

    assert not _for_user(db, answer)


@pytest.mark.asyncio
async def test_a_stopped_nudged_turn_keeps_its_own_words_hidden(db) -> None:
    _take_in(db)
    answer = _say(db, "Which devices do you use?")
    await _end(db)
    _take_nudge(db, "t2")
    partial = _say(db, "Let me", turn="t2")

    await _stop(db, "t2")

    assert _for_user(db, answer)
    assert not _for_user(db, partial)


@pytest.mark.asyncio
async def test_a_stopped_nudged_turn_that_answered_no_reply_shows_nothing(db) -> None:
    _take_in(db)
    answer = _say(db, "Which devices do you use?")
    await _end(db)
    _take_nudge(db, "t2")
    own = _say(db, "NO_REPLY", turn="t2")

    await _stop(db, "t2")

    assert not _for_user(db, answer)
    assert not _for_user(db, own)


@pytest.mark.asyncio
async def test_stopping_a_turn_no_nudge_woke_shows_nothing(db) -> None:
    _take_in(db)
    answer = _say(db, "Working on it")

    await _stop(db, "t1")

    assert not _for_user(db, answer)


@pytest.mark.asyncio
async def test_a_nudged_turn_that_sends_shows_nothing_extra(db) -> None:
    _take_in(db)
    await _end(db)
    _take_nudge(db, "t2")
    _say(db, "Hi there", turn="t2", for_user=True)
    note = _say(db, "Sent.", turn="t2")

    await _end(db, turn="t2")

    assert not _for_user(db, note)


@pytest.mark.asyncio
async def test_a_failure_in_the_nudge_never_loses_the_turn_end(db, monkeypatch) -> None:
    import infra.reply_not_visible_wake as wake

    def boom(*_args, **_kwargs):
        raise RuntimeError("bad row")

    monkeypatch.setattr(wake, "_newest_person_input", boom)
    _take_in(db)

    effects = await _end(db)

    assert _nudges(db) == []
    assert effects is not None


def _comments_on(db, typed: str, count: int) -> list[str]:
    """The person's message carries ``count`` chat comments on an earlier reply; returns their cids."""
    target = _say(db, "Earlier agent message", turn="t0", for_user=True)
    _take_in(db)
    (order,) = db.execute("SELECT input_order FROM messages WHERE id='m1'").fetchone()
    cids = [f"c{order}.{n}" for n in range(1, count + 1)]
    db.execute("UPDATE messages SET content=?, metadata=json_set(metadata,'$.reply_context',json(?)) "
               "WHERE id='m1'", (typed, json.dumps({"comments": [{"cid": cid} for cid in cids]})))
    for cid in cids:
        db.execute("INSERT INTO chat_comments(thread_id,target_message_id,user_message_id,cid,created_at) "
                   "VALUES (?,?,?,?,?)", (_THREAD, target, "m1", cid, _AT))
    db.commit()
    return cids


def _comment_on(db, typed: str) -> str:
    """The person's message carries one chat comment on an earlier reply; returns its cid."""
    return _comments_on(db, typed, 1)[0]


@pytest.mark.asyncio
async def test_an_answer_sent_with_post_update_is_a_visible_reply(db) -> None:
    # A comments-only send answered in a sent message shows in its threads; nudging would show it twice.
    cid = _comment_on(db, "")
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.", for_user=True)
    assert db.execute("SELECT count(*) FROM chat_comment_answers WHERE user_message_id='m1'").fetchone()[0] == 1

    effects = await _end(db)

    assert _nudges(db) == []
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_tagged_closing_text_places_no_answer_and_is_nudged_once(db, monkeypatch) -> None:
    # Words the person was not sent answer no comment, so the Turn still owes a reply.
    import infra.reply_not_visible_wake as wake

    monkeypatch.setattr(wake, "_clock", lambda created_at: "1:19")
    cid = _comment_on(db, "")
    closing = f"[{cid}] Moved. Tonight runs at 4 AM."
    _say(db, closing)
    assert db.execute("SELECT count(*) FROM chat_comment_answers").fetchone()[0] == 0

    effects = await _end(db)

    (nudge,) = _nudges(db)
    assert nudge["content"].endswith(nudge_text("1:19", closing))
    assert effects.drives.count(_THREAD) == 1


@pytest.mark.asyncio
async def test_the_fallback_shows_tagged_closing_text_as_one_answer_never_a_bubble(db) -> None:
    cid = _comment_on(db, "")
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.")
    await _end(db)
    _take_nudge(db, "t2")
    closing = _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.", turn="t2")

    await _end(db, turn="t2")

    assert _for_user(db, closing)
    assert [tuple(r) for r in db.execute(
        "SELECT user_message_id,cid,assistant_message_id FROM chat_comment_answers",
    )] == [("m1", cid, closing)]
    stored = db.execute(
        "SELECT v.content,json_extract(m.metadata,'$.chat_drawn') FROM messages m "
        "JOIN chat_visible_content v ON v.message_id=m.id WHERE m.id=?", (closing,),
    ).fetchone()
    assert tuple(stored) == ("", 0)


@pytest.mark.asyncio
async def test_an_untagged_update_beside_tagged_closing_text_leaves_the_comment_nudged(db, monkeypatch) -> None:
    # An update that answers no comment is not the comment's reply: the tagged closing text
    # places nothing, so the Turn still owes an answer and is woken once for it.
    import infra.reply_not_visible_wake as wake

    monkeypatch.setattr(wake, "_clock", lambda created_at: "1:19")
    cid = _comment_on(db, "")
    _say(db, "Moved the meeting.", for_user=True)
    _say(db, f"[{cid}] Yes, Friday is skipped.")

    effects = await _end(db)

    (nudge,) = _nudges(db)
    # The person did get an update, so the wake does not say that no reply is visible.
    assert nudge["content"].endswith(comment_nudge_text([cid]))
    assert "No reply is visible" not in nudge["content"]
    assert effects.drives.count(_THREAD) == 1
    assert db.execute("SELECT count(*) FROM chat_comment_answers").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_a_woken_turn_answering_with_an_untagged_update_has_replied(db) -> None:
    # Turn 1's tagged closing text is still unanswered, but the wake fires once: any update the
    # woken Turn sends settles it. Nothing is flipped and Turn 1's closing text is not re-shown.
    cid = _comment_on(db, "")
    _say(db, "Moved the meeting.", for_user=True)
    first_closing = _say(db, f"[{cid}] Yes, Friday is skipped.")
    await _end(db)
    _take_nudge(db, "t2")
    _say(db, "Yes, Friday is skipped.", turn="t2", for_user=True)
    done = _say(db, "Done.", turn="t2")

    await _end(db, turn="t2")

    assert not _for_user(db, done)
    assert not _for_user(db, first_closing)
    assert db.execute("SELECT count(*) FROM chat_comment_answers").fetchone()[0] == 0
    assert len(_nudges(db)) == 1


@pytest.mark.asyncio
async def test_a_stopped_woken_turn_that_sent_an_untagged_update_shows_nothing_more(db) -> None:
    cid = _comment_on(db, "")
    _say(db, "Moved the meeting.", for_user=True)
    first_closing = _say(db, f"[{cid}] Yes, Friday is skipped.")
    await _end(db)
    _take_nudge(db, "t2")
    _say(db, "Yes, Friday is skipped.", turn="t2", for_user=True)

    await _stop(db, "t2")

    assert not _for_user(db, first_closing)
    assert db.execute("SELECT count(*) FROM chat_comment_answers").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_the_nudged_turn_answers_the_comment_with_a_tagged_update(db) -> None:
    from infra.chat_comment_answers import place_flipped_answers

    cid = _comment_on(db, "")
    _say(db, "Moved the meeting.", for_user=True)
    _say(db, f"[{cid}] Yes, Friday is skipped.")
    await _end(db)
    _take_nudge(db, "t2")
    answer = _say(db, f"[{cid}] Yes, Friday is skipped.", turn="t2", for_user=True)
    place_flipped_answers(db, _THREAD, answer)
    db.commit()

    await _end(db, turn="t2")

    assert [tuple(r) for r in db.execute(
        "SELECT user_message_id,cid,assistant_message_id FROM chat_comment_answers",
    )] == [("m1", cid, answer)]
    assert len(_nudges(db)) == 1


@pytest.mark.asyncio
async def test_an_untagged_update_alone_is_a_reply_to_a_comment_message(db) -> None:
    # The agent answered the typed text, or left the comments unanswered as its grounding allows:
    # nothing is tagged anywhere, so nothing is owed and the person is not told "no reply is visible".
    _comment_on(db, "Also, can we skip Friday?")
    _say(db, "Yes, Friday is skipped.", for_user=True)
    _say(db, "Done.")

    effects = await _end(db)

    assert _nudges(db) == []
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_a_plain_message_answered_by_an_untagged_update_is_replied_to(db) -> None:
    _take_in(db)
    _say(db, "Hi there", for_user=True)

    effects = await _end(db)

    assert _nudges(db) == []
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_an_answer_repeated_in_closing_text_is_not_nudged(db) -> None:
    cid = _comment_on(db, "")
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.", for_user=True)
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.")

    effects = await _end(db)

    assert _nudges(db) == []
    assert _THREAD not in effects.drives


@pytest.mark.asyncio
async def test_an_answer_whose_comment_the_page_cannot_show_still_nudges(db, monkeypatch) -> None:
    # An answer shows in its thread only while its comment row joins; a deleted comment takes its
    # answer with it, so the tagged closing text still owes one and the Turn is nudged.
    import infra.reply_not_visible_wake as wake

    cid = _comment_on(db, "")
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.", for_user=True)
    _say(db, f"[{cid}] Moved. Tonight runs at 4 AM.")
    assert db.execute("SELECT count(*) FROM chat_comment_answers WHERE user_message_id='m1'").fetchone()[0] == 1
    db.execute("DELETE FROM chat_comments WHERE user_message_id='m1'")
    db.commit()

    effects = await _end(db)

    (nudge,) = _nudges(db)
    assert nudge["content"].endswith(comment_nudge_text([cid]))
    assert effects.drives.count(_THREAD) == 1


async def _owed_two_comments(db, monkeypatch) -> list[str]:
    """Turn 1 sent an untagged update and tagged both comments only in closing text; woken once."""
    import infra.reply_not_visible_wake as wake

    monkeypatch.setattr(wake, "_clock", lambda created_at: "1:19")
    first, second = _comments_on(db, "", 2)
    _say(db, "Moved the meeting.", for_user=True)
    _say(db, f"[{first}] Yes, Friday is skipped.\n\n[{second}] Tonight runs at 4 AM.")
    await _end(db)
    (nudge,) = _nudges(db)
    assert nudge["content"].endswith(comment_nudge_text([first, second]))
    _take_nudge(db, "t2")
    return [first, second]


@pytest.mark.asyncio
async def test_a_woken_turn_owing_two_comments_places_both_answers_once(db, monkeypatch) -> None:
    first, second = await _owed_two_comments(db, monkeypatch)
    answer = _say(
        db, f"[{first}] Yes, Friday is skipped.\n\n[{second}] Tonight runs at 4 AM.",
        turn="t2", for_user=True,
    )
    done = _say(db, "Done.", turn="t2")

    await _end(db, turn="t2")

    assert sorted(tuple(r) for r in db.execute(
        "SELECT cid,assistant_message_id FROM chat_comment_answers",
    )) == sorted([(first, answer), (second, answer)])
    assert not _for_user(db, done)
    assert len(_nudges(db)) == 1


@pytest.mark.asyncio
async def test_a_woken_turn_answering_only_one_of_two_comments_has_replied_and_is_not_woken_again(
    db, monkeypatch,
) -> None:
    # The wake fires once per person message, as on dev: any sent message after it settles the
    # Turn, so the comment it left out is not asked for a second time and nothing else is shown.
    first, second = await _owed_two_comments(db, monkeypatch)
    answer = _say(db, f"[{first}] Yes, Friday is skipped.", turn="t2", for_user=True)
    done = _say(db, "Done.", turn="t2")

    effects = await _end(db, turn="t2")

    assert [tuple(r) for r in db.execute(
        "SELECT cid,assistant_message_id FROM chat_comment_answers",
    )] == [(first, answer)]
    assert not _for_user(db, done)
    assert len(_nudges(db)) == 1
    assert _THREAD not in effects.drives


def test_an_unfinished_statement_in_the_nudge_settle_is_not_raised(
        db, monkeypatch, unfinished_statement_refusal,
) -> None:
    """#3725: waiting clears nothing here, so the settle fails like any other failure inside it
    and the Turn end goes on; only another writer's lock is raised for the Turn end to retry."""
    import infra.reply_not_visible_wake as wake

    error = unfinished_statement_refusal()

    def refused(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(wake, "_settle", refused)
    _take_in(db)
    pending = SimpleNamespace(drives=[])

    wake.settle_reply_not_visible(db, _THREAD, {"outcome": "completed"}, pending)

    assert pending.drives == []


def test_an_unfinished_statement_on_a_stopped_nudge_is_not_raised(
        db, monkeypatch, unfinished_statement_refusal,
) -> None:
    """The same answer where a Stop shows a nudged Turn's words (#3725)."""
    import infra.reply_not_visible_wake as wake

    error = unfinished_statement_refusal()

    def refused(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(wake, "_nudged_by", refused)

    wake.show_reply_on_nudge_stop(db, _THREAD, "stopped-turn")  # returns; the refusal is not raised
