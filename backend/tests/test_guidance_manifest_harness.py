"""Per-harness proof: a Turn's usage names the guidance version it delivered,
even after a checkpoint dropped the bytes it was installed with (#2274)."""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from core.guidance_manifest import ManifestHeader, git_blob_oid, record_turn_manifest
from test_installed_context_parity import (  # noqa: F401 - fixture import
    HARNESS_MODELS,
    THREAD,
    _collect,
    _db,
    _install_checkpoint,
    _set_model,
    parity,
)

HARNESSES = ("native", "claude-code-cold", "claude-code-warm", "codex")


def _model(harness: str) -> str:
    return HARNESS_MODELS[harness.removesuffix("-cold").removesuffix("-warm")]


async def _prepared(harness: str, workspace):
    """What each harness's dispatch hands the writer, built by its real builder."""
    model = _model(harness)
    with closing(_db()) as db:
        if harness == "native":
            from core.context_builder import ContextBuilder
            from core.turn_context import prepare_turn_context

            agent = SimpleNamespace(
                context=ContextBuilder(workspace),
                tools=SimpleNamespace(get_definitions=lambda: []),
                memory_window=100, max_tokens=1024,
            )
            installed: list = []
            snapshot: list = []
            await prepare_turn_context(
                agent, THREAD, "go", model, True, None, "web", THREAD, None,
                model_context_window=200000, tool_definitions=[], selected_model=model,
                installed_out=installed, snapshot_out=snapshot,
            )
            return SimpleNamespace(installed=installed[0], snapshot=snapshot[0])
        if harness == "codex":
            from history.types import PortableHistoryProjection
            from subagents.codex_context_reconstruction import (
                build_codex_context_reconstruction,
            )

            projection = PortableHistoryProjection(
                format_version=1, thread_id=THREAD, history_epoch=0,
                start_exclusive=None, sealed_boundary=None, turns=(),
                full_raw_replay_available=True,
            )
            return SimpleNamespace(mode="cold", reconstruction=(
                build_codex_context_reconstruction(
                    thread_id=THREAD, user_text="go", working_dir=None,
                    project_id=None, model=model, model_context_window=200000,
                    history_projection=projection, db=db,
                )
            ))
        from subagents.cc_context_frame import build_cc_user_frame_reconstruction
        from subagents.cc_context_seed import build_cc_context_reconstruction

        seed = build_cc_context_reconstruction(
            thread_id=THREAD, base_seed="BASE", catalog_model_id=model,
            model_alias="sonnet", working_dir=None, project_id=None,
            is_subagent=False, provider_handle_opaque=True, db=db,
        )
        frame = build_cc_user_frame_reconstruction(
            thread_id=THREAD, user_text="go", catalog_model_id=model,
            model_alias="sonnet", working_dir=None, project_id=None,
            is_subagent=False, provider_handle_opaque=True, db=db,
        )
        mode = "provider_resume" if harness == "claude-code-warm" else "cold"
        return SimpleNamespace(
            mode=mode, seed_reconstruction=seed, frame_reconstruction=frame,
        )


async def _turn(harness: str, workspace, turn_id: str) -> str:
    """Dispatch one Turn the way ``_dispatch_prepared`` does, then bill one call."""
    from core.installed_context import persist_prepared_installed_context
    from infra.turn_usage_receipts import (
        project_turn_usage_receipt,
        store_turn_usage_receipt,
    )

    with closing(_db()) as db:
        db.execute(
            "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
            "started_at,boot_epoch) VALUES (?,?,0,?,'completed','t0','b')",
            (turn_id, THREAD, _model(harness)),
        )
        db.commit()
    prepared = await _prepared(harness, workspace)
    if harness == "claude-code-warm":
        # The live process was launched from its seed; the frame is this Turn.
        persist_prepared_installed_context(
            THREAD, SimpleNamespace(mode="cold", seed_reconstruction=prepared.seed_reconstruction),
        )
    persist_prepared_installed_context(THREAD, prepared)
    model = _model(harness)
    listed = record_turn_manifest(
        THREAD, turn_id, prepared,
        ManifestHeader.for_selector(
            harness=harness.removesuffix("-cold").removesuffix("-warm"),
            selector=model, expected_reported_model=None, transport_model=model,
        ),
    )
    assert listed is not None
    with closing(_db()) as db:
        identity, _projected, _binding = store_turn_usage_receipt(
            db, thread_id=THREAD, turn_id=turn_id, usage_key="provider-call:1",
            model=model, measured={"prompt_tokens": 5}, ttft_ms=None,
            source="conversation", now_iso="t1",
        )
        project_turn_usage_receipt(db, turn_id, identity)
    return listed


def _delivered_oid(turn_id: str, path) -> set[str | None]:
    """The one query: this Turn's usage -> its list -> the file's version."""
    with closing(_db()) as db:
        return {
            row[0] for row in db.execute(
                """SELECT json_extract(entry.value, '$.git_blob_oid')
                   FROM llm_usage AS usage
                   JOIN context_manifests AS manifest
                     ON manifest.id = usage.context_manifest_id,
                   json_each(manifest.entries_json) AS entry
                   WHERE usage.turn_id = ?
                     AND json_extract(entry.value, '$.stable_reference') = ?""",
                (turn_id, str(path.resolve())),
            ).fetchall()
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", HARNESSES)
async def test_usage_names_the_installed_version_across_a_checkpoint(parity, harness):
    model = _model(harness)
    _set_model(model)
    alpha = git_blob_oid(parity.note.read_bytes())

    first = await _turn(harness, parity.workspace, "turn-1")
    parity.note.write_text("Parity marker: BETA", encoding="utf-8")
    beta = git_blob_oid(parity.note.read_bytes())
    retained = await _turn(harness, parity.workspace, "turn-2")
    _install_checkpoint("cp-1", model)
    adopted = await _turn(harness, parity.workspace, "turn-3")

    # Until the install, the Turn still has (and reports) what it was installed with.
    assert retained == first
    assert adopted != first
    assert _delivered_oid("turn-1", parity.note) == {alpha}
    assert _delivered_oid("turn-2", parity.note) == {alpha}
    assert _delivered_oid("turn-3", parity.note) == {beta}
    with closing(_db()) as db:
        statuses = {
            row[0] for row in db.execute(
                "SELECT context_manifest_status FROM active_turns WHERE thread_id=?",
                (THREAD,),
            )
        }
    assert statuses == {"recorded"}


def _turn_row(turn_id: str, model: str) -> None:
    with closing(_db()) as db:
        db.execute(
            "INSERT INTO active_turns (id,thread_id,execution_epoch,model,status,"
            "started_at,boot_epoch) VALUES (?,?,0,?,'completed',"
            "'2099-01-01T00:00:00','b')",
            (turn_id, THREAD, model),
        )
        db.commit()


def _dispatch(harness: str, model: str, mode: str, turn_id: str) -> str:
    """One send dispatch the way ``_dispatch_prepared`` runs it: collect,
    retain as the mode says, then record the list through the real entry."""
    from core.effective_context import build_effective_context_snapshot
    from core.guidance_manifest import record_dispatch_manifest
    from core.installed_context import persist_prepared_installed_context

    collection = _collect(model)
    snapshot = build_effective_context_snapshot(
        thread_id=THREAD, reason="manifest-test", scope_facts={}, agent_facts={},
        harness_model_facts={"harness": harness, "model": model},
        cwd=None, source_root=None, sources=collection.sources, history=[],
        current_user_content="go",
    )
    prepared = SimpleNamespace(
        mode=mode,
        reconstruction=SimpleNamespace(
            installed=collection.installed, snapshot=snapshot),
    )
    persist_prepared_installed_context(THREAD, prepared)
    _turn_row(turn_id, model)
    batch = SimpleNamespace(
        thread_id=THREAD, turn_id=turn_id, prepared_context=prepared,
        target=SimpleNamespace(
            harness=harness, catalog_id=model,
            expected_reported_model=None, transport_model=model,
        ),
    )
    listed = record_dispatch_manifest(THREAD, turn_id, batch)
    assert listed is not None
    return listed


def _manifest_entries(manifest_id: str) -> list[dict]:
    with closing(_db()) as db:
        return json.loads(db.execute(
            "SELECT entries_json FROM context_manifests WHERE id=?",
            (manifest_id,),
        ).fetchone()[0])


def _bound_manifest_id(turn_id: str) -> str:
    with closing(_db()) as db:
        return db.execute(
            "SELECT context_manifest_id FROM active_turns WHERE id=?",
            (turn_id,),
        ).fetchone()[0]


def _note_versions(entries: list[dict]) -> list[str | None]:
    return [
        entry["raw_sha256"] for entry in entries
        if str(entry.get("path", "")).endswith("PARITY.md")
    ]


@pytest.mark.parametrize("harness", ["claude-code", "codex"])
def test_live_switch_resume_manifest_keeps_held_version(parity, harness):
    """A switch that keeps the live session records what the session holds,
    not what disk now says, until the next install delivers the new file."""
    model = HARNESS_MODELS[harness]
    _set_model(model)
    first = _dispatch(harness, model, "cold", "switch-1")
    alpha = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    assert _note_versions(_manifest_entries(first)) == [alpha]

    # A new agent joins the scope: the live session never saw this map row.
    with closing(_db()) as db:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,agent_enabled,"
            "agent_responsibility,next_message_seq,created_at,updated_at) "
            "VALUES (?,?,?,?,1,?,4,'t0','t0')",
            ("roster-agent", "steve", "Roster", HARNESS_MODELS["native"],
             "Keeps the record."),
        )
        db.commit()

    parity.note.write_text("Parity marker: BETA", encoding="utf-8")
    beta = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    # The same provider session goes on: the switch keeps it and its text.
    _set_model(f"{model}-next", execution_epoch=1, runtime_context_epoch=1)
    second = _dispatch(harness, f"{model}-next", "provider_resume", "switch-2")
    held = _manifest_entries(_bound_manifest_id("switch-2"))
    assert _note_versions(held) == [alpha]

    # Every later resume send repeats the same truth until the next install.
    _dispatch(harness, f"{model}-next", "provider_resume", "switch-3")
    assert _note_versions(_manifest_entries(_bound_manifest_id("switch-3"))) == [alpha]

    # The resume list is the pre-switch list apart from model-dependent
    # token counts.
    strip = lambda entries: [
        {key: value for key, value in entry.items() if key != "prompt_tokens"}
        for entry in entries
    ]
    assert strip(held) == strip(_manifest_entries(first))

    # A cold send after the switch is the first delivery of the new file.
    _dispatch(harness, f"{model}-next", "cold", "switch-4")
    assert _note_versions(_manifest_entries(_bound_manifest_id("switch-4"))) == [beta]


def test_provider_resume_relaunch_rebinds_turn_to_what_the_launch_reads(parity):
    """A Claude Code relaunch reads the seed file, so the Turn ends bound to
    the list the launch itself delivers, through the real recorder."""
    from subagents.cc_startup_context import (
        CCStartupContext,
        _ManifestRebind,
        record_cc_startup_context,
    )

    model = HARNESS_MODELS["claude-code"]
    _set_model(model)
    first = _dispatch("claude-code", model, "cold", "relaunch-1")
    alpha = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    assert _note_versions(_manifest_entries(first)) == [alpha]

    parity.note.write_text("Parity marker: BETA", encoding="utf-8")
    beta = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    _set_model(f"{model}-next", execution_epoch=1, runtime_context_epoch=1)
    resumed = _dispatch(
        "claude-code", f"{model}-next", "provider_resume", "relaunch-2")
    assert _note_versions(_manifest_entries(resumed)) == [alpha]

    # The relaunch reads the seed file: it delivers what is on disk now.
    with closing(_db()) as db:
        from subagents.cc_context_frame import build_cc_user_frame_reconstruction
        from subagents.cc_context_seed import build_cc_context_reconstruction

        seed = build_cc_context_reconstruction(
            thread_id=THREAD, base_seed="BASE", catalog_model_id=f"{model}-next",
            model_alias="sonnet", working_dir=None, project_id=None,
            is_subagent=False, provider_handle_opaque=True, db=db,
        )
        frame = build_cc_user_frame_reconstruction(
            thread_id=THREAD, user_text="go", catalog_model_id=f"{model}-next",
            model_alias="sonnet", working_dir=None, project_id=None,
            is_subagent=False, provider_handle_opaque=True, db=db,
        )
    prepared = SimpleNamespace(
        mode="provider_resume", seed_reconstruction=seed,
        frame_reconstruction=frame,
    )
    context = CCStartupContext(
        row=None, is_subagent=False, model_alias="sonnet",
        target_context_window=200_000, expected_reported_model=None,
        working_dir=str(parity.workspace), cc_session_id="cc-relaunch",
        prior_cc_session_id=None, resume_session_id="cc-relaunch",
        reconstructed_transcript=None, reconstruction=seed, tool_registry=None,
        tool_definitions=(), synthetic_resume=True, launch_identity=None,
        manifest_rebind=_ManifestRebind(
            turn_id="relaunch-2",
            header=ManifestHeader.for_selector(
                harness="claude-code", selector=f"{model}-next",
                expected_reported_model=None, transport_model="sonnet",
            ),
            prepared=prepared,
        ),
    )
    record_cc_startup_context(THREAD, context, db=None)

    bound = _bound_manifest_id("relaunch-2")
    assert bound != resumed
    assert _note_versions(_manifest_entries(bound)) == [beta]
