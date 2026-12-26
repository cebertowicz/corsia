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


async def _prepared(
    harness: str, workspace, *, model: str | None = None, mode: str | None = None,
):
    """What each harness's dispatch hands the writer, built by its real builder."""
    model = model or _model(harness)
    if mode is None:
        mode = "provider_resume" if harness == "claude-code-warm" else "cold"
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
            return SimpleNamespace(mode=mode, reconstruction=(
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
        return SimpleNamespace(
            mode=mode, seed_reconstruction=seed, frame_reconstruction=frame,
        )


async def _switch(harness: str, workspace, model: str, mode: str, turn_id: str) -> str:
    """One live-switch send dispatch built by the harness's real builder and
    recorded the way ``_dispatch_prepared`` records it."""
    from core.guidance_manifest import record_dispatch_manifest
    from core.installed_context import persist_prepared_installed_context

    prepared = await _prepared(harness, workspace, model=model, mode=mode)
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
async def test_a_warm_review_knows_the_bootloader_each_harness_delivered(parity, harness):
    """The review reads the list as each harness's own render records it: Native
    marks a file's row ``proof`` because its rendered section owns the bytes."""
    from core.placement_review import _bootloader_state

    context = parity.workspace / ".threads" / THREAD / "context"
    context.mkdir(parents=True)
    bootloader = context / "RESPONSIBILITY.md"
    bootloader.write_text("# Responsibility\n\nKeep the record.\n", encoding="utf-8")
    _set_model(_model(harness))
    await _turn(harness, parity.workspace, "turn-1")

    with closing(_db()) as db:
        assert _bootloader_state(db, THREAD, warm=True) == "left-out"
        bootloader.write_text("# Responsibility\n\nEdited.\n", encoding="utf-8")
        assert _bootloader_state(db, THREAD, warm=True) == "edited"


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


def _file_versions(entries: list[dict], suffix: str) -> list[str | None]:
    return [
        entry["raw_sha256"] for entry in entries
        if str(entry.get("path", "")).endswith(suffix)
    ]


def _note_versions(entries: list[dict]) -> list[str | None]:
    return _file_versions(entries, "PARITY.md")


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", ["claude-code", "codex"])
async def test_live_switch_resume_manifest_keeps_held_version(parity, harness):
    """A switch that keeps the live session records what the session holds,
    not what disk now says, until the next install delivers the new file."""
    model = HARNESS_MODELS[harness]
    _set_model(model)
    first = await _switch(harness, parity.workspace, model, "cold", "switch-1")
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
    second = await _switch(
        harness, parity.workspace, f"{model}-next", "provider_resume", "switch-2")
    held = _manifest_entries(_bound_manifest_id("switch-2"))
    assert _note_versions(held) == [alpha]

    # Every later resume send repeats the same truth until the next install.
    await _switch(
        harness, parity.workspace, f"{model}-next", "provider_resume", "switch-3")
    assert _note_versions(_manifest_entries(_bound_manifest_id("switch-3"))) == [alpha]

    # The resume list is the pre-switch list apart from model-dependent
    # token counts.
    strip = lambda entries: [
        {key: value for key, value in entry.items() if key != "prompt_tokens"}
        for entry in entries
    ]
    assert strip(held) == strip(_manifest_entries(first))

    # A cold send after the switch is the first delivery of the new file.
    await _switch(harness, parity.workspace, f"{model}-next", "cold", "switch-4")
    assert _note_versions(_manifest_entries(_bound_manifest_id("switch-4"))) == [beta]


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", ["claude-code", "codex"])
async def test_live_switch_resume_manifest_omits_file_added_since_install(
    parity, harness,
):
    """A bootloader file added after the install was never sent to the live
    session, so a resume send does not list it; a cold send, which reads
    disk, delivers it and lists it."""
    model = HARNESS_MODELS[harness]
    _set_model(model)
    first = await _switch(harness, parity.workspace, model, "cold", "added-1")
    assert _file_versions(_manifest_entries(first), "ADDED.md") == []

    # A second bootloader file joins the scope after the install.
    added = parity.workspace / "ADDED.md"
    added.write_text("Added marker: GAMMA", encoding="utf-8")
    with closing(_db()) as db:
        db.execute(
            "UPDATE threads SET bootloader_files=? WHERE id=?",
            (json.dumps([str(parity.note), str(added)]), THREAD),
        )
        db.commit()

    _set_model(f"{model}-next", execution_epoch=1, runtime_context_epoch=1)
    # The resume send keeps the live session, which never got the new file.
    held = await _switch(
        harness, parity.workspace, f"{model}-next", "provider_resume", "added-2")
    assert _file_versions(_manifest_entries(held), "ADDED.md") == []

    # The cold send reads disk and is the first delivery of the new file.
    cold = await _switch(harness, parity.workspace, f"{model}-next", "cold", "added-3")
    gamma = hashlib.sha256(added.read_bytes()).hexdigest()
    assert _file_versions(_manifest_entries(cold), "ADDED.md") == [gamma]


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", ["claude-code", "codex"])
async def test_live_switch_resume_manifest_keeps_file_removed_since_install(
    parity, harness,
):
    """A context file removed after the install is still held by the live
    session, so a resume send lists it at the held version; a cold send,
    which reads disk, no longer lists it. Both removal shapes are covered:
    a configured bootloader file (the collector keeps an omitted row for it)
    and a directory-discovered thread context file (its row disappears)."""
    model = HARNESS_MODELS[harness]
    _set_model(model)
    extra_dir = parity.workspace / ".threads" / THREAD / "context"
    extra_dir.mkdir(parents=True)
    extra = extra_dir / "EXTRA.md"
    extra.write_text("Extra marker: DELTA", encoding="utf-8")

    first = await _switch(harness, parity.workspace, model, "cold", "removed-1")
    alpha = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    delta = hashlib.sha256(extra.read_bytes()).hexdigest()
    assert _note_versions(_manifest_entries(first)) == [alpha]
    assert _file_versions(_manifest_entries(first), "EXTRA.md") == [delta]

    parity.note.unlink()
    extra.unlink()
    _set_model(f"{model}-next", execution_epoch=1, runtime_context_epoch=1)
    # The resume send keeps the live session, which still holds both files.
    held = await _switch(
        harness, parity.workspace, f"{model}-next", "provider_resume", "removed-2")
    assert _note_versions(_manifest_entries(held)) == [alpha]
    assert _file_versions(_manifest_entries(held), "EXTRA.md") == [delta]

    # The session is the same, so the whole list is too, apart from
    # model-dependent token counts: the stored rows stand in for everything
    # this collection read, and the frame adds no rows of its own here.
    strip = lambda entries: [
        {key: value for key, value in entry.items() if key != "prompt_tokens"}
        for entry in entries
    ]
    assert strip(_manifest_entries(held)) == strip(_manifest_entries(first))

    # The cold send reads disk: the files are gone, so nothing lists them.
    cold = await _switch(harness, parity.workspace, f"{model}-next", "cold", "removed-3")
    assert _note_versions(_manifest_entries(cold)) == []
    assert _file_versions(_manifest_entries(cold), "EXTRA.md") == []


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


@pytest.mark.asyncio
async def test_codex_checkpoint_at_first_boundary_rebinds_turn_to_cold_start(
    parity, monkeypatch,
):
    """A Codex Turn dispatched as a resume can adopt a checkpoint before its
    first provider write. The replacement starts cold from disk, so the Turn
    ends bound to the list that start delivers, not to the retired session's."""
    from core.context_payload import PreparedContextPayload, RenderedDestinationPayload
    from core.turn_core import TurnIdentity
    from llm.context_window import WindowFacts
    from subagents import (
        codex_live_fence,
        codex_runtime,
        codex_turn_transitions,
        harness_checkpoint_resume,
    )
    from subagents import codex_runtime_state
    from subagents import codex_turn_spawn
    from subagents.codex_destination import build_prepared_codex_destination

    model = HARNESS_MODELS["codex"]
    selected = f"{model}-next"
    _set_model(model)
    await _switch("codex", parity.workspace, model, "cold", "boundary-1")
    alpha = hashlib.sha256(parity.note.read_bytes()).hexdigest()

    parity.note.write_text("Parity marker: BETA", encoding="utf-8")
    beta = hashlib.sha256(parity.note.read_bytes()).hexdigest()
    _set_model(selected, execution_epoch=1, runtime_context_epoch=1)
    held = await _switch(
        "codex", parity.workspace, selected, "provider_resume", "boundary-2")
    assert _note_versions(_manifest_entries(held)) == [alpha]

    target = SimpleNamespace(
        harness="codex", available=True, catalog_id=selected,
        transport_model="next", windows=WindowFacts(200_000, None),
        expected_reported_model=None,
    )
    identity = TurnIdentity("boundary-2", 1)
    live = codex_runtime_state._LiveCodex(
        codex_thread_id="provider-old", session=SimpleNamespace(binary="codex"),
        parent_thread_id=None, name="old", model="next",
        catalog_model_id=selected, corsia_turn=identity,
    )
    monkeypatch.setitem(codex_runtime._CODEX_THREADS, THREAD, "provider-old")
    codex_runtime._LIVE.put(THREAD, live)
    delivered: list[str] = []

    async def adopt(*_args):
        """The boundary installs a checkpoint and re-reads the context."""
        _install_checkpoint("cp-boundary", selected)
        reconstruction = (
            await _prepared("codex", parity.workspace, model=selected)
        ).reconstruction
        destination = build_prepared_codex_destination(
            thread_id=THREAD, target_catalog_id=selected, current_user_text="go",
            reconstruction=reconstruction, delivery_mode="checkpoint_tail",
            handle_fingerprint=None, tool_registry=object(), dynamic_tools=(),
        )
        return PreparedContextPayload(
            mode="checkpoint_tail", target_catalog_id=selected,
            model_context_window=200_000, history_epoch=0, sealed_boundary=None,
            replay=None, runtime_context_epoch=1,
            rendered=RenderedDestinationPayload(destination, 1),
        )

    async def fenced(*_args):
        return True

    async def cold_start(_thread_id, provider_text, **kwargs):
        assert kwargs["codex_thread_id"] is None
        delivered.append(provider_text)
        return identity

    monkeypatch.setattr(
        harness_checkpoint_resume, "maintain_external_initial_boundary", adopt)
    monkeypatch.setattr(
        codex_turn_transitions, "_require_provider_fit", lambda *_args: None)
    monkeypatch.setattr(codex_live_fence, "_fence_exact_live", fenced)
    monkeypatch.setattr(codex_turn_spawn, "_spawn_app_server_turn", cold_start)
    monkeypatch.setattr(
        "llm.resolution.resolve_thread_target", lambda *_a, **_k: target)
    try:
        lock = codex_runtime._LIVE.lock(THREAD)
        async with lock:
            await codex_turn_transitions.maintain_initial_boundary(
                SimpleNamespace(
                    thread_id=THREAD, prepared_context=object(),
                    refresh_prepared_context=object(), current_user_text="go",
                    mark_accepted=None, mark_ambiguous=None, settle_delivery=None,
                    media_projection=None, held_lock=lock,
                ),
                live,
            )
    finally:
        codex_runtime._LIVE.pop(THREAD, None)

    assert "BETA" in delivered[0]
    assert _note_versions(_manifest_entries(_bound_manifest_id("boundary-2"))) == [beta]
