"""Schema v113 retypes local image uploads without reading their files."""

from __future__ import annotations


from tests.v041_database import fresh_database, upgraded_v041
import pytest


@pytest.mark.parametrize("build", [fresh_database, upgraded_v041])
def test_the_upload_lookup_searches_by_path(build):
    plan = build().execute(
        "EXPLAIN QUERY PLAN "
        "SELECT integration, type, external_id FROM artifact_identities "
        "WHERE integration='upload' AND type IN (?, ?) AND path=? "
        "AND state='active' ORDER BY type='image' DESC LIMIT 1",
        ("upload", "image", "/workspace/.threads/main/uploads/image-id/photo.png"),
    ).fetchall()

    # Two indexes hold the path; either one keeps the lookup off a full scan.
    assert plan[0][-1].startswith("SEARCH artifact_identities USING INDEX") and "(path=?)" in plan[0][-1]
