"""The matrix's fixture Claude Code and Codex: their connections and the signed-in accounts they run on."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from loguru import logger

# What a fixture Codex home holds: file-backed ChatGPT auth, the only kind a Codex launch accepts.
_CODEX_AUTH = {"auth_mode": "chatgpt", "tokens": {"id_token": "matrix-fixture"}}


def connect_fixture_harnesses(db, binaries: dict[str, str | None], rows, now: str) -> None:
    """Connect each configured fixture harness and sign in its Default: a harness runs only on its own account.

    ``rows`` are the fixture catalog rows, ``(model_id, harness, provider_model_id, ...)``.
    The Codex connection also carries a fresh refresh envelope, the way a successful catalog sweep
    leaves one: with none, every catalog trigger is armed to re-ask the harness, and the re-ask
    republishes the account's model cache under the first send's turn (#3717).
    """
    from connections.harness_model_rows import CODEX_SOURCE
    from connections.harness_models import record_refresh_attempt
    from infra.database import write_transaction
    from infra.time import utc_now_iso

    # Read the version before the write transaction: the read starts a process, and a process has no
    # business holding a write ticket open.
    codex_version = _probed_version(binaries["codex"]) if binaries.get("codex") else None
    with write_transaction(db, scope="fixture_harnesses") as connection:
        for harness, binary in binaries.items():
            if binary is None:
                continue
            config = {"binary": binary, "app_server": True} if harness == "codex" else {"binary": binary}
            connection.execute(
                """INSERT OR REPLACE INTO connections
                   (id,type,provider,config,status,scope,created_at,updated_at)
                   VALUES (?, 'cli', ?, ?, 'available', 'global', ?, ?)""",
                (f"mock-{harness}", harness, json.dumps(config), now, now),
            )
            _sign_in_default(harness, [row for row in rows if row[1] == harness], db=connection)
            if harness == "codex" and codex_version is not None:
                # The envelope is the clock the stale check reads, so it carries this sweep's moment
                # rather than the fixed date the seeded catalog rows carry: an old date reads as stale
                # and the check re-asks the harness anyway.
                record_refresh_attempt(harness, harness_version=codex_version, source=CODEX_SOURCE,
                                       timestamp=utc_now_iso(), error=None, db=connection)


def _probed_version(binary: str) -> str:
    """The version the catalog check will read for this binary, so the stamped envelope matches it.

    The check reads it through ``connections.harness_models.binary_version``, which is async; this
    seeding runs in synchronous start-up code, so the same command and the same version pattern are
    used here. Naming the version instead would let the two drift apart: an envelope carrying a
    version the check does not read makes it re-ask the harness, which is what #3717 is about.
    """
    from connections.harness_model_rows import VERSION

    read = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=10, check=False)
    match = VERSION.search(read.stdout)
    if read.returncode or match is None:
        detail = (read.stderr or "").strip() or "invalid output"
        raise RuntimeError(f"fixture harness {binary} --version failed: {detail}")
    return match.group(0)


def _sign_in_default(harness: str, rows, *, db) -> None:
    """A signed-in Default whose ready discovery lists the fixture models.

    The catalog reads a harness model's availability and window from discovery alone, so each
    fixture row is listed as that row describes it.
    A Codex launch also needs the model cache that discovery published (its tools are governed from it),
    so the Codex Default carries one listing the fixture slugs.
    Idempotent, so a crash-restart over the same state keeps the account its threads are bound to.
    """
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt
    from connections.vendor_accounts import add_account, default_on_first_signin, resolve_account_id, set_account_state

    if resolve_account_id(harness, db=db) is not None:
        return
    account = add_account(harness, "Default", db=db)
    if harness == "codex":
        (Path(account["source_home"]) / "auth.json").write_text(json.dumps(_CODEX_AUTH))
    account = set_account_state(account["id"], "signed_in", expected_revision=account["revision"], db=db)
    default_on_first_signin(account, db=db)
    receipt = capture_receipt(harness, account_id=account["id"], db=db)
    models = {model_id: {"available": True, "context_window": window, "display_name": display_name,
                         "resolved_identity": slug}
              for model_id, _, slug, _, display_name, _, window in rows}
    slugs = [row[2] for row in rows]
    cache = _codex_model_cache(Path(account["runtime_home"]), slugs) if harness == "codex" else None
    if not mark_discovery(account["id"], receipt=receipt, status="ready", models=models,
                          cache_receipt=cache, db=db):
        raise RuntimeError(f"fixture {harness} account discovery was not published")
    logger.info("Fixture {} account signed in: {}", harness, account["id"])


def _codex_model_cache(runtime_home: Path, slugs) -> dict:
    """Publish the fixture slugs as the account's model cache, the way discovery stages one."""
    from connections.model_cache_stage import ModelCacheStage

    runtime_home.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = runtime_home / ".models_cache.fixture.json"
    fresh.write_text(json.dumps({"models": [{"slug": slug, "multi_agent_version": None} for slug in slugs]}))
    return ModelCacheStage.prepare(fresh, runtime_home / "models_cache.json").promote()
