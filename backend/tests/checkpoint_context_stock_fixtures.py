"""File-backed context and request inspection shared by the stock checkpoint tests."""

import json
from dataclasses import replace

from core.checkpoint_types import CheckpointProviderForkRequest
from history.types import HistoryBoundary
from infra.checkpoints import create_running
from infra.continuity_store import add_entry
from infra.database import get_db
from prompts.checkpoint import build_checkpoint_system_prompt
from test_checkpoint_runtime import _checkpoint
from test_codex_stock_receipt_boundary import CI_STARTUP_TIMEOUT_SECONDS

# Every wait on a CLI gets the startup budget the receipt proof set for a shared CI
# host. It only stops a hang: on CI the body of each of these tests ran in under 11 s.
STEP_SECONDS = CI_STARTUP_TIMEOUT_SECONDS
# A checkpoint is one CLI startup and one reply.
CHECKPOINT_SECONDS = 2 * STEP_SECONDS

THREAD = "held-thread"
EDITOR = "editor-thread"
FORK = "review-copy"
ORDINARY = "Synthetic ordinary turn before checkpoint."
INSTRUCTION = "Write a synthetic checkpoint narrative now."
REVIEW = "[CORSIA saved-entry review]"
NOTICE = "Context source updated:"
REFERENCE = "checkpoint-reference-marker.md"
START, MIDDLE, END, NEW_START = (f"BOOT-CHECKPOINT-{part}" for part in ("START", "MIDDLE", "END", "NEW"))
BOOTLOADER = f"{START}\n" + "a " * 3750 + f"\n{MIDDLE}\n" + "b " * 3750 + f"\n{END}"
SKILLS = tuple(f"checkpoint-fixture-{index:02}" for index in range(25))
DESCRIPTIONS = tuple(f"Checkpoint fixture description {index:02} before edit." for index in range(25))
NEW_DESCRIPTION = "Checkpoint fixture description 00 after edit."
BOUNDARY = HistoryBoundary(THREAD, 0, 2, f"{THREAD}-m2")


def seed_thread(db, model):
    db.execute(
        "INSERT INTO threads (id,user_id,model,history_epoch,created_at,updated_at,next_message_seq,"
        "agent_enabled,agent_paths) VALUES (?, 'user-1', ?, 0, 't0', 't0', 3, 1, ?)",
        (THREAD, model, json.dumps(["shared/checkpoint-reference"])),
    )
    db.executemany(
        "INSERT INTO messages (id,thread_id,role,content,metadata,created_at,seq) VALUES (?,?,?,?,?,'t0',?)",
        [(f"{THREAD}-m{seq}", THREAD, role, text, json.dumps({"turn_id": "turn-current"}), seq)
         for seq, role, text in (
            (1, "user", ORDINARY),
            (2, "assistant", "Synthetic ordinary answer."),
        )],
    )
    from connections.account_policy import require_claim
    from infra.vendor_login import stamp_initial_claim

    account_id = require_claim(model.split("/", 1)[0], thread_id=THREAD, model=model, db=db)
    db.execute(
        "INSERT INTO active_turns (id,thread_id,execution_epoch,turn_order,model,status,started_at,boot_epoch,"
        "vendor_account_id) VALUES ('turn-current',?,0,1,?,'running','t0','boot',?)",
        (THREAD, model, account_id),
    )
    input_id = f"{THREAD}-m1"
    db.execute("UPDATE messages SET active_turn_id='turn-current' WHERE id=?", (input_id,))
    assert stamp_initial_claim(db, "turn-current", input_id) is not None
    add_entry(db, thread_id=THREAD, history_epoch=0, field="facts",
              body={"statement": "A synthetic saved entry due for review.", "source_refs": []})


def seed_context(workspace, monkeypatch):
    from infra.platform_paths import WorkspaceSelection

    workspace.mkdir()
    workspace = workspace.resolve()
    monkeypatch.setattr("tools.sandbox_config._STATIC_ALLOWED_RW", [workspace])
    monkeypatch.setattr("infra.config.WORKSPACE", workspace)
    monkeypatch.setattr("infra.config.WORKSPACE_SELECTION", WorkspaceSelection("checkpoint-fixture", workspace, "Tests"))
    tray = workspace / ".threads" / THREAD
    boot = tray / "context" / "RESPONSIBILITY.md"
    boot.parent.mkdir(parents=True)
    boot.write_text(BOOTLOADER + "\n", encoding="utf-8")
    for name, description in zip(SKILLS, DESCRIPTIONS, strict=True):
        skill = tray / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: {description}\n---\nSynthetic skill body.\n", encoding="utf-8")
    reference = workspace / "shared" / "checkpoint-reference" / REFERENCE
    reference.parent.mkdir(parents=True)
    reference.write_text("Synthetic reference.\n", encoding="utf-8")
    return workspace


async def edit_context(workspace):
    """Edit both files after the last send, and leave the thread owed a notice of it."""
    from core.context_source_paths import append_context_source_change
    from infra.passive_relevant import relevant_changes
    from tools.filesystem_edit import EditFileTool

    tool = EditFileTool(workspace=workspace)
    tray = workspace / ".threads" / THREAD
    for path, old, new in (
        (tray / "context" / "RESPONSIBILITY.md", START, NEW_START),
        (tray / "skills" / SKILLS[0] / "SKILL.md", DESCRIPTIONS[0], NEW_DESCRIPTION),
    ):
        receipt = await tool.execute(str(path), old, new, _thread_id=THREAD, reason="Update synthetic context.")
        assert new in path.read_text(encoding="utf-8"), receipt
    # A thread is never told of its own edit, so also journal the save as the app
    # does when it comes from another chat. Without a notice owed, finding none in
    # the checkpoint request would prove nothing.
    sequence = append_context_source_change(
        None, path=str(tray / "context" / "RESPONSIBILITY.md"), workspace=workspace, actor_thread_id=EDITOR,
    )
    db = get_db()
    try:
        owed, _ = relevant_changes(
            db, thread_id=THREAD, user_id="user-1", project_id=None, after=0, through=sequence,
        )
    finally:
        db.close()
    assert [row["summary"] for row in owed] == [f"{NOTICE} context/RESPONSIBILITY.md"]


def checkpoint_request(target, binary, workspace, *, warm_source=None, mcp_config=None):
    from core.checkpoint_cold_admission import build_checkpoint_admission
    from history.projection import render_portable_history

    db = get_db()
    try:
        if warm_source is None:
            projection = render_portable_history(THREAD, db=db, through=BOUNDARY, include_unfinished_turn=True)
            admission = build_checkpoint_admission(
                checkpoint_id=FORK, thread_id=THREAD, trigger="manual", source_target=target,
                writer_target=target, boundary=BOUNDARY, previous=None, projection=projection,
                working_dir=str(workspace), reasoning_effort=None, binary=binary, db=db,
                mcp_config=mcp_config, carried_tokens=0,
            )
            record, provider = admission.request, admission.provider_request
        else:
            record = replace(
                _checkpoint(THREAD, FORK), originating_turn_id="turn-current",
                through_seq=BOUNDARY.seq, through_message_id=BOUNDARY.message_id,
                source_harness=target.harness, writer_harness=target.harness,
                source_model=target.catalog_id, writer_model=target.catalog_id,
            )
            provider = CheckpointProviderForkRequest(
                fork_id=FORK, thread_id=THREAD, target=target, binary=binary,
                instruction=build_checkpoint_system_prompt(), reasoning_effort=None,
                working_dir=str(workspace), warm_source=warm_source, mcp_config=mcp_config,
            )
        create_running(record, db=db)
        db.commit()
    finally:
        db.close()
    return replace(provider, instruction=f"{provider.instruction}\n\n{INSTRUCTION}")


def text_fields(value):
    """Read text leaves without searching stringified JSON escapes or dictionary keys."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from text_fields(child)
    elif isinstance(value, list):
        for child in value:
            yield from text_fields(child)


def content_facts(text):
    boots = (BOOTLOADER, BOOTLOADER.replace(START, NEW_START, 1))
    return {
        # The review text holds files as JSON strings, where a newline is escaped.
        "full_boot": any(boot in text or json.dumps(boot)[1:-1] in text for boot in boots),
        "boot_start": START in text,
        "boot_middle": MIDDLE in text,
        "boot_end": END in text,
        "skill_names": tuple(name for name in SKILLS if name in text),
        "old_descriptions": tuple(index for index, marker in enumerate(DESCRIPTIONS) if marker in text),
        "reference": REFERENCE in text,
        "new_boot": NEW_START in text,
        "new_skill": NEW_DESCRIPTION in text,
        "change_notice": NOTICE in text,
    }


def request_facts(body):
    shared, review = [], []
    for field in text_fields(body):
        before, marker, block = field.partition(REVIEW)
        shared.append(before)
        if marker:
            review.append(block)
    return {"shared": content_facts("\n".join(shared)), "review": content_facts("\n".join(review))}


def expected_facts(*, warm, shared_context):
    return {
        "shared": {
            "full_boot": shared_context,
            "boot_start": shared_context, "boot_middle": shared_context, "boot_end": shared_context,
            "skill_names": SKILLS if shared_context else (),
            "old_descriptions": tuple(range(25)) if shared_context else (),
            "reference": False, "new_boot": False, "new_skill": False, "change_notice": False,
        },
        "review": {
            "full_boot": False,
            "boot_start": not warm, "boot_middle": True, "boot_end": False,
            "skill_names": SKILLS[:20], "old_descriptions": tuple(range(int(warm), 20)),
            "reference": True, "new_boot": warm, "new_skill": warm, "change_notice": False,
        },
    }


def recorded_checkpoint(requests):
    matching = [body for body in requests if any(INSTRUCTION in field for field in text_fields(body))]
    assert matching, "stock peer captured no checkpoint request"
    assert any(REVIEW in field for field in text_fields(matching[0])), "checkpoint request lacked its review block"
    return matching[0]
