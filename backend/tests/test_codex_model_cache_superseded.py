"""A Codex launch whose captured model cache was superseded asks its account once before refusing.

Pins #3717: a background catalog refresh commits its receipt and republishes
``models_cache.json`` in one refresh, so a launch that captured the cache moments earlier holds a
receipt that legitimately fails the pre-spawn check while its sign-in stays healthy. That read as
"its model list is out of date" and ended the Turn. The launch now re-reads the account's committed
receipt once and runs on it and the file it names; a cache the account cannot vouch for still
refuses, and a failing account still never reads as ready.

The first two tests drive the real interleaving: the matrix fixture's boot state, the real
publication path (``commit_discovery_bundle`` -> ``_publish_cache`` -> ``ModelCacheStage.promote``)
and the real launch half (``prepare_session_launch`` capture -> ``build_session_env``). Only the
Codex subprocess is replaced, by a stub ``discover`` that produces the same fresh cache bytes the
L3 fixture binary writes. The rest check one guard each straight against the catalog writer.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from connections import harness_models, harness_refresh
from connections.account_discovery_types import StagedDiscovery
from connections.account_evidence import discovery_record
from connections.account_runtime import homes_for
from connections.harness_model_rows import CACHE_KEY
from connections.harness_models import cache_refresh_reason
from connections.model_cache_stage import ModelCacheStage, validate_cache
from connections.vendor_accounts import get_account, resolve_account_id
from e2e_mock_harnesses import connect_fixture_harnesses
from e2e_pressure_fixture import PRESSURE_CONTEXT_WINDOW, PRESSURE_MODEL_BY_HARNESS
from infra.db_async import run_in_db
from subagents.codex_env import build_session_env
from subagents.codex_runtime_errors import CodexModelCacheChanged
from subagents.vendor_write_admission import prepare_session_launch
from vendor_account_fixtures import _ready, accounts  # noqa: F401

NOW = "2026-01-01T00:00:00Z"

# The same fixture rows e2e_mock_catalog.seed_mock_catalog inserts for the L3 matrix.
ROWS = (
    ("claude-code/fixture-cc", "claude-code", "fixture-cc", "claude-code/fixture-cc",
     "Mock Claude Code", "cc", 393_216),
    ("codex/fixture-codex", "codex", "fixture-codex", "codex/fixture-codex",
     "Mock Codex", "codex", 393_216),
    (PRESSURE_MODEL_BY_HARNESS["claude-code"], "claude-code", "fixture-cc-pressure",
     PRESSURE_MODEL_BY_HARNESS["claude-code"], "Mock Claude Code Pressure", "cc",
     PRESSURE_CONTEXT_WINDOW),
    (PRESSURE_MODEL_BY_HARNESS["codex"], "codex", "fixture-codex-pressure",
     PRESSURE_MODEL_BY_HARNESS["codex"], "Mock Codex Pressure", "codex",
     PRESSURE_CONTEXT_WINDOW),
)

# The slug the fixture binary's first model/list answer carries. The stub publishes exactly this
# one, so a refreshed cache holds one slug where the boot-time fixture cache holds two.
PUBLISHED_SLUG = "fixture-codex"

# The fixture binary's model/list answer (matrix_harness_fixture.request 'model/list').
MODEL_LIST: dict = {"data": [
    {"id": PUBLISHED_SLUG, "model": PUBLISHED_SLUG, "displayName": "Fixture Codex",
     "hidden": False, "inputModalities": ["text"],
     "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}]},
    {"id": "fixture-codex-pressure", "model": "fixture-codex-pressure",
     "displayName": "Fixture Codex Pressure", "hidden": False, "inputModalities": ["text"],
     "supportedReasoningEfforts": [{"reasoningEffort": "low"}]},
], "nextCursor": None}


def _stub_binary(root: Path, name: str) -> str:
    path = root / name
    path.write_text("#!/bin/sh\necho 'codex-cli 0.0.0-matrix'\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _seed_matrix_fixture_state(root: Path) -> None:
    """The boot-time state e2e_app leaves behind: connections, a signed-in Default, its cache."""
    from infra.database import get_db

    binaries = {"claude-code": _stub_binary(root, "claude"), "codex": _stub_binary(root, "codex")}
    db = get_db()
    try:
        db.executemany(
            """INSERT OR REPLACE INTO models
               (id,harness,provider,provider_model_id,litellm_model,display_name,
                backend,source,enabled,available,context_window,supports_vision,
                supports_tools,supports_reasoning,default_temperature,
                default_max_tokens,metadata_json,discovered_at,last_seen_at,
                created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,'mock',1,1,?,1,1,1,NULL,8192,?,?,?,?,?)""",
            (
                (model_id, harness, harness, provider_model_id, litellm_model, display_name,
                 backend, context_window, json.dumps({"resolved_identity": provider_model_id}),
                 NOW, NOW, NOW, NOW)
                for (model_id, harness, provider_model_id, litellm_model, display_name,
                     backend, context_window) in ROWS
            ),
        )
        connect_fixture_harnesses(db, binaries, ROWS, NOW)
        db.commit()
    finally:
        db.close()


def _rearm_the_stale_check() -> None:
    """Back to a backend whose catalog clock has never been stamped, so the next check re-asks."""
    from infra.database import write_transaction

    with write_transaction(None, scope='test_rearm_catalog_clock') as connection:
        row = connection.execute("SELECT config FROM connections WHERE provider='codex'").fetchone()
        config = json.loads(row["config"]) if row["config"] else {}
        config.pop(CACHE_KEY, None)
        connection.execute("UPDATE connections SET config=? WHERE provider='codex'",
                           (json.dumps(config, sort_keys=True),))


class _Session:
    """The attributes ``prepare_session_launch`` / ``build_session_env`` read on a codex session."""

    control_only = False
    confined = False
    claude_dir = None
    corsia_thread_id = None
    corsia_turn_identity = None
    vendor_account_bound = False
    fork_id = None
    vendor_operation_kind = None
    # What the capture leaves behind for the pre-spawn check to read.
    vendor_account_id: str | None = None
    vendor_cache_receipt: dict | None = None

    def __init__(self, source_home: str, runtime_home: str) -> None:
        self.source_codex_home = source_home
        self.codex_home = runtime_home
        self.catalog_model_id = "codex/fixture-codex"


def _account_id() -> str:
    from infra.database import get_db

    db = get_db()
    try:
        return str(resolve_account_id("codex", db=db))
    finally:
        db.close()


def _launch_session(account_id: str) -> _Session:
    homes = homes_for(get_account(account_id))
    return _Session(str(homes.codex_source), str(homes.codex_runtime))


def _stored_receipt(account_id: str) -> dict:
    return dict(discovery_record(get_account(account_id))["discovery"]["cache_receipt"])


def _capture(session: _Session) -> dict:
    """The send's first DB hop, returning the receipt it captured.

    Admission may still refuse the launch for its own reasons; the capture this test is about
    happens before any of them, so both are asserted here rather than let through silently.
    """
    try:
        prepare_session_launch(session, "codex")
    except Exception as admission:
        assert session.vendor_cache_receipt is not None, f"capture never happened: {admission!r}"
    assert session.vendor_account_id is not None, (
        "a launch that cannot name its account has nothing to re-read"
    )
    assert session.vendor_cache_receipt is not None, "the capture left no receipt to check"
    return dict(session.vendor_cache_receipt)


def _install_stub_discovery(monkeypatch, gate: asyncio.Event | None) -> None:
    """Replace only the Codex subprocess half of ``discover_codex_models``.

    The fresh cache bytes, the staging and the retirement closure are the real shapes; ``gate``
    stands in for the model/list round trip.
    """

    async def discover(binary: str, *, context=None) -> StagedDiscovery:
        if gate is not None:
            await gate.wait()
        persistent_home = Path(context.runtime_home)
        fresh_home = Path(tempfile.mkdtemp(prefix=".corsia-codex-model-discovery-",
                                           dir=persistent_home.parent))
        fresh_cache = fresh_home / "models_cache.json"
        # Exactly what the L3 fixture binary leaves in its CODEX_HOME on model/list
        # (matrix_harness_fixture: the first slug only), so the bytes match a real run.
        fresh_cache.write_text(json.dumps(
            {"models": [{"slug": PUBLISHED_SLUG, "multi_agent_version": None}]},
        ), encoding="utf-8")

        def cleanup() -> None:
            shutil.rmtree(fresh_home, ignore_errors=True)

        stage = ModelCacheStage.prepare(fresh_cache, persistent_home / "models_cache.json")
        return StagedDiscovery({"data": MODEL_LIST["data"], "nextCursor": None},
                               usage_report=None, cache_stage=stage, cleanup_owner=cleanup)

    original = harness_models._ADAPTERS["codex"]
    monkeypatch.setitem(harness_models._ADAPTERS, "codex", (discover, original[1], original[2]))


def _governed_slugs(session: _Session) -> list[str]:
    """The slugs the launch wrote its governed catalog from."""
    governed = Path(session.codex_home) / "corsia-model-catalog.json"
    assert governed.is_file(), governed
    return [model["slug"] for model in json.loads(governed.read_text())["models"]]


@pytest.mark.real_harness_cli
async def test_a_refresh_publishing_mid_launch_launches_on_the_committed_receipt(tmp_path, monkeypatch):
    """The thread-create twin: the scheduled check publishes inside the capture-to-check window.

    ``POST /api/threads`` SCHEDULES a catalog check on a known selector and never awaits it, so the
    send's launch overlaps it. Before this fix that collision ended the Turn with
    ``account_model_cache_changed``; now the launch runs on what the account committed.
    """
    await run_in_db(_seed_matrix_fixture_state, tmp_path)
    gate = asyncio.Event()
    _install_stub_discovery(monkeypatch, gate)
    harness_refresh._PROBED.clear()
    harness_refresh._PENDING.clear()
    account_id = await run_in_db(_account_id)
    await run_in_db(_rearm_the_stale_check)
    reason = await run_in_db(cache_refresh_reason, "codex", harness_version="codex-cli 0.0.0-matrix")
    assert reason == "missing", "the clock is unarmed, so the scheduled check does refresh"
    cache_path = Path((await run_in_db(_stored_receipt, account_id))["path"])

    session = await run_in_db(_launch_session, account_id)
    captured = await run_in_db(_capture, session)
    gate.set()  # the writer's discovery round trip is what the send races
    harness_refresh.schedule_refresh_for_selections(["codex/fixture-codex"])
    check = harness_models._CHECK_TASKS.get("codex")
    assert check is not None, "thread create on a known selector schedules a background check"
    await check

    current = await run_in_db(_stored_receipt, account_id)
    assert current != captured and validate_cache(current, cache_path) is True
    assert validate_cache(captured, cache_path) is False, "the capture really was superseded"

    env = await run_in_db(build_session_env, session)

    assert env["CODEX_HOME"] == session.codex_home
    # The refreshed cache carries one slug where the boot-time fixture cache carries two, so this
    # also shows the launch governed the republished file the committed receipt names.
    assert _governed_slugs(session) == [PUBLISHED_SLUG]


@pytest.mark.real_harness_cli
async def test_the_boot_time_sweep_publishing_mid_launch_launches_too(tmp_path, monkeypatch):
    """Production's own first-boot race: the startup sweep publishes while the first turn launches.

    ``app_lifecycle`` starts the startup sweep as a boot task and a forced re-ask always refreshes,
    so every backend start publishes. This is the turn a person on a real machine loses.
    """
    await run_in_db(_seed_matrix_fixture_state, tmp_path)
    gate = asyncio.Event()
    _install_stub_discovery(monkeypatch, gate)
    claude = harness_models._ADAPTERS["claude-code"]

    async def claude_unavailable(binary: str, *, context=None):
        raise RuntimeError("this test drives codex only")

    monkeypatch.setitem(harness_models._ADAPTERS, "claude-code",
                        (claude_unavailable, claude[1], claude[2]))
    harness_refresh._PROBED.clear()
    harness_refresh._PENDING.clear()
    account_id = await run_in_db(_account_id)
    cache_path = Path((await run_in_db(_stored_receipt, account_id))["path"])

    sweep = asyncio.create_task(harness_refresh.refresh_harness_catalogs(reason="startup"))
    await asyncio.sleep(0)
    session = await run_in_db(_launch_session, account_id)
    captured = await run_in_db(_capture, session)
    gate.set()
    await sweep

    assert validate_cache(captured, cache_path) is False, "the sweep republished as the send launched"

    env = await run_in_db(build_session_env, session)

    assert env["CODEX_HOME"] == session.codex_home
    assert _governed_slugs(session) == [PUBLISHED_SLUG]


def _stage_bundle(target: Path, slug: str) -> StagedDiscovery:
    """One refresh's staged cache, in the shape ``commit_discovery_bundle`` publishes."""
    root = Path(tempfile.mkdtemp(prefix='superseded-bundle-', dir=target.parent))
    fresh = root / 'models_cache.json'
    fresh.write_text(json.dumps({'models': [{'slug': slug}]}))
    return StagedDiscovery({}, cache_stage=ModelCacheStage.prepare(fresh, target),
                           cleanup_owner=lambda: shutil.rmtree(root, ignore_errors=True))


def _bundle(db, account, tmp_path):
    """A ready account with its own published cache file and the committed receipt that names it."""
    from connections.account_discovery_types import capture_discovery_context
    from connections.account_evidence import mark_discovery

    _ready(db, account)
    context = capture_discovery_context('codex', account_id=account['id'], db=db)
    target = Path(context.runtime_home) / 'models_cache.json'
    prior = tmp_path / 'prior-cache.json'
    prior.write_text(json.dumps({'models': [{'slug': 'Prior'}]}))
    prior_receipt = ModelCacheStage.prepare(prior, target).promote()
    assert mark_discovery(account['id'], receipt=context.receipt, status='ready',
                          models={'codex/prior': {'available': True}}, cache_receipt=prior_receipt, db=db)
    db.commit()
    return context, target, prior_receipt


def _publish(db, account, context, target, slug) -> dict:
    """One real refresh: commit the new receipt, then publish the file it names. Returns the receipt."""
    from connections.account_discovery_commit import commit_discovery_bundle

    staged = _stage_bundle(target, slug)
    result = commit_discovery_bundle('codex', staged, [{'selector_id': slug.lower(), 'available': True}],
                                     context=context, harness_version='synthetic', db=db)
    staged.close()
    assert result.status == 'ready', result
    db.commit()
    receipt = discovery_record(get_account(account['id'], db=db))['discovery']['cache_receipt']
    assert validate_cache(receipt, target)
    return receipt


def _write_catalog(account, target, receipt, tmp_path) -> str:
    """The launch's pre-spawn catalog write, on the account its session is bound to."""
    from subagents.codex_env import _write_governed_model_catalog

    destination = tmp_path / 'governed'
    destination.mkdir(exist_ok=True)
    output = _write_governed_model_catalog(source=Path(account['source_home']), destination=destination,
                                           catalog_source=target, cache_receipt=receipt,
                                           cache_account_id=account['id'])
    return json.loads(output.read_text())['models'][0]['slug']


def _refused(db, account, target, receipt, tmp_path) -> None:
    """The launch refuses, and the refusal writes nothing that could read as a healthy account."""
    stored = 'SELECT discovery_json FROM vendor_accounts WHERE id=?'
    before = db.execute(stored, (account['id'],)).fetchone()['discovery_json']
    with pytest.raises(CodexModelCacheChanged):
        _write_catalog(account, target, receipt, tmp_path)
    db.commit()
    assert db.execute(stored, (account['id'],)).fetchone()['discovery_json'] == before


def test_a_superseded_capture_launches_on_the_committed_pair(accounts, tmp_path):
    """A receipt the account has replaced is re-read once and paired with the file it names."""
    db, _, custom, _ = accounts
    context, target, captured = _bundle(db, custom, tmp_path)
    current = _publish(db, custom, context, target, 'Committed')

    assert validate_cache(captured, target) is False
    assert _write_catalog(custom, target, captured, tmp_path) == 'Committed'
    assert current['account_id'] == custom['id']


def test_a_current_receipt_that_no_longer_validates_still_refuses(accounts, tmp_path):
    """The account's own committed receipt failing the check is a real mismatch, not a stale capture."""
    db, _, custom, _ = accounts
    context, target, captured = _bundle(db, custom, tmp_path)
    _publish(db, custom, context, target, 'Committed')
    target.write_text(json.dumps({'models': [{'slug': 'Foreign'}]}), encoding='utf-8')

    current = discovery_record(get_account(custom['id'], db=db))['discovery']['cache_receipt']
    assert validate_cache(current, target) is False
    _refused(db, custom, target, captured, tmp_path)


def test_a_changed_file_with_no_committed_receipt_behind_it_still_refuses(accounts, tmp_path):
    """A changed file nobody committed a receipt for has nothing to re-read: the launch fails closed."""
    from connections.account_discovery_types import capture_discovery_context
    from connections.account_evidence import mark_discovery

    db, _, custom, _ = accounts
    context, target, captured = _bundle(db, custom, tmp_path)
    _publish(db, custom, context, target, 'Committed')
    target.write_text(json.dumps({'models': [{'slug': 'Foreign'}]}), encoding='utf-8')
    login = capture_discovery_context('codex', account_id=custom['id'], db=db).receipt
    assert mark_discovery(custom['id'], receipt=login, status='ready',
                          models={'codex/foreign': {'available': True}}, cache_receipt=None, db=db)
    db.commit()

    _refused(db, custom, target, captured, tmp_path)


@pytest.mark.parametrize('carried', ['another_account', 'another_home'],
                         ids=lambda value: 'current_receipt_names_' + value)
def test_a_current_receipt_that_is_not_this_accounts_cache_still_refuses(accounts, tmp_path, carried):
    """A receipt from another account, or naming another home, is never paired with these bytes."""
    from connections.account_evidence import store_record

    db, _, custom, third = accounts
    context, target, captured = _bundle(db, custom, tmp_path)
    current = _publish(db, custom, context, target, 'Committed')
    foreign = (dict(current, account_id=third['id']) if carried == 'another_account'
               else dict(current, path=str(Path(third['runtime_home']) / 'models_cache.json')))

    # What a mis-stamped or moved record would look like to the launch: still this account's own
    # stored receipt, so only these two guards keep another cache from being governed as this one.
    record = discovery_record(get_account(custom['id'], db=db))
    record['discovery']['cache_receipt'] = foreign
    store_record(custom['id'], record, db=db)
    db.commit()

    _refused(db, custom, target, captured, tmp_path)
    if carried == 'another_account':
        assert validate_cache(foreign, target), (
            "that arm carries the same file this launch captured, so only the owner guard refuses it"
        )


def test_an_account_with_no_committed_receipt_never_launches_and_never_reads_ready(accounts, tmp_path):
    """A failing account with no cache receipt stays refused, and stays failing.

    A failed refresh run leaves a login's last good discovery in place (``mark_discovery`` keeps it
    beside the failure), so this is the state that has nothing to fall back on: discovery never
    published, the file in the account's home one the CLI wrote there itself.
    """
    from connections.account_discovery_types import capture_discovery_context
    from connections.account_evidence import mark_discovery

    db, _, custom, _ = accounts
    home = Path(custom['runtime_home'])
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    seed = tmp_path / 'cli-cache.json'
    seed.write_text(json.dumps({'models': [{'slug': 'CliOwnWrite'}]}), encoding='utf-8')
    target = home / 'models_cache.json'
    captured = ModelCacheStage.prepare(seed, target).promote()
    login = capture_discovery_context('codex', account_id=custom['id'], db=db).receipt
    assert mark_discovery(custom['id'], receipt=login, status='failed', cause='harness_unavailable',
                          models={}, cache_receipt=None, db=db)
    db.commit()
    # The CLI rewrote its own cache after this launch captured it: the capture no longer validates
    # and the account has committed nothing behind it.
    target.write_text(json.dumps({'models': [{'slug': 'Replaced'}]}), encoding='utf-8')
    assert validate_cache(captured, target) is False

    _refused(db, custom, target, captured, tmp_path)

    discovery = discovery_record(get_account(custom['id'], db=db))['discovery']
    assert discovery['status'] == 'failed' and discovery['cache_receipt'] is None
