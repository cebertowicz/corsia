"""What the matrix fixture leaves the background catalog check to do.

A Codex launch reads the model cache its account's discovery published, and keeps the receipt for
the copy it read. The catalog check that thread create schedules re-asks the harness whenever the
connection carries no refresh envelope, and that re-ask republishes the file. When it lands between
a send capturing the receipt and its session checking it, the launch refuses and the person is told
to sign in again (#3717). The fixture leaves the envelope stamped, the way a successful sweep
leaves it, so the first check has nothing to re-ask.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from e2e_mock_catalog import seed_mock_catalog
from tests.contract.matrix_harness_fixture import install_fixture_binaries

# The fixed date the seeded catalog rows carry; an envelope dated like it only reads as stale.
SEEDED_DATE = "2026-01-01T00:00:00Z"


@pytest.fixture
def booted_fixture_harnesses(isolated_db, tmp_path, monkeypatch):
    """One boot's worth of mock catalog over the matrix's fixture binaries: connections, Defaults, caches."""
    monkeypatch.setattr("infra.config.RUNTIME_DIR", tmp_path / "runtime")
    binaries = install_fixture_binaries(tmp_path / "matrix")
    monkeypatch.setenv("CORSIA_E2E_CC_BINARY", binaries["claude-code"])
    monkeypatch.setenv("CORSIA_E2E_CODEX_BINARY", binaries["codex"])
    seed_mock_catalog()
    return binaries


def _codex_cache() -> Path:
    from connections.account_evidence import discovery_record
    from connections.vendor_accounts import get_account, resolve_account_id
    from infra.database import get_db

    db = get_db()
    try:
        account_id = resolve_account_id("codex", db=db)
        assert account_id, "a boot signs the Codex Default in"
        receipt = discovery_record(get_account(account_id, db=db))["discovery"]["cache_receipt"]
    finally:
        db.close()
    return Path(receipt["path"])


def _identity(path: Path) -> tuple[int, int, int]:
    """What a published cache changes and rewritten content does not: the file behind the receipt."""
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


@pytest.mark.real_harness_cli
async def test_the_first_catalog_check_finds_nothing_to_re_ask(booted_fixture_harnesses):
    """The version the check reads for the fixture binary matches the envelope the boot stamped."""
    from connections import harness_models, harness_refresh

    probed = await harness_refresh._harness_version(
        "codex", booted_fixture_harnesses["codex"], forced=True)
    assert probed, "the check takes the version from the binary itself"
    assert harness_models.cache_refresh_reason("codex", harness_version=probed) is None, (
        "the fixture leaves the refresh envelope as a successful sweep leaves it"
    )

    cache = _codex_cache()
    before = _identity(cache)
    # What thread create schedules behind the person's send; awaited here so the outcome is visible.
    assert await harness_refresh.refresh_for_selections(["codex/fixture-codex"]) == []
    assert _identity(cache) == before, "nothing republished the account's model cache under the send"


@pytest.mark.real_harness_cli
async def test_only_a_matching_and_fresh_envelope_clears_the_check(booted_fixture_harnesses):
    """What the stamped envelope has to carry: the version the check reads, and this sweep's moment."""
    from connections import harness_models, harness_refresh
    from connections.harness_model_rows import CODEX_SOURCE
    from connections.harness_models import record_refresh_attempt
    from infra.database import get_db
    from infra.time import utc_now_iso

    probed = await harness_refresh._harness_version(
        "codex", booted_fixture_harnesses["codex"], forced=True)
    db = get_db()
    try:
        def stamp(version: str, timestamp: str):
            record_refresh_attempt("codex", harness_version=version, source=CODEX_SOURCE,
                                   timestamp=timestamp, error=None, db=db)
            db.commit()
            return harness_models.cache_refresh_reason("codex", harness_version=probed)

        assert stamp("9.9.9", utc_now_iso()) == "version_changed"
        assert stamp(probed, SEEDED_DATE) == "stale"
    finally:
        db.close()
