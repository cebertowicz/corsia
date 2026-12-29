"""The lead of an ask's project moves it between the person's Today and Later, with a reason.

Each ask is raised by its real producer, the lead acts through ``attention_rank``'s own operations,
and the result is read from Activity's own route, in the project's list and the whole workspace's.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from infra.conductor import set_scope_coordinator
from plans import ask_place, ask_place_read, decisions, service
from plans.ask_place_lead import project_of
from plans.boundary import mutate
from tests.test_agent_later_asks import PERSON, _decision_ask, _id, _park, _task_ask, ask  # noqa: F401
from tests.test_later_pile_places import AGENT, _add_user_task, _client, _DbProxy, _row, db, person  # noqa: F401

WHY = "Waits: newsletter and internal events"
LEAD = {"user_id": "user", "project_id": "project"}


def _day(offset: int) -> str:
    return (datetime.now(timezone.utc).date() + timedelta(days=offset)).isoformat()


@pytest.fixture
def rank(db, person, monkeypatch, tmp_path):  # noqa: F811
    """``attention_rank`` as a thread calls it; ``lead`` leads the project and ``agent`` the workspace."""
    from infra import config
    from infra.platform_paths import WorkspaceSelection
    from registry.priorities_ownership import agent_priorities_files
    from tools import attention_rank

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    monkeypatch.setattr(config, "WORKSPACE_SELECTION", WorkspaceSelection(
        workspace_id="test-workspace", root=tmp_path.resolve(), name="Test workspace"))
    (tmp_path / "projects" / "project").mkdir(parents=True)
    for thread, title, project in (("lead", "Project lead", "project"), ("agent", "Workspace agent", None),
                                   ("other", "Other", "project")):
        db.execute("INSERT INTO threads (id,user_id,project_id,title,model,created_at,updated_at)"
                   " VALUES (?,'user',?,?,'test/model','t','t')", (thread, project, title))
    db.execute("UPDATE projects SET conductor_thread_id='lead' WHERE id='project'")
    set_scope_coordinator("workspace", "agent", db=db)
    db.commit()

    def priorities(lead):
        path = agent_priorities_files(lead, workspace=tmp_path, db=db)[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1. Ship the release\n")
        return path

    priorities("lead")
    monkeypatch.setattr(attention_rank, "get_db", lambda: _DbProxy(db))
    sent: list[tuple] = []

    def call(operation, thread="lead", items=None, **move):
        context = LEAD if thread != "agent" else {**LEAD, "project_id": None}
        return attention_rank._run(thread, context, operation, items, move)

    call.sent, call.priorities = sent, priorities
    call.client = _client(db, monkeypatch)
    monkeypatch.setattr(ask_place, "notify", lambda *args: sent.append(args))
    return call


def _draft(db, raw: bytes = b"To: a@example.com\nSubject: Hi\n\nHello") -> str:  # noqa: F811
    """An email draft waiting on the person, its file holding ``raw``; its key."""
    from infra import config
    from tools import action_drafts

    note = Path(config.WORKSPACE) / "drafts" / "note.eml"
    note.parent.mkdir(exist_ok=True)
    note.write_bytes(raw)
    made = action_drafts.create_draft("owner", "email", "drafts/note.eml", raw, db=db)
    db.commit()
    return f"draft:{made['draft_id']}"


@pytest.fixture
def unreadable_drafts(monkeypatch):
    """Called, it makes opening any draft's file fail, as a path that loops does."""
    from infra import activity_draft_rows

    def fail(path):
        raise RuntimeError(f"Symlink loop from {path!r}")
    return lambda: monkeypatch.setattr(activity_draft_rows, "_read_bytes", fail)


def _shown(rank, key: str) -> str:
    """The key as the lead's read shows it, version included."""
    [shown] = [item["key"] for item in json.loads(rank("read"))["items"] if item["key"].split("@")[0] == key]
    assert shown != key
    return shown


def _views(rank, key: str) -> list[tuple[str, dict | None]]:
    """The ask's place and reason in the project's list and in the workspace's."""
    rows = [_row(rank.client.get(f"/api/attention/queue?view=activity{scope}").json(), key)
            for scope in ("&project_id=project", "")]
    return [(row["place"], row["place_reason"]) for row in rows]


def _due(db, key: str, day: str) -> None:  # noqa: F811
    ask_place.asker_due(db, "user", key, due=day, clear_due=False, asker_id="owner")
    db.commit()


def _his(db, key: str, place: str, until: str | None = None) -> None:  # noqa: F811
    """The person's side, written on an earlier day."""
    ask_place.person_move(db, "user", key, "later")
    db.execute("UPDATE ask_places SET person_place=?, person_until=?, person_set_at=? WHERE ask_key=?",
               (place, until, f"{_day(-3)}T10:00:00+00:00", key))
    db.commit()


# --- where a placed ask sits -------------------------------------------------------------------


def test_a_lead_sets_aside_every_kind_of_ask_the_same_in_both_lists(db, rank, ask):  # noqa: F811
    key = ask["key"]
    assert rank("place", key=_shown(rank, key), place="later", reason=WHY) == f"Placed: {key} is in Later."
    reason = {"by": "lead", "reason": "set_aside", "note": WHY, "written_by": "lead", "name": "Project lead"}
    assert _views(rank, key) == [("later", reason)] * 2
    # The plan row's own menu reads it on its own, and must offer Back to Today.
    menu = rank.client.get(f"/api/attention/places/nodes/{ask['node']}").json()["ask"]
    assert menu == {"key": key, "place": "later", "place_reason": reason}
    assert rank.sent == [("user", "project")]
    ask["answer"]()
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


def test_every_kind_of_ask_names_the_project_its_row_shows(db, rank, ask):  # noqa: F811
    from infra import config, held_replies
    from tools import action_drafts

    # Activity lists a draft only while its file is there.
    note = config.WORKSPACE / "drafts" / "note.eml"
    note.parent.mkdir(exist_ok=True)
    note.write_bytes(b"Subject: Hi\n\nHello")
    held = held_replies.hold(user_id="user", sender_thread_id="owner", recipient_thread_id="other",
                             text="Done.", via="tool", db=db)
    draft = action_drafts.create_draft("owner", "email", "drafts/note.eml", b"Subject: Hi\n\nHello", db=db)
    db.commit()
    rows = rank.client.get("/api/attention/queue?view=activity").json()["items"]
    assert {ask["key"], f"held-reply:{held['id']}", f"draft:{draft['draft_id']}"} == {row["key"] for row in rows}
    for row in rows:
        source = ask_place.probe(db, "user", row["key"])
        assert source.version and project_of(db, source) == row["source"]["project_id"] == "project"


def test_a_place_never_touches_the_order(db, rank):  # noqa: F811
    keys = [_task_ask(db)["key"] for _ in range(3)]
    items = [{"key": _shown(rank, key), "reason": f"Reason {n}"} for n, key in enumerate(keys)]
    assert rank("set", items=items).startswith("Ranked 3 for project")
    before = db.execute("SELECT * FROM activity_ranks ORDER BY item_key").fetchall()
    assert [row["item_key"] for row in before] == sorted(keys)
    rank("place", key=_shown(rank, keys[1]), place="later", reason=WHY)
    assert [tuple(row) for row in db.execute("SELECT * FROM activity_ranks ORDER BY item_key")] == [
        tuple(row) for row in before]


def test_a_later_with_a_day_says_when_the_ask_comes_back(db, rank):  # noqa: F811
    key = _task_ask(db)["key"]
    assert rank("place", key=_shown(rank, key), place="later", until=_day(9), reason=WHY) == (
        f"Placed: {key} is in Later until {_day(9)}.")
    _due(db, key, _day(12))
    assert rank("place", key=_shown(rank, key), place="later", until=_day(9), reason=WHY) == (
        f"Placed: {key} is in Later until {_day(12)}, its asker's date.")
    assert [place for place, _ in _views(rank, key)] == ["later", "later"]


def test_a_lead_brings_a_dated_ask_forward_and_takes_that_back(db, rank):  # noqa: F811
    key = _task_ask(db)["key"]
    _due(db, key, _day(12))
    assert rank("place", key=_shown(rank, key), place="today", reason="Blocks the release") == (
        f"Placed: {key} is in Today.")
    for place, reason in _views(rank, key):
        assert (place, reason["by"], reason["name"], reason["note"]) == (
            "today", "lead", "Project lead", "Blocks the release")
    assert rank("place", key=_shown(rank, key), place="clear") == (
        f"Cleared: {key} follows its other sides again (now in Later).")
    assert [(place, reason["by"]) for place, reason in _views(rank, key)] == [("later", "asker")] * 2
    assert rank("place", key=_shown(rank, key), place="clear").startswith("Cleared:")


def test_a_leads_note_is_never_stored_without_its_author(db, rank):  # noqa: F811
    """Whether a reader on a cloud model may see the note is judged by who wrote it."""
    key = _task_ask(db)["key"]

    def side():
        row = db.execute("SELECT lead_reason, lead_id FROM ask_places WHERE ask_key=?", (key,)).fetchone()
        return tuple(row) if row else (None, None)

    for place in ("later", "today"):
        rank("place", key=_shown(rank, key), place=place, reason=WHY)
        assert side() == (WHY, "lead")
    _due(db, key, _day(12))
    assert side() == (WHY, "lead")
    ask_place.person_move(db, "user", key, "later")
    assert side() == (WHY, "lead")
    ask_place.person_move(db, "user", key, None)
    assert side() == (WHY, "lead")
    rank("place", key=_shown(rank, key), place="clear")
    assert side() == (None, None)


def test_an_ask_its_own_agent_set_aside_stays_there(db, rank, ask):  # noqa: F811
    _due(db, ask["key"], _day(12))
    key = _shown(rank, ask["key"])
    _park(db, ask)
    version = ask_place.probe(db, "user", ask["key"]).version
    answer = rank("place", key=f"{key.split('@')[0]}@{version}", place="today", reason=WHY)
    assert answer == f"Placed: {ask['key']} stays in Later: its agent set this work aside."
    # Nothing is stored to act on the day its agent brings it back, on a judgment made before.
    assert db.execute("SELECT COUNT(*) FROM ask_places WHERE lead_place IS NOT NULL").fetchone()[0] == 0



def test_a_pull_up_its_agents_later_holds_back_still_ends_the_leads_own_later(db, rank):  # noqa: F811
    """The lead's last word was Today, so its older Later must not hold the ask once the agent is back on it."""
    asked = _task_ask(db)
    key = asked["key"]
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    _due(db, key, _day(12))
    _park(db, asked)
    shown = f"{key}@{ask_place.probe(db, 'user', key).version}"
    answer = rank("place", key=shown, place="today", reason=WHY)
    assert answer == f"Placed: {key} stays in Later: its agent set this work aside."
    _park(db, asked, later=False)
    ask_place.asker_due(db, "user", key, due=None, clear_due=True, asker_id="owner")
    db.commit()
    assert [place for place, _ in _views(rank, key)] == ["today", "today"]


# --- when a set-aside stops counting -----------------------------------------------------------


def test_a_changed_ask_is_read_again_before_and_returns_to_today_after(db, rank):  # noqa: F811
    ask_ = _task_ask(db)
    key, old = ask_["key"], _shown(rank, ask_["key"])

    def change(title: str) -> None:
        db.execute("UPDATE plan_nodes SET title=?, revision=revision+1 WHERE id=?", (title, ask_["node"]))
        db.commit()

    change("Sign both forms")
    answer = rank("place", key=old, place="later", reason=WHY)
    assert answer.startswith(f"Error: {key} changed since you read it. Read its page again, then place it. ")
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    assert [place for place, _ in _views(rank, key)] == ["later", "later"]
    change("Sign all three forms")
    assert _views(rank, key) == [("today", None)] * 2


def test_a_rewritten_decision_returns_to_today_and_a_reordered_one_stays(db, rank):  # noqa: F811
    key = _decision_ask(db)["key"]
    decision_id = key.partition(":")[2]

    def step(operation, **params) -> None:
        revision = decisions.read(decision_id, db=db)["revision"]
        operation(decision_id, expected_revision=revision, mutation_id=_id(), actor=AGENT,
                  provenance="test.lead", db=db, **params)
        db.commit()

    old = _shown(rank, key)
    rank("place", key=old, place="later", reason=WHY)
    step(decisions.reorder, order_key=3)
    assert _shown(rank, key) == old
    assert [place for place, _ in _views(rank, key)] == ["later", "later"]

    step(decisions.update, title="Which store, now that one is free?")
    step(decisions.parent_review)
    step(decisions.raise_to_user)
    assert _shown(rank, key) != old
    assert _views(rank, key) == [("today", None)] * 2


def test_a_lead_with_no_priorities_file_moves_nothing(db, rank):  # noqa: F811
    from prompts.ask_review import NO_PRIORITIES

    key = _task_ask(db)["key"]
    shown = _shown(rank, key)
    rank.priorities("lead").unlink()
    for to in ("later", "today", "clear"):
        assert rank("place", key=shown, place=to, reason=WHY if to != "clear" else None) == NO_PRIORITIES
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


def test_a_lead_whose_priorities_folder_is_closed_is_told_so_and_moves_nothing(db, rank):  # noqa: F811
    if os.geteuid() == 0:
        pytest.skip("root reads a closed folder")
    key = _task_ask(db)["key"]
    shown = _shown(rank, key)
    folder = rank.priorities("lead").parent
    folder.chmod(0)
    try:
        for to in ("later", "today", "clear"):
            assert rank("place", key=shown, place=to, reason=WHY if to != "clear" else None) == (
                "Error: a priorities file could not be opened. Nothing was changed. "
                "Leave the item where it is; the same call can be made again another time.")
    finally:
        folder.chmod(0o700)
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0


def test_a_lead_never_moves_a_draft_and_the_person_and_its_agent_still_do(db, rank):  # noqa: F811
    key = _draft(db)
    refused = f"Error: {key} is an email draft. Only the person or its own agent moves one. Leave it where it is."
    assert key in [item["key"] for item in json.loads(rank("read"))["items"]]  # ranked, with no version to place it by
    moves = (("later", WHY), ("today", "Blocks the release"), ("clear", None))
    for to, reason in moves:
        assert {rank("place", key=named, place=to, reason=reason) for named in (key, f"{key}@7c1e0b22")} == {refused}
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0 and rank.sent == []

    _due(db, key, _day(12))
    due = {"by": "asker", "reason": "due", "date": _day(12)}
    assert [(place, {name: reason[name] for name in due}) for place, reason in _views(rank, key)] == [("later", due)] * 2
    ask_place.person_move(db, "user", key, "later")
    db.commit()
    stored = [tuple(row) for row in db.execute("SELECT * FROM ask_places")]
    for to, reason in moves:
        assert {rank("place", key=named, place=to, reason=reason) for named in (key, f"{key}@7c1e0b22")} == {refused}
    assert [tuple(row) for row in db.execute("SELECT * FROM ask_places")] == stored
    assert [(place, reason["by"]) for place, reason in _views(rank, key)] == [("later", "person")] * 2


def test_a_move_never_opens_a_drafts_file(db, rank, unreadable_drafts):  # noqa: F811
    key, _ = _task_ask(db)["key"], _draft(db)
    shown = _shown(rank, key)
    unreadable_drafts()
    assert rank("place", key=shown, place="later", reason=WHY) == f"Placed: {key} is in Later."


def test_a_set_aside_ask_says_the_day_it_really_comes_back(db, rank):  # noqa: F811
    """Its asker's own day brings an ask back before its lead's, and holds it past an earlier one."""
    key = _task_ask(db)["key"]
    rank("place", key=_shown(rank, key), place="later", until=_day(20), reason=WHY)
    assert _views(rank, key)[0][1]["date"] == _day(20)
    _due(db, key, _day(5))
    assert [(place, reason["by"], reason["date"]) for place, reason in _views(rank, key)] == [
        ("later", "lead", _day(5))] * 2
    _due(db, key, _day(30))
    assert _views(rank, key)[0][1]["date"] == _day(30)


@pytest.mark.parametrize("his_day", [None, -2])
@pytest.mark.parametrize(("due", "dated"), [(None, None), *((due, dated) for due in (5, 20, 30) for dated in (-3, 0))])
@pytest.mark.parametrize("until", [None, 5, 20])
def test_the_day_shown_is_the_day_the_rules_bring_it_back(his_day, due, dated, until):
    """The row's date and the day agents are told are one day, whoever gave it and whenever."""
    from zoneinfo import ZoneInfo

    from plans import ask_place_rules as rules

    zone, today = ZoneInfo("UTC"), datetime.now(timezone.utc).date()
    row = {"lead_place": "later", "lead_until": until and _day(until), "lead_set_at": f"{_day(0)}T00:00:00+00:00",
           "lead_id": "lead", "lead_reason": WHY, "asker_due": due and _day(due),
           "asker_set_at": None if dated is None else f"{_day(dated)}T00:00:00+00:00",
           "person_place": his_day and "later", "person_until": his_day and _day(his_day),
           "person_set_at": his_day and f"{_day(-4)}T00:00:00+00:00"}
    lead = rules.LeadView(name="Project lead", current=True, marker_same=True)
    placed = rules.place_ask(row, today, zone, lead=lead)
    assert (placed.place, placed.by) == ("later", "lead")
    assert placed.date == rules.later_ends(row, today, zone, lead)


@pytest.mark.parametrize("reader,named", [("owner", False), ("lead", True)])
def test_an_asker_never_reads_the_name_of_a_lead_kept_from_it(db, rank, reader, named):  # noqa: F811
    """A Local only lead's title is its own words, so an asker on a cloud model reads what stands in for it."""
    key = _task_ask(db)["key"]
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    db.execute("UPDATE threads SET local_only=1 WHERE id='lead'")
    db.commit()
    lines = [ask_place.preview_due(db, "user", key, due=_day(12), clear_due=False, reader=reader),
             ask_place.asker_due(db, "user", key, due=_day(12), clear_due=False, asker_id="owner", reader=reader)]
    for line in lines:
        assert ("Project lead" in line) is named and ("Withheld: this chat is Local only." in line) is not named


def test_an_edit_that_dates_a_set_aside_ask_answers_as_its_own_agent_may_read(db, rank):  # noqa: F811
    from tests.test_ask_pile_journeys import _plan_op

    ask = _task_ask(db)
    rank("place", key=_shown(rank, ask["key"]), place="later", reason=WHY)
    db.execute("UPDATE threads SET local_only=1 WHERE id='lead'")
    db.commit()
    result = _plan_op(db, ask["plan"], "edit", {"node_id": ask["node"], "due": _day(12)}, AGENT)
    assert result.result["placement"] == (f"It waits in the person's Later until {_day(12)}: "
                                   "Withheld: this chat is Local only. set it aside.")


@pytest.mark.parametrize("by,named", [("owner", False), ("lead", True)])
def test_a_parent_dating_a_childs_decision_reads_only_what_it_may(db, rank, by, named):  # noqa: F811
    """The line goes to the chat that made the call, not to the child whose decision it is."""
    from tests.test_agent_later_asks import PlanActor, _draft_kwargs

    db.execute("UPDATE threads SET spawned_by='owner' WHERE id='lead'")
    child = PlanActor("lead", "user", "project")
    plan_id = service.ensure_plan("thread", "lead", db=db).id
    source = service.add_node(plan_id, kind="task", title="Pick a store", acceptance_criteria="Picked", db=db).id
    db.commit()
    common = dict(provenance="test.lead", db=db)
    decision = decisions.draft(plan_id, source_node_id=source, mutation_id=_id(), actor=child, **common,
                               **_draft_kwargs(title="Which store?")).result["decision"]
    for step in (decisions.parent_review, decisions.raise_to_user):
        decision = step(decision["id"], expected_revision=decision["revision"], mutation_id=_id(), actor=AGENT,
                        **common).result["decision"]
    db.commit()
    rank("place", key=_shown(rank, f"decision:{decision['id']}"), place="later", reason=WHY)
    db.execute("UPDATE threads SET local_only=1 WHERE id='lead'")
    db.commit()
    line = decisions.update(decision["id"], expected_revision=decision["revision"], mutation_id=_id(), due=_day(12),
                            actor=child if by == "lead" else AGENT, **common).result["placement"]
    assert ("Project lead" in line) is named and ("Withheld: this chat is Local only." in line) is not named


@pytest.mark.parametrize("gone", ["replaced", "paused"])
def test_a_lead_who_no_longer_leads_holds_nothing(db, rank, gone):  # noqa: F811
    key = _task_ask(db)["key"]
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    if gone == "replaced":
        db.execute("UPDATE projects SET conductor_thread_id='other' WHERE id='project'")
        db.commit()
    else:
        plan = service.ensure_plan("thread", "lead", db=db)
        mutate(plan.id, "pause", {"expected_revision": plan.revision}, actor=PERSON, provenance="test.lead",
               mutation_id=_id(), db=db)
        db.commit()
    assert _views(rank, key) == [("today", None)] * 2
    # The next write by anyone drops the spent side, so it can't return if that lead does.
    _due(db, key, _day(12))
    assert db.execute("SELECT lead_place, lead_id FROM ask_places").fetchone()[:] == (None, None)


def test_an_asker_who_dates_a_set_aside_ask_hears_who_set_it_aside(db, rank):  # noqa: F811
    key = _task_ask(db)["key"]
    rank("place", key=_shown(rank, key), place="later", reason=WHY)
    line = ask_place.asker_due(db, "user", key, due=_day(12), clear_due=False, asker_id="owner")
    assert line == f"It waits in the person's Later until {_day(12)}: Project lead set it aside."


# --- refusals: nothing written -----------------------------------------------------------------


HIS = "{key}: the person put this in {where} themselves, and their choice stands. Leave it where it is."


@pytest.mark.parametrize("to", ["later", "today", "clear"])
@pytest.mark.parametrize(("place", "until", "line"), [
    ("later", None, HIS), ("today", None, HIS), ("later", 5, HIS),
    ("later", 0, "{key}: the person asked to see this today, so it stays in Today until tomorrow. Leave it where it is."),
])
def test_the_persons_live_choice_stands(db, rank, to, place, until, line):  # noqa: F811
    key = _task_ask(db)["key"]
    _his(db, key, place, None if until is None else _day(until))
    day = datetime.now(timezone.utc).date() + timedelta(days=until or 0)
    where = "Today" if place == "today" else "Later" + (f" until {day:%b} {day.day}" if until else "")
    before = tuple(db.execute("SELECT * FROM ask_places").fetchone())
    assert rank("place", key=_shown(rank, key), place=to, reason=WHY) == "Error: " + line.format(key=key, where=where)
    assert tuple(db.execute("SELECT * FROM ask_places").fetchone()) == before and rank.sent == []


def test_once_his_day_has_passed_the_lead_may_place_it(db, rank):  # noqa: F811
    key = _task_ask(db)["key"]
    _his(db, key, "later", _day(-1))
    assert rank("place", key=_shown(rank, key), place="later", reason=WHY) == f"Placed: {key} is in Later."
    assert [place for place, _ in _views(rank, key)] == ["later", "later"]


@pytest.mark.parametrize("to", ["later", "today"])
@pytest.mark.parametrize("due", [0, -2])
def test_an_askers_date_that_has_come_keeps_the_ask_in_today(db, rank, to, due):  # noqa: F811
    key = _task_ask(db)["key"]
    _due(db, key, _day(due))
    assert rank("place", key=_shown(rank, key), place=to, reason=WHY) == (
        f"Error: {key} is due {_day(due)} from its asker, so it stays in Today. Leave it where it is.")


@pytest.mark.parametrize(("thread", "line"), [
    ("other", "Error: Project lead places asks in this scope, not you."),
    ("agent", "Error: Project lead places asks in this scope, not you."),
])
def test_only_the_lead_of_the_asks_own_project_places_it(db, rank, thread, line):  # noqa: F811
    key = _task_ask(db)["key"]
    assert rank("place", thread=thread, key=_shown(rank, key), place="later", reason=WHY) == line


def test_the_workspace_agent_places_asks_of_a_project_with_no_lead(db, rank):  # noqa: F811
    rank.priorities("agent")
    key = _task_ask(db)["key"]
    shown = _shown(rank, key)
    db.execute("UPDATE projects SET conductor_thread_id=NULL WHERE id='project'")
    db.commit()
    assert rank("place", thread="agent", key=shown, place="later", reason=WHY) == f"Placed: {key} is in Later."
    assert [(place, reason["name"]) for place, reason in _views(rank, key)] == [("later", "Workspace agent")] * 2


@pytest.mark.parametrize(("change", "line"), [
    ({"key": "bare"}, "{key} needs its version. Copy the key exactly as the page shows it, for example task:4f2a@7c1e0b22."),
    ({"key": None}, "place requires key, copied exactly as the page shows it."),
    ({"key": "nonsense"}, "Unknown key 'nonsense'. Copy the key exactly as the page shows it."),
    ({"place": "tomorrow"}, "place must be later, today or clear."),
    ({"until": 0}, "An until date must be after today. Leave it out to keep the ask in Later until your next review."),
    ({"until": 3, "place": "today"}, "An until date goes only with place later. Leave it out."),
    ({"until": "soon"}, "`until` must be a calendar day written YYYY-MM-DD, for example 2026-12-21."),
    ({"place": "today"}, "{key} has no date from its asker, so place today has nothing to bring forward. "
                         "To undo your own Later, use clear."),
    ({"reason": " "}, "Give '{key}' a reason written for the person."),
    ({"reason": "x" * 65}, "Reason for '{key}' exceeds 64 characters; shorten it."),
    ({"reason": "a\nb"}, "Reason for '{key}' must be one line."),
])
def test_a_malformed_place_says_what_to_do(db, rank, change, line):  # noqa: F811
    key = _task_ask(db)["key"]
    move = {"key": _shown(rank, key), "place": "later", "reason": WHY, **change}
    if move["key"] == "bare":
        move["key"] = key
    if isinstance(move.get("until"), int):
        move["until"] = _day(move["until"])
    assert rank("place", **move) == "Error: " + line.format(key=key)
    assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0 and rank.sent == []


@pytest.mark.parametrize("why", ["answered", "another person's"])
def test_an_ask_not_waiting_on_this_person_is_refused(db, rank, why):  # noqa: F811
    ask_ = _task_ask(db)
    shown = _shown(rank, ask_["key"])
    if why == "answered":
        ask_["answer"]()
    else:
        db.execute("UPDATE threads SET user_id='someone-else' WHERE id='owner'")
        db.commit()
    assert rank("place", key=shown, place="later", reason=WHY) == (
        f"Error: {ask_['key']} is no longer waiting on the person, so there's nothing to place.")


# --- cost --------------------------------------------------------------------------------------


def test_many_set_aside_asks_are_checked_in_one_read_each_for_versions_and_leads(db, rank):  # noqa: F811
    keys = [_task_ask(db)["key"] for _ in range(6)]
    shown = {item["key"].split("@")[0]: item["key"] for item in json.loads(rank("read"))["items"]}
    for key in keys:
        assert rank("place", key=shown[key], place="later", reason=WHY).startswith("Placed:")
    rows = [{"key": key, "kind": "task", "detail": {}, "source": {"project_id": "project"}} for key in keys]
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    try:
        ask_place_read.annotate(db, "user", rows)
    finally:
        db.set_trace_callback(None)
    assert [row["place"] for row in rows] == ["later"] * 6
    assert sum("n.acceptance_criteria" in sql for sql in statements) == 1
    assert sum("conductor_thread_id" in sql for sql in statements) == 1
    assert len(statements) <= 9, statements
