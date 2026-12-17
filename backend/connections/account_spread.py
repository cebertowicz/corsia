"""Transaction-local assignment counts and stable automatic account ranking."""
from collections import defaultdict


ASSIGNMENT_QUERY = """SELECT t.model, b.account_id, COUNT(*) AS assigned
FROM thread_vendor_accounts b CROSS JOIN threads t
WHERE t.id=b.thread_id AND b.provider=? AND (? IS NULL OR t.user_id=?)
  AND t.lifecycle_state='active' AND t.dormant_at IS NULL
  AND t.archived_at IS NULL AND t.purged_at IS NULL
  AND (COALESCE(t.agent_enabled, 0)=0 OR t.agent_status='active')
GROUP BY t.model, b.account_id
"""


def assignment_counts(provider: str, *, user_id: str | None, db) -> dict[str, int]:
    """Count only current-model assignments; resolve each distinct model once."""
    from infra.vendor_turn_binding import model_vendor

    rows = db.execute(ASSIGNMENT_QUERY, (provider, user_id, user_id)).fetchall()
    models = {str(row['model'] or '') for row in rows}
    vendors = {model: model_vendor(model, db=db) for model in models}
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        if vendors[str(row['model'] or '')] == provider:
            counts[str(row['account_id'])] += row['assigned']
    return dict(counts)


def ranked_accounts(accounts: list[dict], provider: str, *, user_id: str | None, db,
                    counts: dict[str, int] | None = None) -> list[dict]:
    """Rank admitted accounts by current assignments and immutable stable ties."""
    if len(accounts) < 2:
        # One candidate needs no ranking, so the assignment read is skipped.
        return list(accounts)
    if counts is None:
        counts = assignment_counts(provider, user_id=user_id, db=db)
    return sorted(accounts, key=lambda item: (counts.get(item['id'], 0), item['created_at'], item['id']))
