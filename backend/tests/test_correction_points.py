"""The counts and lists of corrections agents were asked to sort (``core.correction_points``)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.correction_learning import OUTCOME_EVENT, TRIAGE_EVENT
from core.correction_point_facts import point_key
from infra.database import get_db
from infra.outcome_events import retract_outcome_event
from plans import service
from tests import correction_points_fixtures as seed
from tests.correction_points_fixtures import PERSON, WRONG, counts, listed, subjects

NOTHING = {
    "since": None, "waiting": 0, "sorted_points": 0, "sorted_corrections": 0, "set_aside": 0, "any_recorded": False,
}
LISTS = ("waiting", "sorted", "set_aside")


@pytest.fixture
def db(isolated_db, tmp_path, monkeypatch):
    seed.use_workspace(monkeypatch, tmp_path)
    connection = get_db()
    seed.add_project(connection, "home")
    seed.add_project(connection, "elsewhere")
    seed.add_thread(connection, "agent", project="home")
    seed.add_thread(connection, "other", project="elsewhere")
    try:
        yield connection
    finally:
        connection.close()


def test_nothing_recorded_reads_as_nothing(db):
    assert counts(db) == NOTHING
    assert [listed(db, name) for name in LISTS] == [{"items": [], "next_offset": None}] * 3


def test_a_correction_no_agent_was_asked_about_is_recorded_but_does_not_wait(db):
    seed.message(db, "unasked", "agent", asked=False)

    assert counts(db) == {**NOTHING, "any_recorded": True}
    assert subjects(db, "waiting") == []


def test_what_the_person_wrote_that_was_no_correction_is_not_recorded(db):
    seed.message(db, "thanks", "agent", asked=False, label="not_correction")

    assert counts(db) == NOTHING


def test_one_sorted_point_leaves_waiting_and_set_aside_is_counted_apart(db):
    waiting = seed.message(db, "m1", "agent", "2026-10-01T09:00:00Z")
    both = seed.message(db, "m2", "agent", "2026-10-02T09:00:00Z")
    aside = seed.message(db, "m3", "agent", "2026-10-03T09:00:00Z")
    seed.sort(db, both, 1)
    seed.sort(db, both, 2)
    seed.sort(db, both, 3, tier="not_correction")
    seed.sort(db, aside, tier="not_correction")

    assert counts(db) == {
        "since": "2026-10-01T09:00:00Z", "waiting": 1, "sorted_points": 2, "sorted_corrections": 1, "set_aside": 2,
        "any_recorded": True,
    }
    assert subjects(db, "waiting") == [waiting]
    assert [(item["subject_key"], item["point"], item["points"]) for item in listed(db, "sorted")["items"]] == [
        (both, 1, 3), (both, 2, 3),
    ]
    assert [(item["subject_key"], item["point"], item["points"]) for item in listed(db, "set_aside")["items"]] == [
        (aside, 1, 1), (both, 3, 3),
    ]


def test_a_note_given_twice_is_one_correction_asked_at_the_first(db):
    subject = seed.message(db, "m1", "agent")
    seed.note(db, subject, "agent", "2026-10-05T09:00:00Z")

    assert counts(db)["waiting"] == 1
    assert counts(db)["since"] == seed.AT


def test_a_withdrawn_correction_is_nowhere(db):
    subject = seed.message(db, "m1", "agent")
    retract_outcome_event(db, f"correction:{subject}")

    assert counts(db) == NOTHING


def test_an_erased_sorting_is_not_shown_and_does_not_wait_again(db):
    erased = seed.message(db, "m1", "agent")
    seed.sort(db, erased)
    kept = seed.message(db, "m2", "agent")
    seed.sort(db, kept, 1)
    seed.sort(db, kept, 2)
    retract_outcome_event(db, point_key(TRIAGE_EVENT, erased, 1))
    retract_outcome_event(db, point_key(TRIAGE_EVENT, kept, 2))

    assert subjects(db, "waiting") == []
    assert [(item["subject_key"], item["point"], item["points"]) for item in listed(db, "sorted")["items"]] == [(kept, 1, 1)]
    assert (counts(db)["sorted_points"], counts(db)["sorted_corrections"]) == (1, 1)


def test_an_erased_ending_reads_as_no_ending(db):
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject)
    seed.close(db, subject, outcome="dropped", reason="It was a one-off.")
    retract_outcome_event(db, point_key(OUTCOME_EVENT, subject, 1))

    (item,) = listed(db, "sorted")["items"]
    assert (item["outcome"], item["outcome_reason"], item["instruction_file"]) == (None, None, None)


def _run(db, owner: str) -> tuple[str, str]:
    """A workflow run and one of its steps."""
    plan = service.ensure_plan("thread", owner, db=db)
    run = service.add_node(plan.id, kind="phase", title="Write the letter", acceptance_criteria="Sent",
                           workflow_ref="letter", workflow_version="v1", db=db).id
    step = service.add_node(plan.id, kind="task", title="Draft", acceptance_criteria="Done", parent_id=run,
                            workflow_step="draft", difficulty="routine", db=db).id
    return run, step


def test_a_sorted_point_carries_what_the_agent_recorded(db):
    task, step = _run(db, "agent")
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject, 1, about=[{"task_id": task, "step_id": step}, {"task_id": task}])
    seed.sort(db, subject, 2, tier="instruction", went_wrong=None)
    seed.close(db, subject, 1, outcome="instruction", instruction_file="projects/home/letters.md", reason="Not shown.")
    seed.close(db, subject, 2, outcome="dropped", reason="It was a one-off.")

    first, second = listed(db, "sorted")["items"]
    named = {"task_id": task, "title": "Write the letter", "private": False}
    assert first == {
        "subject_key": subject, "point": 1, "points": 2, "made_at": seed.AT, "agent_id": "agent",
        "agent_name": "agent title", "private": False,
        "source": {"kind": "message", "thread_id": "agent", "message_id": "m1", "seq": first["source"]["seq"]},
        "went_wrong": WRONG,
        "about": [{**named, "step_id": step, "step_title": "Draft"}, {**named, "step_id": None, "step_title": None}],
        "instruction_file": {"path": "projects/home/letters.md", "name": "letters.md", "private": False},
        "ending_file": None, "outcome": "instruction", "outcome_reason": None,
    }
    assert {key: second[key] for key in ("went_wrong", "about", "instruction_file", "outcome", "outcome_reason")} == {
        "went_wrong": None, "about": [], "instruction_file": None, "outcome": "dropped", "outcome_reason": "It was a one-off.",
    }


def test_a_record_from_before_points_is_point_one_with_nothing_said(db):
    subject = seed.message(db, "m1", "agent")
    seed.sort_before_points(db, subject)
    seed.sort(db, subject, 2)

    first, second = listed(db, "sorted")["items"]
    assert (first["point"], first["went_wrong"], first["about"], first["points"]) == (1, None, None, 2)
    assert (second["point"], second["went_wrong"], second["about"]) == (2, WRONG, [])


def test_a_waiting_correction_has_no_point_and_nothing_said(db):
    seed.message(db, "m1", "agent")

    (item,) = listed(db, "waiting")["items"]
    blank = ("point", "points", "went_wrong", "about", "instruction_file", "outcome", "outcome_reason")
    assert {key: item[key] for key in blank} == dict.fromkeys(blank)


def test_a_task_that_was_deleted_keeps_its_id_without_a_title(db):
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject, about=[{"task_id": "deleted-task"}])

    (item,) = listed(db, "sorted")["items"]
    assert item["about"] == [
        {"task_id": "deleted-task", "title": None, "step_id": None, "step_title": None, "private": False},
    ]


def test_finding_the_named_tasks_costs_the_same_however_many_tasks_there_are(db):
    task, _step = _run(db, "agent")
    seed.sort(db, seed.message(db, "m1", "agent"), about=[{"task_id": task}])

    def steps() -> int:
        """How many instructions the database ran for the page."""
        ran: list[None] = []
        db.set_progress_handler(lambda: ran.append(None), 1)
        try:
            (item,) = listed(db, "sorted")["items"]
        finally:
            db.set_progress_handler(None, 0)
        assert item["about"][0]["title"] is not None
        return len(ran)

    before = steps()
    plan = service.ensure_plan("thread", "other", db=db)
    for number in range(30):
        service.add_node(plan.id, kind="task", title=f"Unrelated {number}", acceptance_criteria="Done", db=db)
    assert steps() == before


def test_each_kind_of_source_says_what_opens_it(db, tmp_path):
    path = tmp_path / "projects" / "home" / "letter.md"
    letter = seed.document(db, "agent", path)
    seed.message(db, "m1", "agent", "2026-10-04T09:00:00Z")
    seed.chat_comment(db, "c1", "agent", "2026-10-03T09:00:00Z")
    seed.doc_comment(db, "d1", "agent", letter, "2026-10-02T09:00:00Z")
    seed.decision_answer(db, "decision", "agent", "2026-10-01T09:00:00Z")

    sources = [item["source"] for item in listed(db, "waiting")["items"]]
    for source in sources[:2]:
        source.pop("seq")
    assert sources == [
        {"kind": "message", "thread_id": "agent", "message_id": "m1"},
        {"kind": "chat_comment", "thread_id": "agent", "message_id": "sent-c1", "comment_id": "c1"},
        {"kind": "doc_comment", "thread_id": "agent", "artifact_id": letter, "external_id": str(path),
         "path": str(path), "title": "Supplier letter", "comment_id": "d1"},
        {"kind": "decision_answer", "thread_id": "agent", "artifact_id": "identity-decision", "external_id": "decision",
         "title": "Which supplier"},
    ]


def test_an_answer_given_again_keeps_the_time_its_agent_was_asked(db):
    subject = seed.decision_answer(db, "decision", "agent", "2026-10-01T09:00:00Z")
    (before,) = listed(db, "waiting")["items"]
    db.execute("UPDATE context_change_journal SET created_at='2026-10-01T09:00:07Z'")
    seed.answer_again(db, "decision", "2026-10-09T09:00:00Z")

    (after,) = listed(db, "waiting")["items"]
    assert (before["made_at"], after["made_at"]) == ("2026-10-01T09:00:00Z", "2026-10-01T09:00:07Z")
    assert after["subject_key"] == subject


def test_pages_follow_newest_first_across_stored_time_forms_and_end(db):
    for number, at in enumerate(("2026-10-01T09:00:00Z", "2026-10-03 09:00:00", "2026-10-02T09:00:00+00:00")):
        seed.sort(db, seed.message(db, f"m{number}", "agent", at), 1)
        seed.sort(db, f"message:m{number}", 2)

    pages, offset = [], 0
    while offset is not None:
        page = listed(db, "sorted", limit=4, offset=offset)
        pages.append([(item["subject_key"], item["point"]) for item in page["items"]])
        offset = page["next_offset"]
    assert pages == [
        [("message:m1", 1), ("message:m1", 2), ("message:m2", 1), ("message:m2", 2)],
        [("message:m0", 1), ("message:m0", 2)],
    ]


def test_project_and_agent_filters_hold_and_a_worker_belongs_to_its_agent(db):
    seed.add_thread(db, "worker", parent="agent")
    here, workers, there = (seed.message(db, thread, thread) for thread in ("agent", "worker", "other"))

    assert set(subjects(db, "waiting")) == {here, workers, there}
    assert set(subjects(db, "waiting", project="home")) == {here, workers}
    assert set(subjects(db, "waiting", project="home", agent="agent")) == {here, workers}
    assert counts(db, project="elsewhere")["waiting"] == 1


def test_another_persons_corrections_never_appear(db):
    seed.add_thread(db, "theirs", user="someone-else")
    waiting, done = (seed.message(db, name, "theirs") for name in ("t1", "t2"))
    seed.sort(db, done, 1)
    seed.sort(db, done, 2, tier="not_correction")

    assert counts(db) == NOTHING
    assert [subjects(db, name) for name in LISTS] == [[], [], []]
    assert subjects(db, "waiting", user="someone-else") == [waiting]


def _client(user: dict) -> TestClient:
    from api import measurement

    app = FastAPI()
    app.include_router(measurement.router)
    app.dependency_overrides[measurement.require_user] = lambda: user
    return TestClient(app)


ROUTE = "/api/measurement/corrected-mistakes"
SCOPE = {"project": "all", "agent": "none"}


def test_the_routes_serve_the_counts_and_one_list(db):
    seed.sort(db, seed.message(db, "m1", "agent"))
    db.commit()
    client = _client({"id": PERSON, "token_kind": "session"})

    assert client.get(ROUTE, params=SCOPE).json() == counts(db)
    page = client.get(f"{ROUTE}/list", params={**SCOPE, "list": "sorted", "limit": 6})
    assert page.json() == listed(db, "sorted", limit=6)
    assert client.get(ROUTE, params={**SCOPE, "project": "unknown"}).status_code == 404


PERIOD = {"period": "2026-09-28", "grain": "weeks", "timezone": "UTC"}
GROUP = {"list": "sorted", "breakdown": "cause", "group": "miss"}


def test_the_list_route_serves_a_group_and_a_period(db):
    subject = seed.message(db, "m1", "agent")
    seed.sort(db, subject)
    db.commit()
    client = _client({"id": PERSON, "token_kind": "session"})
    for asked in (GROUP, PERIOD):
        page = client.get(f"{ROUTE}/list", params={**SCOPE, **asked})
        assert (page.status_code, [item["subject_key"] for item in page.json()["items"]]) == (200, [subject])


@pytest.mark.parametrize("asked", [
    {}, {**GROUP, "list": "waiting"}, {**GROUP, "breakdown": "size"}, {"list": "sorted", "breakdown": "cause"}, {"list": "sorted", "group": "miss"},
    {"breakdown": "cause", "group": "miss"}, {**PERIOD, "list": "sorted"}, {**PERIOD, **GROUP}, {"period": "2026-09-28"},
    {"period": "2026-09-28", "grain": "weeks"}, {**PERIOD, "timezone": "Nowhere/Town"}, {**PERIOD, "period": "last week"},
])
def test_the_list_route_refuses_an_ask_it_would_have_to_guess_at(db, asked):
    client = _client({"id": PERSON, "token_kind": "session"})
    assert client.get(f"{ROUTE}/list", params={**SCOPE, **asked}).status_code == 422


def test_the_list_is_only_for_the_signed_in_person(db):
    client = _client({"id": PERSON, "token_kind": "delegate"})

    assert client.get(ROUTE, params=SCOPE).status_code == 200
    assert client.get(f"{ROUTE}/list", params={**SCOPE, "list": "sorted"}).status_code == 403


@pytest.mark.parametrize("bad", [{"list": "all"}, {"limit": 0}, {"limit": 201}, {"offset": -1}])
def test_a_list_outside_its_bounds_is_refused(db, bad):
    client = _client({"id": PERSON, "token_kind": "session"})

    assert client.get(f"{ROUTE}/list", params={**SCOPE, "list": "sorted", **bad}).status_code == 422
