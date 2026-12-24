"""Seed the install's designated CORSIA agent for a test that calls a tool as it."""

from __future__ import annotations

import json

CORSIA_AGENT_ID = "corsia-agent"


def seed_corsia_agent() -> dict[str, str]:
    """Add the agent's thread and designation; return the caller a tool call carries."""
    from infra.database import get_db

    db = get_db()
    try:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,created_at,updated_at) "
            "VALUES (?,'user','CORSIA','native/test','t','t')",
            (CORSIA_AGENT_ID,),
        )
        db.execute(
            "INSERT INTO settings (key,value,updated_at) VALUES ('corsia_agent_thread_id',?,'t')",
            (json.dumps({"session_id": CORSIA_AGENT_ID}),),
        )
        db.commit()
    finally:
        db.close()
    return {"_thread_id": CORSIA_AGENT_ID}
