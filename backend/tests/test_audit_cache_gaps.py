"""cache_gaps: prompt-cache gaps per kind of thread.

Fixtures seed usage rows through ``infra.usage_row.write_usage_row`` and
checkpoints through the ``infra.checkpoints`` writers, so every row carries a
shape the product writes; threads and the catalog are seeded directly, as the
audit-read tests do. The hand-worked arithmetic for the main scenario is in
``test_hand_worked_main_scenario``'s docstring.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

START = "2026-09-20T00:00:00Z"
END = "2026-09-21T00:00:00Z"
CC = "external_harness:claude-code"
CODEX = "external_harness:codex"
MODEL = "claude-code/claude-sonnet-5-5"
KINDS = ("top_level_agent", "worker", "access_review", "checkpoint_side")


def _connect(path):
    """A connection with the row factory the checkpoint writers read through."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def _thread(db, thread, *, user="owner", project="p1", spawned_by=None, agent_enabled=1):
    db.execute(
        "INSERT INTO threads(id,user_id,project_id,title,spawned_by,agent_enabled,"
        "history_epoch,next_message_seq,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,0,4,'2026-09-19T00:00:00','2026-09-19T00:00:00')",
        (thread, user, project, thread, spawned_by, agent_enabled))
    for seq in range(1, 4):
        db.execute(
            "INSERT INTO messages(id,thread_id,role,content,created_at,seq) VALUES (?,?,?,'body','2026-09-19T00:00:00',?)",
            (f"{thread}-m{seq}", thread, "user" if seq == 1 else "assistant", seq))


_AUTO = object()


def _call(db, usage_id, thread, at, *, prompt, write, read, completion=1, source=CC,
          model=MODEL, turn=_AUTO, account=None):
    """One usage row through the ledger's own writer, recorded at time ``at``.

    ``turn=None`` writes the row without a Turn, as the checkpoint and review
    writers do; the default gives each row its own.
    """
    from infra.provider_usage import TokenUsage
    from infra.turn_usage_receipts import PLAN_FIELDS
    from infra.usage_row import write_usage_row

    measured = {**TokenUsage(input_uncached=prompt, cache_read=read, cache_write=write,
                             output=completion).ledger_row(), "cost_usd": None}
    write_usage_row(
        db, usage_id=usage_id, thread_id=thread,
        turn_id=f"turn-{usage_id}" if turn is _AUTO else turn,
        model=model, measured=measured, ttft_ms=None,
        binding={field: None for field in PLAN_FIELDS}, source=source, now_iso=at,
        vendor_account_id=account)


def _install(db, checkpoint_id, thread, installed_at, started_at="t1"):
    """A captured checkpoint installed at ``installed_at``, through the writers."""
    from core.checkpoint_types import CheckpointRequest
    from infra.checkpoints import capture, create_running, install

    create_running(CheckpointRequest(
        id=checkpoint_id, thread_id=thread, history_epoch=0, previous_generation_id=None,
        through_seq=3, through_message_id=f"{thread}-m3", trigger="pressure", mode="warm",
        source_harness="native", source_model="native/test", writer_harness="native",
        writer_model="native/test", originating_turn_id="turn-1", first_included_seq=1,
        started_at=started_at), db=db)
    capture(checkpoint_id, raw_result="summary", usage_json='{"input_tokens":1}',
            captured_at="t2", db=db)
    install(checkpoint_id, installed_at=installed_at, db=db)


def _row(rows, kind):
    return next(row for row in rows if row["kind"] == kind)


def _zero_buckets():
    return {label: 0 for label in ("0", "gt0_le_0.25", "gt0.25_le_0.5", "gt0.5_le_0.75",
                                   "gt0.75_le_0.95", "gt0.95_le_1", "gt_1")}


@pytest.fixture
def cache_audit(isolated_db, monkeypatch):
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with _connect(isolated_db) as db:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) "
                   "VALUES ('p1','ProjectOne','t','t')")
        for thread, kwargs in [
            ("caller", {}), ("worker", {"spawned_by": "caller", "agent_enabled": 0}),
            ("chat", {"project": None, "agent_enabled": 0}), ("reviewer", {}),
            ("cpside", {}), ("wt", {}), ("pz", {}), ("bnd", {}), ("excl", {}),
            ("excl2", {}), ("foreign", {"user": "foreign-user"}),
        ]:
            _thread(db, thread, **kwargs)

    def read(since=START, until=END):
        from api.audit_metric_readers import READERS

        return audit_reads.read_audit_metric("caller", "owner", "cache_gaps",
                                             since=since, until=until,
                                             readers=READERS)

    return isolated_db, read


def test_hand_worked_main_scenario(cache_audit):
    """Every number, against one hand-worked window.

    The caller thread (a persistent agent) carries eight Claude calls in the
    2026-09-20 window; the lookback reaches back to 2026-09-19T23:00. Whole
    prompt of each call is prompt + write + read:

        c0 09-19T23:30  1000+0+0      = 1000   (before the window, in lookback)
        c1 09-20T00:02  2000+1800+0   = 3800   gap 32 min -> 5-60, target
        c2 00:10         500+0+400    =  900   gap  8 min -> 5-60, target
        [checkpoint installed 00:15, inside the c2->c3 gap]
        c3 00:20         100+50+20    =  170   gap 10 min -> 5-60, checkpoint inside
        c4 00:26        1000+900+0    = 1900   gap  6 min -> 5-60, target
        c5 01:30         300+0+250    =  550   gap 64 min -> over 60
        c6 01:32         800+100+0    =  900   gap  2 min -> under 5, control
        c7 01:34         800+0+600    = 1400   gap  2 min -> under 5, control

    P terms (min of the previous and this call's whole prompt):
        c1 min(1000,3800)=1000  c2 min(3800,900)=900  c4 min(170,1900)=170
        c6 min(550,900)=550     c7 min(900,1400)=900

    Target (5-60 min, no checkpoint inside): c1, c2, c4.
        P  = 1000 + 900 + 170 = 2070
        W0 = all writes 2850 (1800+0+50+900+0+100+0+0)
             - target rewrites of the prefix each did not read
             (min(1800,1000-0) + min(0,900-400) + min(900,170-0) = 1170) = 1680
        P_unread = each target call's P term less its read, floored at zero
             = (1000-0) + (900-400) + (170-0) = 1670
        One-hour minus five-minute, across the Anthropic list's read rates
        (write 1.25 on every row; read 0.025 to 0.10 of input) and across P
        down to P_unread (a target read may be a 1-hour read or a prefix
        another sequence kept warm on the 5-minute cache):
             on P:        0.75*1680 - 1.225*2070 = -1275.75
                          0.75*1680 - 1.150*2070 = -1120.5
             on P_unread: 0.75*1680 - 1.225*1670 = 1260 - 2045.75 = -785.75
                          0.75*1680 - 1.150*1670 = 1260 - 1920.50 = -660.5
             low = -1275.75, high = -660.5
             (high below zero: the 1-hour pays on every listed model and
             either reading of the target reads)

    Hit shares (cache read over the P term), per call:
        target  c1 0/1000=0 -> "0"; c2 400/900=0.4444 -> gt0.25_le_0.5;
                c4 0/170=0 -> "0"; aggregate 400/2070 = 0.1932
        control c6 0/550=0 -> "0"; c7 600/900=0.6667 -> gt0.5_le_0.75;
                aggregate 600/1450 = 0.4138
    Target share per vendor account: acct-b (c2+c4) 400/1070 = 0.3738 over 2
    calls; acct-a (c1) 0/1000 = 0.0 over 1 call.

    Tokens per bin: under 5 (c6,c7) fresh 1600 write 100 read 600; 5-60
    (c1..c4) fresh 3600 write 2750 read 420; over 60 (c5) fresh 300 write 0
    read 250.

    The other threads: one worker call (over 60, W0 10, formula 7.5 at both
    ends -- no
    target, so the hour only costs more); two host-access review rows on the
    reviewer thread, one application and one action, merged into access_review
    (the first lands over 60 with no previous call, the second 4 minutes
    later under 5 as the control); one checkpoint-source row on its own thread
    (over 60). The chat thread's call is other_chat and is not reported; the
    foreign user's call never appears.
    """
    path, read = cache_audit
    with _connect(path) as db:
        # Production's catalog knows the Claude models in use; the review and
        # checkpoint writers' rows are Claude by the catalog, not by name.
        db.execute(
            "INSERT INTO models(id,harness,provider,provider_model_id,litellm_model,display_name,"
            "created_at,updated_at) "
            "VALUES (?, 'claude-code','claude-code','claude-sonnet-5-5',?,'Claude Sonnet 5.5',"
            "'2026-09-19T00:00:00','2026-09-19T00:00:00')", (MODEL, MODEL))
        _call(db, "u-c0", "caller", "2026-09-19T23:30:00", prompt=1000, write=0, read=0)
        _call(db, "u-c1", "caller", "2026-09-20T00:02:00", prompt=2000, write=1800, read=0,
              account="acct-a")
        _call(db, "u-c2", "caller", "2026-09-20T00:10:00", prompt=500, write=0, read=400,
              account="acct-b")
        _install(db, "cp-1", "caller", "2026-09-20T00:15:00")
        _call(db, "u-c3", "caller", "2026-09-20T00:20:00", prompt=100, write=50, read=20)
        _call(db, "u-c4", "caller", "2026-09-20T00:26:00", prompt=1000, write=900, read=0,
              account="acct-b")
        _call(db, "u-c5", "caller", "2026-09-20T01:30:00", prompt=300, write=0, read=250)
        _call(db, "u-c6", "caller", "2026-09-20T01:32:00", prompt=800, write=100, read=0)
        _call(db, "u-c7", "caller", "2026-09-20T01:34:00", prompt=800, write=0, read=600)
        _call(db, "u-w1", "worker", "2026-09-20T00:30:00", prompt=100, write=10, read=20)
        _call(db, "u-r1", "reviewer", "2026-09-20T00:40:00", prompt=50, write=5, read=0,
              source="host_access_application_review")
        _call(db, "u-r2", "reviewer", "2026-09-20T00:44:00", prompt=50, write=5, read=40,
              source="host_access_action_review")
        _call(db, "u-k1", "cpside", "2026-09-20T00:50:00", prompt=200, write=20, read=30,
              source="checkpoint", turn=None)
        _call(db, "u-ch1", "chat", "2026-09-20T01:00:00", prompt=9000, write=900, read=0)
        _call(db, "u-f1", "foreign", "2026-09-20T01:10:00", prompt=999000, write=9000, read=0)
    result = read()
    assert result["scope"] == "caller_user"
    rows = result["rows"]
    assert [row["kind"] for row in rows] == list(KINDS)

    top = _row(rows, "top_level_agent")
    assert top["calls"] == {"under_5_min": 2, "5_to_60_min": 4, "over_60_min": 1}
    assert top["checkpoint_split_5_to_60"] == {"inside": 1, "outside": 3}
    assert top["tokens"] == {
        "under_5_min": {"fresh": 1600, "cache_write": 100, "cache_read": 600},
        "5_to_60_min": {"fresh": 3600, "cache_write": 2750, "cache_read": 420},
        "over_60_min": {"fresh": 300, "cache_write": 0, "cache_read": 250},
    }
    assert top["target"] == {"P": 2070, "P_unread": 1670, "W0": 1680,
                             "one_hour_minus_five_minute": {"low": -1275.75, "high": -660.5}}
    target_share = top["hit_share"]["target"]
    assert target_share["share"] == 0.1932
    # The share's numerator and denominator ride on the row so seven one-day
    # reads combine exactly: 400 reads over the 2070 P term.
    assert target_share["numerator"] == 400
    assert target_share["denominator"] == 2070
    assert target_share["buckets"]["0"] == 2
    assert target_share["buckets"]["gt0.25_le_0.5"] == 1
    assert sum(target_share["buckets"].values()) == 3
    assert target_share["by_account"] == [
        {"account_id": "acct-b", "calls": 2, "numerator": 400, "denominator": 1070,
         "share": 0.3738},
        {"account_id": "acct-a", "calls": 1, "numerator": 0, "denominator": 1000,
         "share": 0.0},
    ]
    control = top["hit_share"]["control"]
    assert control["share"] == 0.4138
    assert control["numerator"] == 600
    assert control["denominator"] == 1450
    assert control["buckets"]["0"] == 1
    assert control["buckets"]["gt0.5_le_0.75"] == 1
    assert top["whole_turn_rows"] == 0

    worker = _row(rows, "worker")
    assert worker["calls"] == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 1}
    assert worker["tokens"]["over_60_min"] == {"fresh": 100, "cache_write": 10, "cache_read": 20}
    # No target calls: every write happens under either cache life, so the
    # formula is positive -- the hour would only cost more.
    assert worker["target"] == {"P": 0, "P_unread": 0, "W0": 10,
                                "one_hour_minus_five_minute": {"low": 7.5, "high": 7.5}}
    assert worker["hit_share"]["target"]["share"] is None
    assert worker["hit_share"]["target"]["numerator"] == 0
    assert worker["hit_share"]["target"]["denominator"] == 0
    assert worker["hit_share"]["control"]["share"] is None
    assert worker["hit_share"]["control"]["numerator"] == 0
    assert worker["hit_share"]["control"]["denominator"] == 0

    review = _row(rows, "access_review")
    assert review["calls"] == {"under_5_min": 1, "5_to_60_min": 0, "over_60_min": 1}
    assert review["tokens"]["over_60_min"] == {"fresh": 50, "cache_write": 5, "cache_read": 0}
    assert review["tokens"]["under_5_min"] == {"fresh": 50, "cache_write": 5, "cache_read": 40}
    assert review["hit_share"]["control"]["share"] == round(40 / 55, 4)
    assert review["hit_share"]["control"]["numerator"] == 40
    assert review["hit_share"]["control"]["denominator"] == 55
    assert review["hit_share"]["control"]["buckets"]["gt0.5_le_0.75"] == 1

    cpside = _row(rows, "checkpoint_side")
    assert cpside["calls"] == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 1}
    assert cpside["tokens"]["over_60_min"] == {"fresh": 200, "cache_write": 20, "cache_read": 30}
    assert cpside["target"] == {"P": 0, "P_unread": 0, "W0": 20,
                                "one_hour_minus_five_minute": {"low": 15.0, "high": 15.0}}

    # The chat thread's call is other_chat and is not reported; the foreign
    # user's call never appears: 7 + 1 + 2 + 1 calls, and none of the chat or
    # foreign tokens.
    total_calls = sum(sum(row["calls"].values()) for row in rows)
    assert total_calls == 11
    flat = json.dumps(rows)
    assert "999000" not in flat
    assert all(row["whole_turn_rows"] == 0 for row in rows)


def test_whole_turn_row_is_counted_apart(cache_audit):
    """A Turn-total fallback row is never a call and never a previous call.

    The fallback's id is the ledger's own terminal receipt identity
    (``_receipt_id(turn_id, "terminal")``). If it leaked into the call
    sequence, a2's gap would run from it (6 minutes, bin 5-60) instead of from
    a1 (4 minutes, under 5), and its 5000/1000/2000 tokens would land in a
    bin instead of in ``whole_turn_rows``.
    """
    from infra.turn_usage_receipts import _receipt_id

    path, read = cache_audit
    with _connect(path) as db:
        _call(db, _receipt_id("turn-9", "terminal"), "wt", "2026-09-20T00:10:00",
              prompt=5000, write=1000, read=2000, turn="turn-9")
        _call(db, "u-wt-a1", "wt", "2026-09-20T00:12:00", prompt=100, write=10, read=0,
              turn="turn-1")
        _call(db, "u-wt-a2", "wt", "2026-09-20T00:16:00", prompt=100, write=10, read=0,
              turn="turn-1")
    top = _row(read()["rows"], "top_level_agent")
    assert top["whole_turn_rows"] == 1
    assert top["calls"] == {"under_5_min": 1, "5_to_60_min": 0, "over_60_min": 1}
    assert top["tokens"]["under_5_min"] == {"fresh": 100, "cache_write": 10, "cache_read": 0}
    assert top["tokens"]["over_60_min"] == {"fresh": 100, "cache_write": 10, "cache_read": 0}


def test_only_priceable_harness_side_claude_calls_count(cache_audit):
    """The candidate sources, the priceable contract and the catalog all bite.

    Excluded: a codex row (not a candidate source), a native conversation row
    (not a candidate source), a Claude Code row whose model is not a catalog
    claude-code identity and whose cache counts are nonzero (the writer
    contract does not prove them), a checkpoint row on a native model (a
    priceable row that is not Claude), and a ``claude-code/``-prefixed model
    that is not in the catalog (no prefix matching). Counted: a Claude Code
    row whose buckets are all reported with no cache counts (durable harness
    evidence), and a checkpoint row whose model the catalog places on the
    claude-code harness.
    """
    path, read = cache_audit
    with _connect(path) as db:
        db.execute(
            "INSERT INTO models(id,harness,provider,provider_model_id,litellm_model,display_name,"
            "created_at,updated_at) "
            "VALUES ('claude-code/custom-claude-x','claude-code','claude-code',"
            "'custom-claude-x','claude-code/custom-claude-x','Custom Claude X',"
            "'2026-09-19T00:00:00','2026-09-19T00:00:00')")
        _call(db, "u-x1", "excl", "2026-09-20T00:10:00", prompt=5000, write=0, read=0,
              source=CODEX, model="codex/gpt-6.1-terra")
        _call(db, "u-x2", "excl", "2026-09-20T00:20:00", prompt=6000, write=0, read=0,
              source="conversation", model="claude-sonnet-5-5")
        _call(db, "u-x3", "excl", "2026-09-20T00:30:00", prompt=70, write=0, read=0,
              model="claude-sonnet-5-5")
        _call(db, "u-x4", "excl", "2026-09-20T00:40:00", prompt=80, write=5, read=0,
              model="claude-sonnet-5-5")
        _call(db, "u-x5", "excl", "2026-09-20T00:50:00", prompt=90, write=0, read=0,
              source="checkpoint", model="native/test", turn=None)
        _call(db, "u-x6", "excl2", "2026-09-20T01:00:00", prompt=110, write=0, read=0,
              source="checkpoint", model="claude-code/custom-claude-x", turn=None)
        _call(db, "u-x7", "excl", "2026-09-20T01:10:00", prompt=120, write=0, read=0,
              source="checkpoint", model="claude-code/not-in-catalog", turn=None)
    rows = read()["rows"]
    top = _row(rows, "top_level_agent")
    # x3 counts on top_level_agent; x6 is a checkpoint-source row, so the kind
    # assignment makes it checkpoint_side whatever thread it ran in.
    assert top["calls"] == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 1}
    assert top["tokens"]["over_60_min"] == {"fresh": 70, "cache_write": 0, "cache_read": 0}
    cpside = _row(rows, "checkpoint_side")
    assert cpside["calls"]["over_60_min"] == 1
    assert cpside["tokens"]["over_60_min"]["fresh"] == 110


def test_gap_bins_place_either_side_of_the_bounds(cache_audit):
    """Bins without float luck: 4 and 6 minutes, 59 and 62 minutes.

    Exactly 5 or 60 minutes is left to the end-to-end caveat (calls near a
    boundary can land one bin high); the test pins the safe sides.
    """
    path, read = cache_audit
    with _connect(path) as db:
        _call(db, "u-b1", "bnd", "2026-09-20T00:00:00", prompt=100, write=0, read=0)
        _call(db, "u-b2", "bnd", "2026-09-20T00:06:00", prompt=100, write=0, read=0)
        _call(db, "u-b3", "bnd", "2026-09-20T00:10:00", prompt=100, write=0, read=0)
        _call(db, "u-b4", "bnd", "2026-09-20T01:09:00", prompt=100, write=0, read=0)
        _call(db, "u-b5", "bnd", "2026-09-20T02:11:00", prompt=100, write=0, read=0)
    top = _row(read()["rows"], "top_level_agent")
    # b1 no previous call: over 60. b2 6 min: 5-60. b3 4 min: under 5.
    # b4 59 min: 5-60. b5 62 min: over 60.
    assert top["calls"] == {"under_5_min": 1, "5_to_60_min": 2, "over_60_min": 2}


def test_a_target_call_with_a_zero_p_term_is_counted_but_not_bucketed(cache_audit):
    path, read = cache_audit
    with _connect(path) as db:
        _call(db, "u-z1", "pz", "2026-09-20T00:00:00", prompt=100, write=0, read=0)
        _call(db, "u-z2", "pz", "2026-09-20T00:10:00", prompt=0, write=0, read=0,
              completion=50)
    top = _row(read()["rows"], "top_level_agent")
    assert top["calls"]["5_to_60_min"] == 1
    assert top["checkpoint_split_5_to_60"] == {"inside": 0, "outside": 1}
    assert top["target"]["P"] == 0
    assert top["hit_share"]["target"]["share"] is None
    assert top["hit_share"]["target"]["numerator"] == 0
    assert top["hit_share"]["target"]["denominator"] == 0
    assert top["hit_share"]["target"]["buckets"] == _zero_buckets()


def test_empty_window_returns_four_zero_rows(cache_audit):
    _, read = cache_audit
    result = read()
    assert result["scope"] == "caller_user"
    assert [row["kind"] for row in result["rows"]] == list(KINDS)
    for row in result["rows"]:
        assert sum(row["calls"].values()) == 0
        assert row["target"] == {"P": 0, "P_unread": 0, "W0": 0,
                                 "one_hour_minus_five_minute": {"low": 0.0, "high": 0.0}}
        assert row["whole_turn_rows"] == 0


def test_access_review_keeps_its_own_sequence(isolated_db, monkeypatch):
    """A review recorded on the agent's own thread is not the agent's previous call.

    The review writers record a review on the requesting agent's thread, so a
    review between two agent calls would otherwise become the agent's previous
    Claude call: the agent's gap reads too short and its P term is capped by
    the review's small prompt. The window partitions by thread and by whether
    the row is an access review: the agent's calls follow each other, and the
    review follows other reviews -- with no previous review it reads over 60.
    """
    from api.audit_metric_readers import READERS
    from infra import audit_reads

    monkeypatch.setattr(audit_reads, "DB_PATH", isolated_db)
    with _connect(isolated_db) as db:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) "
                   "VALUES ('p1','ProjectOne','t','t')")
        # Production's catalog knows the Claude models in use; the review
        # writer's row is Claude by the catalog, not by name.
        db.execute(
            "INSERT INTO models(id,harness,provider,provider_model_id,litellm_model,display_name,"
            "created_at,updated_at) "
            "VALUES (?, 'claude-code','claude-code','claude-sonnet-5-5',?,'Claude Sonnet 5.5',"
            "'2026-09-19T00:00:00','2026-09-19T00:00:00')", (MODEL, MODEL))
        _thread(db, "caller")
        _thread(db, "seq-agent")
        _call(db, "u-q1", "seq-agent", "2026-09-20T00:00:00",
              prompt=3000, write=500, read=0)
        _call(db, "u-q2", "seq-agent", "2026-09-20T00:08:00",
              prompt=200, write=0, read=0, source="host_access_application_review")
        _call(db, "u-q3", "seq-agent", "2026-09-20T00:10:00",
              prompt=2500, write=100, read=400)

    result = audit_reads.read_audit_metric("caller", "owner", "cache_gaps",
                                           since=START, until=END, readers=READERS)
    rows = result["rows"]
    agent = _row(rows, "top_level_agent")
    # The agent's second call follows the agent's first: a 10-minute gap, a
    # target call whose P term comes from the agent's own first call.
    assert agent["calls"] == {"under_5_min": 0, "5_to_60_min": 1, "over_60_min": 1}
    assert agent["target"]["P"] == 3000  # min(2500+100+400, 3000+500+0)
    assert agent["hit_share"]["target"]["numerator"] == 400
    assert agent["hit_share"]["target"]["denominator"] == 3000
    # The review has no previous review on this thread: it reads over 60.
    review = _row(rows, "access_review")
    assert review["calls"] == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 1}


def test_w0_keeps_new_tokens_under_either_cache_life(cache_audit):
    """W0 keeps a target call's new tokens whichever cache life was in force.

    Both threads make a 1000-token call, then a call 10 minutes later that
    adds 200 new tokens (whole prompt 1250, P term 1000). On the 5-minute
    cache the second call reads nothing and rewrites all 1200; on the 1-hour
    cache it reads the 1000 and writes the 200. Either way the 200 stay in
    W0: only the rewrite of the prefix the call did not read leaves it.
    """
    path, read = cache_audit
    with _connect(path) as db:
        # One-hour shape on the agent's thread.
        _call(db, "u-h1", "caller", "2026-09-20T00:00:00", prompt=1000, write=0, read=0)
        _call(db, "u-h2", "caller", "2026-09-20T00:10:00", prompt=50, write=200, read=1000)
        # Five-minute shape on the worker's thread.
        _call(db, "u-f1", "worker", "2026-09-20T00:00:00", prompt=1000, write=0, read=0)
        _call(db, "u-f2", "worker", "2026-09-20T00:10:00", prompt=50, write=1200, read=0)
    rows = read()["rows"]
    for kind in ("top_level_agent", "worker"):
        row = _row(rows, kind)
        assert row["calls"]["5_to_60_min"] == 1
        assert row["target"]["P"] == 1000
        assert row["target"]["W0"] == 200


def test_window_follows_the_shared_seven_day_limit(cache_audit):
    """cache_gaps adds no window limit of its own: a two-day read is answered."""
    _, read = cache_audit
    from infra.audit_reads import AuditReadError

    result = read(since="2026-09-19T00:00:00Z", until=END)
    assert [row["kind"] for row in result["rows"]] == list(KINDS)
    # MAX_WINDOW still applies: a week and a day gets the seven-day refusal.
    with pytest.raises(AuditReadError) as error:
        read(since="2026-09-13T00:00:00Z", until=END)
    assert error.value.category == "invalid_window"
    assert error.value.detail == "Use a positive window of no more than seven days."


def test_missing_reader_refuses(cache_audit):
    from infra import audit_reads
    from infra.audit_reads import AuditReadError

    with pytest.raises(AuditReadError) as error:
        audit_reads.read_audit_metric("caller", "owner", "cache_gaps",
                                      since=START, until=END)
    assert error.value.category == "unavailable"


@pytest.mark.asyncio
async def test_tool_execute_passes_reader_without_refresh(cache_audit, monkeypatch):
    from api import usage_rollup
    from infra import state
    from tools.audit_reads import AuditReadTool
    from tools.registry import ToolRegistry

    calls = []
    monkeypatch.setattr(usage_rollup, "schedule_refresh", lambda: calls.append(True))
    tool = AuditReadTool()
    assert "cache_gaps" in tool.parameters["properties"]["metric"]["enum"]
    # Before the call: how to size the window. The rest comes with the answer.
    for phrase in ("1.5-second deadline", "how_to_read"):
        assert phrase in tool.description
    registry = ToolRegistry()
    registry.register(tool)
    token = state._current_thread_id.set("caller")
    try:
        result = json.loads(await registry.execute(
            "audit_read", {"metric": "cache_gaps", "since": START, "until": END}))
    finally:
        state._current_thread_id.reset(token)
    # A raw-ledger read: no hourly-summary refresh is scheduled.
    assert calls == []
    assert [row["kind"] for row in result["rows"]] == list(KINDS)
    # The disclosures (gap timing, cache life, alias range, 1-hour rate source), plus
    # the run-time statement, open the answer.
    assert next(iter(result)) == "how_to_read"
    for phrase in ("end to end", "is not reported", "low and high", "1-hour write included",
                   "call start is not stored"):
        assert phrase in result["how_to_read"]


def test_http_route_passes_reader(cache_audit, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import usage_rollup
    from api.audit_reads import router
    from auth_fixtures import OWNER_TOKEN, OWNER_USER

    path, _ = cache_audit
    calls = []
    monkeypatch.setattr(usage_rollup, "schedule_refresh", lambda: calls.append(True))
    with _connect(path) as db:
        db.execute("UPDATE threads SET user_id=? WHERE id='caller'", (OWNER_USER,))
        _call(db, "u-route", "caller", "2026-09-20T00:05:00", prompt=100, write=10, read=0)
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/api/audit/threads/caller/metrics/cache_gaps",
        params={"since": START, "until": END},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"})
    assert response.status_code == 200, response.text
    assert calls == []
    rows = response.json()["rows"]
    assert [row["kind"] for row in rows] == list(KINDS)
    assert _row(rows, "top_level_agent")["calls"]["over_60_min"] == 1


def test_whole_turn_count_never_rescans_the_window(cache_audit):
    """The whole-turn count seeks the ledger by primary key, one lookup per id.

    Written as a filter on ``u`` (``u.id IN (SELECT value FROM
    json_each(...))`` over the candidate window), the planner keeps the
    window's source+created_at scan and only bloom-filters its rows: at
    census volume that re-reads the whole window (measured on a census-sized
    copy: a 7-day whole-turn read of 0.33-0.89 s against 0.09 s driven from
    the identity set, 2026-12-17). The plan must show the identity set
    driving and a primary-key seek per identity -- no scan of ``llm_usage``
    at all. This is the regression test for that flip: it fails against the
    window-scan shape and passes against the set-driven one.
    """
    from api.audit_cache_gaps import _CANDIDATE_SOURCES, _WHOLE_TURN_SQL

    path, _read = cache_audit
    params = {
        "user_id": "owner",
        "terminal_ids": json.dumps(["some-derived-id"]),
        "start": START,
        "until": END,
        **_CANDIDATE_SOURCES,
        "claude_models": json.dumps([MODEL]),
    }
    with _connect(path) as db:
        plan = [str(row[-1]) for row in
                db.execute("EXPLAIN QUERY PLAN " + _WHOLE_TURN_SQL, params)]
    joined = "\n".join(plan)
    assert "idx_llm_usage_source" not in joined, joined
    assert "SCAN u" not in joined and "SCAN llm_usage" not in joined, joined
    assert "sqlite_autoindex_llm_usage_1" in joined, joined


def test_whole_turn_count_keeps_its_boundaries(cache_audit):
    """The PK-driven count keeps every boundary the window scan had.

    Three fallback rows share one derived-identity set; only the one inside
    ``[start, until)`` on one of the reader's threads counts, and none of
    them is a call. The foreign user's row never enters the derived set (the
    turn scan is user-scoped); a row before the window but inside the
    lookback has its identity in the set while sitting outside the count
    window.
    """
    from infra.turn_usage_receipts import _receipt_id

    path, read = cache_audit
    with _connect(path) as db:
        _call(db, _receipt_id("turn-w1", "terminal"), "caller", "2026-09-20T05:00:00",
              prompt=100, write=0, read=0, turn="turn-w1")
        _call(db, _receipt_id("turn-w2", "terminal"), "foreign", "2026-09-20T06:00:00",
              prompt=200, write=0, read=0, turn="turn-w2")
        _call(db, _receipt_id("turn-w3", "terminal"), "caller", "2026-09-19T23:30:00",
              prompt=300, write=0, read=0, turn="turn-w3")
    top = _row(read()["rows"], "top_level_agent")
    assert top["whole_turn_rows"] == 1
    assert top["calls"] == {"under_5_min": 0, "5_to_60_min": 0, "over_60_min": 0}


def test_the_write_premium_comes_from_the_list_rows_and_matches_the_stated_formula():
    """The docstring and the tool text both state 0.75 x W0: a listed row that priced
    a 1-hour write otherwise would make them false."""
    from api.audit_cache_gaps_fold import _COEFFICIENTS

    assert _COEFFICIENTS
    assert [premium for premium, _ in _COEFFICIENTS] == pytest.approx([0.75] * len(_COEFFICIENTS))
