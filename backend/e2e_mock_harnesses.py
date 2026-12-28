"""The matrix's fixture Claude Code and Codex: their connections and the signed-in accounts they run on."""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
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
            sign_in_default(harness, [row for row in rows if row[1] == harness], db=connection)
            if harness == "codex" and codex_version is not None:
                # The envelope is the clock the stale check reads, so it carries this sweep's moment
                # rather than the fixed date the seeded catalog rows carry: an old date reads as stale
                # and the check re-asks the harness anyway.
                record_refresh_attempt(harness, harness_version=codex_version, source=CODEX_SOURCE,
                                       timestamp=utc_now_iso(), error=None, db=connection)


def _probed_version(binary: str) -> str:
    """The version the catalog check will read for this binary, so the stamped envelope matches it.

    It is read by the check's own reader, ``connections.harness_models.binary_version``, so the
    command, its time limit and the version pattern stay the product's. Naming the version instead,
    or reading it some other way, would let the two drift apart: an envelope carrying a version the
    check does not read makes it re-ask the harness, which is what #3717 is about.
    The reader is async and this seeding is synchronous code called from inside the app's lifespan,
    where an event loop is already running, so it gets a loop of its own on a one-off thread.
    """
    from connections.harness_models import binary_version

    with ThreadPoolExecutor(max_workers=1) as reader:
        return reader.submit(asyncio.run, binary_version(binary)).result()


def sign_in_default(harness: str, rows, *, db) -> None:
    """A signed-in Default whose ready discovery lists the fixture models.

    The catalog reads a harness model's availability and window from discovery alone, so each
    fixture row is listed as that row describes it.
    A Codex launch also needs the model cache that discovery published (its tools are governed from it),
    so the Codex Default carries one listing the fixture slugs.
    Idempotent, so a crash-restart over the same state keeps the account its threads are bound to.
    """
    from connections.vendor_accounts import default_on_first_signin, resolve_account_id

    if resolve_account_id(harness, db=db) is not None:
        return
    account = signed_in_account(harness, "Default", db=db)
    default_on_first_signin(account, db=db)
    publish_discovery(account, rows, db=db)
    logger.info("Fixture {} account signed in: {}", harness, account["id"])


def signed_in_account(harness: str, name: str, *, db) -> dict:
    """A new signed-in account; a Codex one holds the auth file its launch needs."""
    from connections.vendor_accounts import add_account, set_account_state

    account = add_account(harness, name, db=db)
    if harness == "codex":
        (Path(account["source_home"]) / "auth.json").write_text(json.dumps(_CODEX_AUTH))
    return set_account_state(account["id"], "signed_in", expected_revision=account["revision"], db=db)


def publish_discovery(account: dict, rows, *, db) -> None:
    """Mark the account's discovery ready with the fixture rows, and for Codex publish its model cache."""
    from connections.account_evidence import mark_discovery
    from connections.account_receipts import capture_receipt

    harness = account["provider"]
    receipt = capture_receipt(harness, account_id=account["id"], db=db)
    models = {model_id: {"available": True, "context_window": window, "display_name": display_name,
                         "resolved_identity": slug}
              for model_id, _, slug, _, display_name, _, window in rows}
    slugs = [row[2] for row in rows]
    cache = _codex_model_cache(Path(account["runtime_home"]), slugs) if harness == "codex" else None
    if not mark_discovery(account["id"], receipt=receipt, status="ready", models=models,
                          cache_receipt=cache, db=db):
        raise RuntimeError(f"fixture {harness} account discovery was not published")


def _codex_model_cache(runtime_home: Path, slugs) -> dict:
    """Publish the fixture slugs as the account's model cache, the way discovery stages one."""
    from connections.model_cache_stage import ModelCacheStage

    runtime_home.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = runtime_home / ".models_cache.fixture.json"
    fresh.write_text(json.dumps({"models": [{"slug": slug, "multi_agent_version": None} for slug in slugs]}))
    return ModelCacheStage.prepare(fresh, runtime_home / "models_cache.json").promote()
