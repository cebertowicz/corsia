"""measure_sync: declaration validation, versioning and the can_decide sync test.

Workflow files here sync for an owner given directly; ``test_measure_ownership`` resolves owners
from real effective skills.
"""
from __future__ import annotations

import ast
import json
import sqlite3
from pathlib import Path

import pytest

from infra.measure_registry import REGISTRY, WorkflowOwner, sync
from infra.measure_validation import STAMPED_ATTRIBUTES
from infra.outcome_event_attributes import AttributeSpec
from infra.outcome_events_schema import OUTCOME_EVENTS_SCHEMA_SQL

FIXTURES = Path(__file__).parent / "fixtures" / "measures"
OWNER = "agent-qg"
NOW_TS = "2026-01-01T12:00:00+00:00"

MEASURES = """
schema: corsia.measures/1
namespace: mail
# agent-level declaration: no workflow
events:
  mail.triaged:
    attributes:
      message_ref: id
      action: {enum: [replied, archived]}
    dedupe: [message_ref, run_id]
kpis:
  replied_share:
    title: Triaged mail answered
    unit: percent
    better: higher
    formula: share
    num: {event: mail.triaged, attr: action, values: [replied]}
    min_n: 20
"""

# A workflow file whose KPIs the tests vary; the event corroborates, so only the named gate fails.
SMALL = """schema: corsia.measures/1
namespace: qa
{header}events:
  qa.done:
    attributes: {{pr: id, verdict: {{enum: [pass, block]}}, cost: num}}
    dedupe: [pr, run_id]
{corroborate}kpis:
{kpis}
"""
GOOD_KPI = "  rate:\n    {body}\n"


def own(agent: str) -> str:
    """The one path an agent-level measures.yaml may sync from."""
    return f"/ws/.threads/{agent}/measures.yaml"


def db() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.executescript(OUTCOME_EVENTS_SCHEMA_SQL)
    REGISTRY.rebuild(connection)
    return connection


def skill_file(tmp_path: Path, text: str) -> str:
    """Write a workflow skill dir with measures.yaml beside its SKILL.md."""
    folder = tmp_path / ".threads" / OWNER / "skills" / "llm-pr-review"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text("---\nname: llm-pr-review\n---\n")
    (folder / "measures.yaml").write_text(text)
    return str(folder / "measures.yaml")


def owned(path: str, owner: str = OWNER) -> dict[str, WorkflowOwner]:
    """The caller's effective workflows: llm-pr-review, in ``path``'s folder, owned by ``owner``."""
    return {"llm-pr-review": WorkflowOwner(Path(path).parent, owner)}


def sync_skill(connection: sqlite3.Connection, path: str, text: str, *, agent: str = OWNER) -> dict:
    return sync(connection, owner_thread_id=agent, path=path, text=text, workflows=owned(path))


def small(kpi_lines: str, *, workflow: bool = True, corroborate: bool = True, extra: str = "") -> str:
    header = ("workflow: llm-pr-review\n" if workflow else "") + extra
    kpis = "".join(f"  {line}\n" if line.strip() else "\n" for line in kpi_lines.strip("\n").splitlines())
    return SMALL.format(header=header, corroborate="    corroborate: plan_node\n" if corroborate else "", kpis=kpis.rstrip("\n"))


def refused(tmp_path: Path, text: str) -> str:
    path = skill_file(tmp_path, text)
    with pytest.raises(ValueError) as caught:
        sync_skill(db(), path, text)
    return str(caught.value)


def test_a_kpi_formula_the_evaluator_lacks_is_refused(tmp_path: Path) -> None:
    text = small("mean:\n  title: Mean\n  unit: count\n  better: higher\n  formula: mean\n  num: {event: qa.done}\n  min_n: 1")
    message = refused(tmp_path, text)
    assert 'formula "mean" is not one of count, ratio, rate_per_run, share, percentile' in message


def test_a_kpi_without_a_formula_is_refused(tmp_path: Path) -> None:
    text = small("nameless:\n  title: Nameless\n  unit: count\n  better: higher\n  num: {event: qa.done}\n  min_n: 1")
    assert "kpi nameless has no formula; add one of count, ratio, rate_per_run, share, percentile, level as its formula." in refused(tmp_path, text)


def test_a_kpi_missing_a_field_its_formula_reads_is_refused(tmp_path: Path) -> None:
    ratio = small("half:\n  title: Half\n  unit: ratio\n  better: higher\n  formula: ratio\n  num: {event: qa.done}\n  min_n: 1")
    assert "kpi half formula ratio needs den; add it." in refused(tmp_path, ratio)
    share = small("mix:\n  title: Mix\n  unit: percent\n  better: higher\n  formula: share\n  num: {event: qa.done}")
    assert "kpi mix formula share needs min_n, num.attr, num.values; add them." in refused(tmp_path, share)


def deciding(extra: str = "", *, name: str = "rate") -> str:
    return (
        f"{name}:\n  title: Rate\n  unit: percent\n  better: higher\n  formula: share\n"
        f"  num: {{event: qa.done, attr: verdict, values: [pass]}}\n  min_n: 20\n"
        f"  target: 0.9\n  review: 0.8\n  can_decide: true\n{extra}"
    )


def test_sync_then_unchanged_resync_and_changed_version() -> None:
    connection = db()
    first = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    assert [item["status"] for item in first["items"]] == ["added", "added"]
    again = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    assert [item["status"] for item in again["items"]] == ["unchanged", "unchanged"]
    changed = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES.replace("min_n: 20", "min_n: 30"))
    assert [item["status"] for item in changed["items"]] == ["unchanged", "changed v1→v2"]


def test_a_namespace_another_live_agent_holds_is_refused() -> None:
    connection = db()
    connection.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, lifecycle_state TEXT, archived_reason TEXT)")
    connection.execute("INSERT INTO threads VALUES ('agent-a','active',NULL)")
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    with pytest.raises(ValueError, match=r'Namespace "mail" belongs to another agent \(thread agent-a\); you own no namespace yet'):
        sync(connection, owner_thread_id="agent-b", path=own("agent-b"), text=MEASURES)


def test_event_declarations_stay_in_their_namespace_and_use_a_known_mode(tmp_path: Path) -> None:
    outside_namespace = MEASURES.replace("mail.triaged", "other.triaged")
    assert "event other.triaged is outside namespace mail" in refused(tmp_path, outside_namespace)
    invalid_use = MEASURES.replace("    dedupe: [message_ref, run_id]", "    dedupe: [message_ref, run_id]\n    use: wake")
    assert "event mail.triaged use must be record, route or both" in refused(tmp_path, invalid_use)


@pytest.mark.parametrize("use", ["route", "both"])
def test_a_routed_event_refuses_a_login_and_carries_a_num(use: str) -> None:
    routed = MEASURES.replace("    dedupe: [message_ref, run_id]", f"    dedupe: [message_ref, run_id]\n    use: {use}")
    with_num = routed.replace("      message_ref: id\n", "      message_ref: id\n      cost_usd: num\n")
    sync(db(), owner_thread_id="agent-a", path=own("agent-a"), text=with_num)
    with_login = routed.replace("      message_ref: id\n", "      message_ref: id\n      sender: login\n")
    with pytest.raises(ValueError, match=f'is use: {use}, so attribute sender cannot be "login"'):
        sync(db(), owner_thread_id="agent-a", path=own("agent-a"), text=with_login)


def test_qg_declaration_copy_syncs_with_version_attr_can_decide_and_decides_as(tmp_path: Path) -> None:
    text = (FIXTURES / "qg_measures.yaml").read_text()
    path = skill_file(tmp_path, text)
    connection = db()
    result = sync_skill(connection, path, text)
    statuses = {item["name"]: item["status"] for item in result["items"]}
    assert statuses["qa.review.completed"] == statuses["block_precision"] == statuses["review_cost_per_pr"] == "added"
    assert {item["status"] for item in result["items"]} == {"added"} and len(result["items"]) == 6 + 7 + 11
    REGISTRY.rebuild(connection)  # a restart rebuilds the same declarations from the database
    assert REGISTRY.ensure_loaded(connection).namespaces_of(OWNER) == ["qa"] and "qa.escape.found" in REGISTRY.events
    again = sync_skill(connection, path, text)
    assert {item["status"] for item in again["items"]} == {"unchanged"}


def test_version_attr_needs_an_owned_workflow_with_the_prescribed_text(tmp_path: Path) -> None:
    text = small(deciding(), workflow=False, extra="version_attr: pr\n").replace("can_decide: true\n", "can_decide: false\n")
    message = refused(tmp_path, text)
    line = text.splitlines().index("version_attr: pr") + 1
    assert message == f"measures.yaml line {line}: version_attr is allowed only in a file that names a workflow you own. Add workflow: <name>, or remove version_attr."


def test_version_attr_must_name_a_declared_id_attribute(tmp_path: Path) -> None:
    assert "version_attr nope must name an id attribute declared on an event" in refused(tmp_path, small(deciding(), extra="version_attr: nope\n"))
    assert "version_attr verdict must name an id attribute" in refused(tmp_path, small(deciding(), extra="version_attr: verdict\n"))
    path = skill_file(tmp_path, small(deciding(), extra="version_attr: pr\n"))
    assert sync_skill(db(), path, Path(path).read_text())["namespace"] == "qa"


def test_decides_as_needs_can_decide_and_a_known_value(tmp_path: Path) -> None:
    text = small(deciding().replace("  can_decide: true\n", "") + "  decides_as: spend\n")
    message = refused(tmp_path, text)
    expected_line = text.splitlines().index("    decides_as: spend") + 1
    assert message == f"measures.yaml line {expected_line}: kpi rate decides_as needs can_decide: true. Add can_decide: true, or remove decides_as."
    assert 'kpi rate decides_as "cost" is not one of quality, spend. Use quality or spend.' in refused(tmp_path, small(deciding("  decides_as: cost\n")))


def test_can_decide_must_be_a_boolean(tmp_path: Path) -> None:
    assert "kpi rate can_decide must be true or false" in refused(tmp_path, small(deciding().replace("can_decide: true", "can_decide: yes please")))


def test_can_decide_check_1_needs_target_and_review(tmp_path: Path) -> None:
    no_review = refused(tmp_path, small(deciding().replace("  review: 0.8\n", "")))
    assert "kpi rate can_decide: true needs target and review; review is missing. Add review: <value>, or set can_decide: false." in no_review
    neither = refused(tmp_path, small(deciding().replace("  target: 0.9\n  review: 0.8\n", "")))
    assert "needs target and review; target and review are missing. Add target: <value>, review: <value>, or set can_decide: false." in neither
    zero = small(deciding().replace("target: 0.9", "target: 0").replace("review: 0.8", "review: 0"))
    path = skill_file(tmp_path, zero)
    sync_skill(db(), path, zero)  # a zero target is a value, not a missing field


def test_can_decide_check_2_needs_a_workflow_version(tmp_path: Path) -> None:
    carrying = "kpi rate can_decide: true needs a KPI that can carry a workflow version (no operand anchors on a workflow event). Add match … anchor: true on a workflow event, or set can_decide: false."
    assert carrying in refused(tmp_path, small(deciding(), workflow=False))
    foreign = deciding().replace("event: qa.done, attr: verdict, values: [pass]", "event: github.pr.merged, attr: verdict, values: [pass]")
    assert carrying in refused(tmp_path, small(foreign))
    anchored = deciding().replace("event: qa.done, attr: verdict, values: [pass]", "event: github.pr.merged, attr: verdict, values: [pass], match: [{event: qa.done, on: pr, mode: exists, anchor: true}]")
    text = small(anchored, corroborate=False)  # a platform numerator, versioned through the anchor on a file event
    path = skill_file(tmp_path, text)
    sync_skill(db(), path, text)


def test_can_decide_check_3_needs_an_independent_basis(tmp_path: Path) -> None:
    basis = "kpi rate can_decide: true needs a numerator that a CORSIA emitter writes, that declares corroborate, or a KPI that declares coverage (so another agent's audit can label it). Add coverage: {of: …, by: …}, add corroborate to the event, or set can_decide: false."
    assert basis in refused(tmp_path, small(deciding(), corroborate=False))
    covered = small(deciding("  coverage: {of: {event: qa.done}, by: run_id}\n"), corroborate=False)
    path = skill_file(tmp_path, covered)
    sync_skill(db(), path, covered)  # check 3(c): a coverage line makes it auditable


def test_can_decide_check_4_allows_two_quality_kpis_per_workflow(tmp_path: Path) -> None:
    three = small(deciding(name="first") + deciding(name="second") + deciding(name="third"))
    message = refused(tmp_path, three)
    line = max(i for i, row in enumerate(three.splitlines(), 1) if "can_decide: true" in row)
    assert f"measures.yaml line {line}: kpi third can_decide: true with decides_as quality is the third in workflow llm-pr-review; a workflow may have two. Set can_decide: false on one, or set decides_as: spend if it measures cost." == message
    spend = small(deciding(name="first") + deciding(name="second") + deciding("  decides_as: spend\n", name="third"))
    path = skill_file(tmp_path, spend)
    sync_skill(db(), path, spend)


ALERTED_KPI = "alerted:\n  title: Alerted\n  unit: count\n  better: higher\n  formula: count\n  num: {event: qa.done}\n  min_n: 1\n  review: 5\n  alert: wake\n"


def test_a_kpi_with_an_unknown_field_is_refused(tmp_path: Path) -> None:
    text = small(ALERTED_KPI.replace("alert: wake\n", "alert: wake\n  colour: blue\n"))
    message = refused(tmp_path, text)
    line = text.splitlines().index("    colour: blue") + 1
    use = "title, unit, better, formula, num, den, min_n, coverage, target, review, settle_days, alert, can_decide or decides_as"
    assert message == f"measures.yaml line {line}: kpi alerted has an unknown field colour; use {use}."


def test_a_kpi_alert_outside_wake_digest_off_is_refused(tmp_path: Path) -> None:
    text = small(ALERTED_KPI.replace("alert: wake\n", "alert: wakeup\n"))
    message = refused(tmp_path, text)
    line = text.splitlines().index("    alert: wakeup") + 1
    assert message == f"measures.yaml line {line}: kpi alerted alert 'wakeup' is not one of wake, digest, off. Use wake, digest or off."


def test_a_kpi_better_outside_higher_lower_is_refused(tmp_path: Path) -> None:
    text = small(ALERTED_KPI.replace("better: higher", "better: lower_is_better"))
    message = refused(tmp_path, text)
    line = text.splitlines().index("    better: lower_is_better") + 1
    assert message == f"measures.yaml line {line}: kpi alerted better 'lower_is_better' is not one of higher, lower. Use higher or lower."


@pytest.mark.parametrize("review, shown", [('"120"', "'120'"), ("false", "False"), (".nan", "nan"), (".inf", "inf")])
def test_a_kpi_review_must_be_a_finite_number(tmp_path: Path, review: str, shown: str) -> None:
    text = small(ALERTED_KPI.replace("review: 5", f"review: {review}"))
    message = refused(tmp_path, text)
    line = text.splitlines().index(f"    review: {review}") + 1
    assert message == f"measures.yaml line {line}: kpi alerted review {shown} is not a finite number. Use a number, or remove review."


def test_a_kpi_alert_wake_or_digest_without_review_or_better_is_refused(tmp_path: Path) -> None:
    text = small(ALERTED_KPI.replace("  review: 5\n", ""))
    no_review = refused(tmp_path, text)
    line = text.splitlines().index("  alerted:") + 1
    assert no_review == f"measures.yaml line {line}: kpi alerted has alert: wake but no review line. Add review: <value>, or set alert: off."
    digest = small(ALERTED_KPI.replace("alert: wake\n", "alert: digest\n").replace("  review: 5\n", ""))
    assert "kpi alerted has alert: digest but no review line. Add review: <value>, or set alert: off." in refused(tmp_path, digest)
    no_better = small(ALERTED_KPI.replace("  better: higher\n", ""))
    assert "kpi alerted has alert: wake but no better line. Add better: <value>, or set alert: off." in refused(tmp_path, no_better)


def test_a_kpi_field_that_is_a_list_or_dict_is_refused_without_raising(tmp_path: Path) -> None:
    alert = refused(tmp_path, small(ALERTED_KPI.replace("alert: wake", "alert: [wake]")))
    assert "kpi alerted alert ['wake'] is not one of wake, digest, off. Use wake, digest or off." in alert
    better = refused(tmp_path, small(ALERTED_KPI.replace("better: higher", "better: {way: down}")))
    assert "kpi alerted better {'way': 'down'} is not one of higher, lower. Use higher or lower." in better


def test_valid_alert_kpis_and_kpis_without_alert_sync(tmp_path: Path) -> None:
    for kpi in (
        ALERTED_KPI,
        ALERTED_KPI.replace("alert: wake\n", "alert: off\n").replace("  review: 5\n", ""),
        ALERTED_KPI.replace("  review: 5\n", "").replace("  better: higher\n", "").replace("alert: wake\n", ""),
    ):
        text = small(kpi)
        path = skill_file(tmp_path, text)
        assert sync_skill(db(), path, text)["namespace"] == "qa"


def test_a_name_left_out_of_the_resynced_file_is_removed_and_no_longer_admitted() -> None:
    from infra.measure_admission import admit

    wider = MEASURES.replace("kpis:", "  mail.sorted:\n    attributes: {message_ref: id}\n    dedupe: [message_ref]\nkpis:")
    connection = db()
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=wider)
    assert admit(connection, source="agent", provenance="agent_recorded", owner_thread_id="agent-a", event_name="mail.sorted", attributes={"message_ref": "m1"}).refusal is None
    left_out = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    assert {item["name"]: item["status"] for item in left_out["items"]} == {"mail.triaged": "unchanged", "replied_share": "unchanged", "mail.sorted": "removed"}
    refused = admit(connection, source="agent", provenance="agent_recorded", owner_thread_id="agent-a", event_name="mail.sorted", attributes={"message_ref": "m2"})
    assert refused.refusal and "is not declared in your measures.yaml" in refused.refusal
    assert connection.execute("SELECT count(*) FROM outcome_events WHERE event_name='mail.sorted'").fetchone()[0] == 1  # old rows stay readable
    assert [version for (version,) in connection.execute("SELECT version FROM measure_definitions WHERE name='mail.sorted' ORDER BY version")] == [1, 2]
    again = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    assert [item["status"] for item in again["items"]] == ["unchanged", "unchanged"]  # a retired name is reported once
    back = sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=wider)
    assert {item["name"]: item["status"] for item in back["items"]}["mail.sorted"] == "added"
    assert admit(connection, source="agent", provenance="agent_recorded", owner_thread_id="agent-a", event_name="mail.sorted", attributes={"message_ref": "m3"}).refusal is None


def test_a_name_synced_from_another_file_is_not_removed_by_this_one(tmp_path: Path) -> None:
    connection = db()
    sync(connection, owner_thread_id=OWNER, path=own(OWNER), text=MEASURES)
    other = MEASURES.replace("# agent-level declaration: no workflow", "workflow: llm-pr-review").replace("mail.triaged", "mail.other").replace("replied_share", "other_share")
    result = sync_skill(connection, skill_file(tmp_path, other), other)
    assert all(item["status"] == "added" for item in result["items"])
    assert "mail.triaged" in REGISTRY.events and "mail.other" in REGISTRY.events


def moved_skill(tmp_path: Path, name: str, text: str) -> str:
    """A workflow file at ``tmp_path/<name>/measures.yaml``, beside its SKILL.md."""
    folder = tmp_path / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    (folder / "measures.yaml").write_text(text)
    return str(folder / "measures.yaml")


MOVED_KPI = "rate:\n  title: Rate\n  unit: count\n  better: higher\n  formula: count\n  num: {event: qa.done}\n  min_n: 1"
MOVED_TEXT = small(MOVED_KPI)


def test_a_moved_file_syncs_a_new_version_from_its_new_path(tmp_path: Path) -> None:
    connection = db()
    old = moved_skill(tmp_path, "llm-pr-review", MOVED_TEXT)
    assert {item["status"] for item in sync_skill(connection, old, MOVED_TEXT)["items"]} == {"added"}
    Path(old).parent.rename(tmp_path / "llm-pr-review-v2")  # the folder, file and all, moves
    new = str(tmp_path / "llm-pr-review-v2" / "measures.yaml")
    moved = sync_skill(connection, new, MOVED_TEXT)
    assert {item["status"] for item in moved["items"]} == {"moved v1→v2"}
    rows = connection.execute(
        "SELECT version,spec_json,file_path,file_sha256,removed FROM measure_definitions WHERE name='rate' ORDER BY version"
    ).fetchall()
    assert [row[0] for row in rows] == [1, 2]
    assert rows[0][2] == old and rows[0][4] == 0  # the older row keeps its old path, untouched
    assert (rows[1][1], rows[1][2], rows[1][3], rows[1][4]) == (rows[0][1], new, rows[0][3], 0)
    again = sync_skill(connection, new, MOVED_TEXT)
    assert {item["status"] for item in again["items"]} == {"unchanged"}
    assert connection.execute("SELECT count(*) FROM measure_definitions WHERE name='rate'").fetchone()[0] == 2


@pytest.mark.parametrize("agent_level", [False, True])
def test_the_same_content_from_a_second_path_is_unchanged_while_the_first_file_is_still_the_agents(tmp_path: Path, agent_level: bool) -> None:
    connection = db()
    if agent_level:
        (tmp_path / ".threads").mkdir()
        first = moved_skill(tmp_path / ".threads", OWNER, small(MOVED_KPI, workflow=False))
        sync(connection, owner_thread_id=OWNER, path=first, text=small(MOVED_KPI, workflow=False))
    else:
        first = moved_skill(tmp_path, "llm-pr-review", MOVED_TEXT)
        sync_skill(connection, first, MOVED_TEXT)
    copy = moved_skill(tmp_path, "llm-pr-review-copy", MOVED_TEXT)
    both = {**owned(copy), "the-first": WorkflowOwner(Path(first).parent, OWNER)}
    result = sync(connection, owner_thread_id=OWNER, path=copy, text=MOVED_TEXT, workflows=owned(copy) if agent_level else both)
    assert {item["status"] for item in result["items"]} == {"unchanged"}
    assert connection.execute("SELECT count(*) FROM measure_definitions WHERE name='rate'").fetchone()[0] == 1


def test_a_moved_workflow_file_is_attributed_again_and_carries_version_attr(tmp_path: Path, monkeypatch) -> None:
    from core import agent_kpi_read

    connection = db()
    text = small("rate:\n  title: Rate\n  unit: count\n  better: higher\n  formula: count\n  num: {event: qa.done}\n  min_n: 1",
                 extra="version_attr: pr\n")
    old = moved_skill(tmp_path, "llm-pr-review", text)
    sync_skill(connection, old, text)
    Path(old).parent.rename(tmp_path / "llm-pr-review-v2")  # the folder, file and all, moves
    new = str(tmp_path / "llm-pr-review-v2" / "measures.yaml")
    sync_skill(connection, new, text)
    monkeypatch.setattr(agent_kpi_read, "thread_workflow_owners",
                        lambda _owner, _db: {"llm-pr-review": WorkflowOwner(tmp_path / "llm-pr-review-v2", OWNER)})
    rows = agent_kpi_read.definitions(connection, OWNER)
    assert len(rows) == 2 and {row["workflow"] for row in rows} == {"llm-pr-review"}
    assert all(row["version_attr"] == "pr" for row in rows)  # the update after the insert stamps the new row


def test_the_removal_row_keeps_the_prior_spec_with_removed_set_and_rebuild_skips_it() -> None:
    wider = MEASURES.replace("kpis:", "  mail.sorted:\n    attributes: {message_ref: id}\n    dedupe: [message_ref]\nkpis:")
    connection = db()
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=wider)
    before = connection.execute("SELECT spec_json FROM measure_definitions WHERE name='mail.sorted' AND version=1").fetchone()[0]
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    versions = connection.execute("SELECT version, spec_json, removed FROM measure_definitions WHERE name='mail.sorted' ORDER BY version").fetchall()
    assert versions == [(1, before, 0), (2, before, 1)]
    REGISTRY.rebuild(connection)
    assert "mail.sorted" not in REGISTRY.events and "mail.triaged" in REGISTRY.events


@pytest.mark.parametrize("name", STAMPED_ATTRIBUTES)
def test_one_stamped_set_governs_the_file_the_registry_and_admission(name: str) -> None:
    from infra.measure_admission import admit

    declaring = MEASURES.replace("message_ref: id", f"message_ref: id\n      {name}: id")
    with pytest.raises(ValueError, match=f"attribute {name} is reserved; the server stamps it"):
        sync(db(), owner_thread_id="agent-a", path=own("agent-a"), text=declaring)
    connection = db()
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    assert all(name in event.specs for event in REGISTRY.events.values())  # the registry gives every event a spec for it
    admitted = admit(connection, source="agent", provenance="agent_recorded", owner_thread_id="agent-a", event_name="mail.triaged", attributes={"message_ref": "m1", "action": "replied", name: "forged"}, run_id="r")
    assert any(f'attribute "{name}" is stamped by the server' in note for note in admitted.notes)  # admission removes the emitter's value
    assert json.loads(connection.execute("SELECT attributes FROM outcome_events").fetchone()[0]).get(name) != "forged"


def test_kept_attributes_do_not_depend_on_whether_the_registry_is_loaded() -> None:
    from infra import outcome_event_attributes
    from infra.outcome_event_attributes import filter_attributes
    from infra.outcome_events import record_outcome_event

    tree = ast.parse(Path(outcome_event_attributes.__file__).read_text())
    assert "infra.measure_registry" not in {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    specs = {"message_ref": AttributeSpec("id")}
    connection = db()
    for loaded in (False, True):
        REGISTRY.reset()
        if loaded:
            REGISTRY.rebuild(connection)
        assert filter_attributes("mail.triaged", {"message_ref": "m1", "x": "y"}, specs) == ({"message_ref": "m1"}, ["x"])
        assert filter_attributes("mail.triaged", {"message_ref": "m1"}) == ({}, ["message_ref"])  # no specs given: built-in allowlist only
    record_outcome_event(connection, dedupe_key="k", event_name="mail.triaged", source="agent", provenance="agent_recorded", ts=NOW_TS, attributes={"message_ref": "m1"}, declared_specs=specs)
    assert connection.execute("SELECT attributes FROM outcome_events").fetchone()[0] == '{"message_ref":"m1"}'


@pytest.mark.parametrize("value", ["30", "2026-01-01"])
def test_keep_days_is_refused_at_its_line_and_what_was_synced_with_it_still_loads(value: str) -> None:
    connection = db()
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    stored = connection.execute("SELECT spec_json FROM measure_definitions WHERE name='mail.triaged'").fetchone()[0]
    connection.execute("UPDATE measure_definitions SET spec_json=? WHERE name='mail.triaged'", (json.dumps({**json.loads(stored), "keep_days": 30}),))
    text = MEASURES.replace("    dedupe: [message_ref, run_id]", f"    dedupe: [message_ref, run_id]\n    keep_days: {value}")
    line = text.splitlines().index(f"    keep_days: {value}") + 1
    with pytest.raises(ValueError, match=rf"line {line}\b.*keep_days, which no longer does anything.*Remove the line"):
        sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=text)
    REGISTRY.reset()
    REGISTRY.rebuild(connection)
    assert set(REGISTRY.events) == {"mail.triaged"}


def test_a_file_may_declare_any_number_of_events_attributes_and_enum_values() -> None:
    attributes = "".join(f"      a{n}: id\n" for n in range(40))
    values = ", ".join(f"v{n}" for n in range(60))
    events = "".join(f"  mail.e{n}:\n    attributes:\n{attributes}      kind: {{enum: [{values}]}}\n    dedupe: [a0]\n" for n in range(100))
    result = sync(db(), owner_thread_id="agent-a", path=own("agent-a"), text=f"schema: corsia.measures/1\nnamespace: mail\nevents:\n{events}")
    assert [item["status"] for item in result["items"]] == ["added"] * 100


def test_an_enum_with_no_values_is_still_refused() -> None:
    with pytest.raises(ValueError, match="is not allowed; use id, login, count, num or enum"):
        sync(db(), owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES.replace("[replied, archived]", "[]"))


def picking(num: str) -> str:
    return SMALL.format(header="", corroborate="", kpis=GOOD_KPI.format(body=(
        f"title: Rate\n    unit: count\n    better: higher\n    formula: count\n    num: {num}\n    min_n: 1"))).replace(
        "{pr: id, verdict:", "{pr: id, repo: id, lane: id, verdict:")


@pytest.mark.parametrize("num", [
    "{event: qa.done, where: {pr: present, repo: present, verdict: pass}}",
    "{event: qa.done, latest: [pr, repo, lane]}",
    "{event: qa.done, first: [pr, repo, verdict]}",
])
def test_a_kpi_may_filter_and_pick_by_any_number_of_attributes(num: str) -> None:
    result = sync(db(), owner_thread_id="agent-qg", path=own("agent-qg"), text=picking(num))
    assert {"name": "rate", "status": "added"} in result["items"]


@pytest.mark.parametrize("field", ["latest", "first"])
def test_latest_and_first_still_need_at_least_one_attribute(field: str) -> None:
    with pytest.raises(ValueError, match=f"kpi rate {field} needs one or more id or enum attributes and an event"):
        sync(db(), owner_thread_id="agent-qg", path=own("agent-qg"), text=picking(f"{{event: qa.done, {field}: []}}"))


@pytest.mark.parametrize("bad", [
    {"attributes": {"message_ref": "id"}},
    {"dedupe": ["message_ref"]},
    ["not", "a", "mapping"],
])
def test_a_rebuild_skips_one_bad_stored_spec_and_keeps_every_other_event(bad: object) -> None:
    connection = db()
    sync(connection, owner_thread_id="agent-a", path=own("agent-a"), text=MEASURES)
    connection.execute("INSERT INTO measure_definitions (owner_thread_id,kind,name,version,spec_json,file_path,file_sha256,synced_at,removed) VALUES ('agent-b','event','shop.broken',1,?,'/p','sha','t',0)", (json.dumps(bad),))
    REGISTRY.reset()
    REGISTRY.rebuild(connection)
    assert set(REGISTRY.events) == {"mail.triaged"}


# --- sync-time refusals for the `level` formula and its operand fields -----------------------------

LEVEL_FILE = """schema: corsia.measures/1
namespace: qa
workflow: llm-pr-review
events:
  qa.snapshot:
    attributes:
      output_day: id
      revision: count
      installed_total: count
      note: id
      state: {enum: [provisional, closed, withdrawn]}
    dedupe: [output_day, revision]
kpis:
  installed:
    title: Installed
    unit: count
    better: higher
__BODY__"""


def level_file(num: str, *, formula: str = "level") -> str:
    return LEVEL_FILE.replace("__BODY__", f"    formula: {formula}\n    num: {num}\n    min_n: 1\n")


GOOD_LEVEL_NUM = ("{event: qa.snapshot, latest: [output_day], order: revision, "
                  "where: {state: [provisional, closed]}, sum: installed_total, day: output_day}")


def test_a_level_declaration_with_every_operand_field_syncs(tmp_path: Path) -> None:
    text = level_file(GOOD_LEVEL_NUM)
    path = skill_file(tmp_path, text)
    assert {"name": "installed", "status": "added"} in sync_skill(db(), path, text)["items"]


def test_a_level_declaration_without_the_optional_fields_syncs(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, sum: installed_total}")
    path = skill_file(tmp_path, text)
    assert {"name": "installed", "status": "added"} in sync_skill(db(), path, text)["items"]


def test_a_level_declaration_that_keys_by_asset_syncs(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, sum: installed_total, per: [output_day, note]}")
    path = skill_file(tmp_path, text)
    assert {"name": "installed", "status": "added"} in sync_skill(db(), path, text)["items"]


def test_a_level_kpi_without_a_sum_is_refused(tmp_path: Path) -> None:
    assert "kpi installed formula level needs num.sum; add it." in refused(tmp_path, level_file("{event: qa.snapshot}"))


def test_order_without_latest_is_refused(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, order: revision, sum: installed_total}")
    assert ("kpi installed order needs latest to pick within; add latest: [<attribute>], or remove order."
            in refused(tmp_path, text))


def test_an_order_that_is_not_a_count_or_num_is_refused(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, latest: [output_day], order: output_day, sum: installed_total}")
    assert ("kpi installed order needs a count or num attribute declared on every event; name one, "
            "or declare output_day as a count or num." in refused(tmp_path, text))


def test_per_or_day_outside_the_num_of_a_level_kpi_is_refused(tmp_path: Path) -> None:
    per = level_file("{event: qa.snapshot, sum: installed_total, per: [output_day]}", formula="ratio")
    assert ("kpi installed per is allowed only on num of a KPI with formula level; remove it from num, "
            "or set formula: level." in refused(tmp_path, per + "    den: {event: qa.snapshot}\n"))
    day = level_file("{event: qa.snapshot, attr: note, values: [x], day: output_day}", formula="share")
    assert "kpi installed day is allowed only on num of a KPI with formula level" in refused(tmp_path, day)


def test_per_on_the_denominator_of_a_level_kpi_is_refused(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, sum: installed_total}") + "    den: {event: qa.snapshot, per: [output_day]}\n"
    assert ("kpi installed per is allowed only on num of a KPI with formula level; remove it from den, "
            "or set formula: level." in refused(tmp_path, text))


def test_per_must_name_one_or_two_id_or_enum_attributes(tmp_path: Path) -> None:
    wrong_kind = level_file("{event: qa.snapshot, sum: installed_total, per: [installed_total]}")
    assert "kpi installed per needs id or enum attributes declared on every event." in refused(tmp_path, wrong_kind)
    too_many = level_file("{event: qa.snapshot, sum: installed_total, per: [output_day, note, output_day]}")
    assert "kpi installed per needs one or two id or enum attributes and an event." in refused(tmp_path, too_many)


def test_day_must_name_an_id_attribute(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, sum: installed_total, day: revision}")
    assert "kpi installed day needs an id attribute declared on every event." in refused(tmp_path, text)


def test_a_level_sum_must_be_a_count_or_num_attribute(tmp_path: Path) -> None:
    text = level_file("{event: qa.snapshot, sum: output_day}")
    assert ("kpi installed sum needs a count or num attribute declared on every event; name one, "
            "or declare it as a count or num." in refused(tmp_path, text))


def test_cost_of_stays_refused_on_a_level_kpi(tmp_path: Path) -> None:
    no_sum = refused(tmp_path, level_file("{event: qa.snapshot, cost_of: note}"))
    assert "kpi installed formula level needs num.sum; add it." in no_sum
    with_sum = refused(tmp_path, level_file("{event: qa.snapshot, sum: installed_total, cost_of: note}"))
    assert "cost_of needs formula ratio or count; change the formula or remove cost_of" in with_sum


EMPTY_DEN_KPI = "rate:\n  title: Rate\n  unit: count\n  better: higher\n  formula: count\n  num: {event: qa.done}\n  den:\n  min_n: 1"


def test_an_empty_den_is_refused_with_its_line_in_files_with_and_without_a_workflow(tmp_path: Path) -> None:
    with_workflow = small(EMPTY_DEN_KPI)
    line = with_workflow.splitlines().index("  rate:") + 1
    assert refused(tmp_path, with_workflow) == (
        f"measures.yaml line {line}: kpi rate den is empty or not a mapping; give it an event or a builtin, or remove it.")
    without = small(EMPTY_DEN_KPI, workflow=False, corroborate=False)
    line = without.splitlines().index("  rate:") + 1
    with pytest.raises(ValueError) as caught:
        sync(db(), owner_thread_id="agent-x", path=own("agent-x"), text=without)
    assert str(caught.value) == (
        f"measures.yaml line {line}: kpi rate den is empty or not a mapping; give it an event or a builtin, or remove it.")


def test_a_ratio_with_an_empty_den_keeps_the_needs_den_text(tmp_path: Path) -> None:
    ratio = small("half:\n  title: Half\n  unit: ratio\n  better: higher\n  formula: ratio\n  num: {event: qa.done}\n  den:\n  min_n: 1")
    assert "kpi half formula ratio needs den; add it." in refused(tmp_path, ratio)

