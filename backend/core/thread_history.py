"""History preparation for a provider call, and repair of stranded tool rows.

Thread auto-naming is in thread_naming.py.
"""

from __future__ import annotations

from infra import database as _database

from core.thread_naming import generate_thread_title  # noqa: F401


def repair_stranded_tool_lineage(thread_id: str) -> int:
    """Quarantine crash-stranded provisional tool rows so replay can rebuild.

    Returns how many rows were durably quarantined. Zero means the lineage
    failure was not this crash shape and must stay loud.
    """
    from core.tool_result_binding import quarantine_stranded_tool_results

    with _database.write_transaction(None, scope="repair_stranded_tool_lineage") as db:
        repaired = quarantine_stranded_tool_results(
            thread_id=thread_id, db=db,
        )
        return repaired


def _merge_consecutive_assistants(messages: list[dict]) -> list[dict]:
    """Merge adjacent text-only assistant fragments.

    Tool-bearing rows are durable Assistant-Step boundaries. Crossing either
    side of one would move later text or calls into the wrong step.
    """
    if not messages:
        return messages

    merged: list[dict] = []

    for msg in messages:
        if not merged or msg["role"] != "assistant":
            merged.append(msg)
            continue

        prev = merged[-1]
        if prev["role"] != "assistant":
            merged.append(msg)
            continue
        if prev.get("tool_calls") or msg.get("tool_calls"):
            merged.append(msg)
            continue

        prev_content = prev.get("content") or ""
        curr_content = msg.get("content") or ""
        if prev_content and curr_content:
            prev["content"] = prev_content + "\n\n" + curr_content
        elif curr_content:
            prev["content"] = curr_content

        prev_tc = prev.get("tool_calls", [])
        curr_tc = msg.get("tool_calls", [])
        if curr_tc:
            prev["tool_calls"] = prev_tc + curr_tc

    return merged


def prepare_history_for_llm(messages: list[dict]) -> list[dict]:
    """Merge text fragments and repair tool pairing without crossing steps."""
    messages = _merge_consecutive_assistants(messages)
    messages = _fix_tool_pairing(messages)
    return messages


def _fix_tool_pairing(messages: list[dict]) -> list[dict]:
    """Fix tool_call/tool_result pairing issues.

    - Assistant with tool_calls but missing results → add synthetic "[interrupted]" results
    - Tool results without matching assistant tool_calls → drop
    - Tool results that don't match preceding assistant → drop
    """
    if not messages:
        return messages

    result: list[dict] = []
    i = 0
    while i < len(messages):
        msg = messages[i]

        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            tc_ids = {tc["id"] for tc in msg["tool_calls"] if isinstance(tc, dict) and "id" in tc}
            tool_msgs = []
            j = i + 1
            while j < len(messages) and messages[j].get("role") == "tool":
                tool_msgs.append(messages[j])
                j += 1

            found_ids = {tm["tool_call_id"] for tm in tool_msgs
                         if tm.get("tool_call_id") in tc_ids}
            missing_ids = tc_ids - found_ids

            result.append(msg)

            for tm in tool_msgs:
                if tm.get("tool_call_id") in tc_ids:
                    result.append(tm)

            if missing_ids:
                for mid in missing_ids:
                    name = "unknown"
                    for tc in msg["tool_calls"]:
                        if isinstance(tc, dict) and tc.get("id") == mid:
                            func = tc.get("function", {})
                            name = func.get("name", "unknown")
                            break
                    result.append({
                        "role": "tool",
                        "tool_call_id": mid,
                        "name": name,
                        "content": "[Tool execution was interrupted]",
                    })

            i = j
        elif msg.get("role") == "tool":
            i += 1
        else:
            result.append(msg)
            i += 1

    return result
