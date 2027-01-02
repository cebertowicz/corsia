"""The series index serves the same cost figures from the hourly usage rollup as from the raw ledger."""
from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest

USER = {"id": "steve"}
THREADS: tuple[tuple[str, str | None, str | None, int], ...] = (
    ("agent", "project", None, 1),
    ("agent-child", None, "agent", 0),
    ("peer", "project", None, 0),
    ("other", "elsewhere", None, 0),
)
NOW = datetime(2026, 10, 14, 12, 30)


def _seed(db, rng: random.Random) -> None:
    for project in ("project", "elsewhere"):
        db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES (?,?,'t','t')", (project, project))
    for thread_id, project_id, parent_id, agent in THREADS:
        db.execute(
            "INSERT INTO threads (id,user_id,title,project_id,parent_thread_id,agent_enabled,agent_status,created_at,updated_at) "
            "VALUES (?, 'steve', ?, ?, ?, ?, 'active', 't', 't')",
            (thread_id, thread_id, project_id, parent_id, agent),
        )
    # Thirteen weeks up to now, so some rows land in the raw tail past the rollup.
    for index in range(800):
        created = NOW - timedelta(minutes=rng.randrange(60 * 24 * 91))
        db.execute(
            "INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,total_tokens,cost_usd,source,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (f"u{index}", rng.choice([row[0] for row in THREADS] + ["unscoped"]), rng.choice(("model-a", "model-b")),
             rng.randrange(50_000), rng.randrange(5_000), None, rng.choice((None, rng.random() * 3.7e-2)),
             rng.choice(("turn", "summary")), created.isoformat()),
        )
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(("project", "agent"), [("all", "none"), ("project", "none"), ("all", "agent")])
async def test_index_cost_from_the_rollup_equals_the_raw_ledger(isolated_db, project, agent):
    from api.measurement import measurement_index
    from api.usage_rollup import refresh_step, rollup_through
    from infra.database import get_db
    from infra.usage_rollup_schema import mark_late_insert

    db = get_db()
    try:
        _seed(db, random.Random(23))
        while refresh_step(db, NOW):
            pass
        db.commit()
        assert rollup_through(db)
        # A late receipt in a covered hour is read raw until a refresh rebuilds that hour.
        late = (NOW - timedelta(days=20)).isoformat()
        db.execute("INSERT INTO llm_usage (id,thread_id,model,prompt_tokens,completion_tokens,cost_usd,source,created_at) "
                   "VALUES ('late','agent','model-a',10,1,0.25,'turn',?)", (late,))
        mark_late_insert(db, late, NOW)
        db.commit()
        built = (await measurement_index(project=project, agent=agent, user=USER))["cost_metadata"]
        db.execute("UPDATE llm_usage_hourly_state SET built_through='' WHERE id=1")
        db.commit()
        raw = (await measurement_index(project=project, agent=agent, user=USER))["cost_metadata"]
    finally:
        db.close()
    assert built == raw
    assert raw["known_cost_usd"] > 0.25 and 0 < raw["unknown_cost_share"] < 1
