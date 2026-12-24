"""Schema v15 archives every active Codex thread handle once, and nothing else.

A resumed Codex provider thread keeps the tools it was started with, so after a
tool rename it can never reach the renamed tool. The migration archives each
active ``codex``/``thread`` identity the way ``registry.models.retire`` does, so
the thread's next Turn starts a fresh provider thread with the current tools.
"""

from __future__ import annotations

import json
from tests.v041_database import fresh_database

_ROLLOUT = {"rollout_path": "/rollouts/codex-live.jsonl", "reasoning_effort": "high"}


def _identity(db, artifact_id, integration, type_, external_id, state, metadata=None):
    db.execute(
        """INSERT INTO artifact_identities
           (id,integration,type,external_id,state,metadata,created_at,updated_at)
           VALUES (?,?,?,?,?,?,'t0','t0')""",
        (artifact_id, integration, type_, external_id, state,
         json.dumps(metadata) if metadata is not None else None),
    )


def _registration(db, registration_id, artifact_id, thread_id, relationship_state):
    db.execute(
        """INSERT INTO artifact_registrations
           (id,artifact_id,parent_thread_id,relationship_state,created_at,updated_at)
           VALUES (?,?,?,?,'t0','t0')""",
        (registration_id, artifact_id, thread_id, relationship_state),
    )


def test_fresh_schema_is_current_version() -> None:
    from infra.schema import SCHEMA_VERSION

    assert SCHEMA_VERSION == 234


def test_an_archived_handle_is_not_found_for_resume() -> None:
    from subagents.codex_runtime_support import codex_thread_registration

    db = fresh_database()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,created_at,updated_at) VALUES ('codex-worker','user-1','t0','t0')"
        )
        _identity(db, "live-codex", "codex", "thread", "provider-live", "active", _ROLLOUT)
        _registration(db, "live-owner", "live-codex", "codex-worker", "owner-active")
        assert codex_thread_registration("codex-worker", db) == (
            "provider-live", _ROLLOUT["rollout_path"], _ROLLOUT["reasoning_effort"],
        )

        db.execute("UPDATE artifact_identities SET state='archived' WHERE id='live-codex'")
        db.execute("UPDATE artifact_registrations SET relationship_state='subscriber-archived' WHERE id='live-owner'")

        assert codex_thread_registration("codex-worker", db) == (None, None, None)
    finally:
        db.close()
