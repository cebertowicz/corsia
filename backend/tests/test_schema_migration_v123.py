"""Schema 122 -> 123: stable connected-app identity and explicit reach."""

from __future__ import annotations

import pytest

from tests.v041_database import fresh_database, upgraded_v041


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_connected_apps_has_identity_reach_and_audit_tables(build) -> None:
    db = build()
    assert [row[1] for row in db.execute("PRAGMA table_info(connected_apps)")] == [
        "id", "name", "config_json", "state", "state_since", "reach_mode",
        "outside_projects", "revision", "created_by_thread_id", "pending_config_json",
        "pending_previous_state", "pending_actor_thread_id", "created_at", "updated_at",
    ]
    assert [row[1] for row in db.execute("PRAGMA table_info(connected_app_reach)")] == [
        "app_id", "project_id",
    ]
    assert [row[1] for row in db.execute("PRAGMA table_info(connected_app_audit)")] == [
        "id", "created_at", "actor_kind", "actor_id", "app_id", "action",
        "reach_from_json", "reach_to_json",
    ]
