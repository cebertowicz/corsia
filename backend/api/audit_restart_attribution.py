"""Read restart instruction and tool estimates within the next install's prefix."""

import json
import sqlite3

# VM steps per checkpoint, measured on disposable copies at the install's size
# (1x: 3.58M messages, 1,720 turns) and 10x, 7-day window (470 checkpoints):
# manifest mean 89 / 201, max 1,069 / 10,555; receipt mean 63 / 50, max
# 4,219 / 62. Indexes: turns by thread, messages by (thread_id, seq). These are
# observed, not worst-case caps: the manifest walk starts at the thread's first
# turn, and absent a next install both walks can reach the thread's end.
# Life ends at the first turn in insertion order started after the next install.
# Caller-provided and future-dated started_at can cut it early; later backdated
# turns remain outside the prefix.
_RESTART_MANIFEST_SQL = (
    "SELECT context_manifest_id, julianday(started_at)>=julianday(?) AS eligible, "
    "julianday(started_at)>julianday(?) AS past FROM active_turns "
    "WHERE thread_id=? ORDER BY turn_order"
)
_MANIFEST_TOKENS_SQL = (
    "SELECT coalesce(sum(json_extract(je.value,'$.prompt_tokens')),0) AS tokens "
    "FROM json_each((SELECT entries_json FROM context_manifests WHERE id=?)) je"
)
# Life ends at the first message in insertion order created after the next install.
# Future-dated rows can cut the prefix early; later backdated rows are excluded.
_TOOL_RECEIPT_SQL = (
    "SELECT CASE WHEN json_type(metadata,'$.context_usage')='object' "
    "THEN json_extract(metadata,'$.context_usage') END AS receipt, "
    "julianday(created_at)>julianday(?) AS past FROM messages "
    "WHERE thread_id=? AND seq>? ORDER BY seq"
)


def _measure_instructions(part: dict, db: sqlite3.Connection, thread_id: str,
                          installed_at: str | None, next_install: str | None = None) -> None:
    """The restart Turn's manifest token sum; missing means unavailable."""
    if installed_at is not None:
        for turn in db.execute(_RESTART_MANIFEST_SQL, (installed_at, next_install, thread_id)):
            if turn['past']:
                break
            if not turn['eligible']:
                continue
            if turn['context_manifest_id'] is not None:
                part['_values'].append(int(db.execute(
                    _MANIFEST_TOKENS_SQL, (turn['context_manifest_id'],)).fetchone()['tokens']))
                return
            break  # the restart turn has no manifest; a later turn's is not its value
    part['unavailable'] += 1


def _measure_tools(part: dict, db: sqlite3.Connection, harness: str, thread_id: str,
                   through_seq: int | None, next_install: str | None = None) -> None:
    """The first terminal receipt's tool_def_tokens after the boundary."""
    if harness not in ('claude-code', 'codex'):
        reason = 'native_unmeasured'
    else:
        reason = 'no_terminal_receipt_after_install'
        for row in db.execute(_TOOL_RECEIPT_SQL,
                              (next_install, thread_id, through_seq or 0)):
            if row['past']:
                break
            if row['receipt'] is None:
                continue
            receipt = json.loads(row['receipt']) if isinstance(row['receipt'], str) else row['receipt']
            if (isinstance(receipt, dict) and receipt.get('token_usage_available') is True
                    and receipt.get('token_source') == 'measured'
                    and isinstance(receipt.get('tool_def_tokens'), int)):
                part['_values'].append(receipt['tool_def_tokens'])
                return
            reason = 'receipt_not_measured'
            break
    part['null_reasons'][reason] = part['null_reasons'].get(reason, 0) + 1
