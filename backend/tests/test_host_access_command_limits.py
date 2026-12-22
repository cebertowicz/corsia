"""A leased command over the descriptor limits is refused with the limits, and the lease stays active."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_host_access_authority_capsule import (  # noqa: F401
    _action_review,
    _activate,
    _clear_process_private_owners,
    _seed_thread,
)

_MANY_WORDS = "echo " + " ".join(f"w{number}" for number in range(1100))
_LONG_WORD = "python3 -c '" + "x=1;" * 4250 + "'"


async def _authorize(gate, tmp_path, command: str, *, host: bool = True):
    return await gate.authorize_host_action(
        thread_id="root",
        project_id=None,
        tool=SimpleNamespace(
            _workspace=tmp_path,
            _allowed_dir=None,
            working_dir=str(tmp_path),
            default_timeout=120,
        ),
        tool_name="bash",
        params={"command": command, "host": host},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [_MANY_WORDS, _LONG_WORD], ids=["many-words", "long-word"])
async def test_a_command_over_the_limits_is_refused_before_review(
    isolated_db, monkeypatch, tmp_path, command,
):
    from host_access import supervisor
    from tools import host_access_gate as gate

    _seed_thread("root")
    active = await _activate(monkeypatch, supervisor, "root")
    reviewed: list[str] = []

    async def review_action(_target, _application, action):
        reviewed.append(action["tool_name"])
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)

    with pytest.raises(gate.HostAccessBlocked) as refused:
        await _authorize(gate, tmp_path, command)

    message = str(refused.value)
    assert "Nothing ran." in message
    assert "1,024 words" in message and "16,000 characters" in message
    assert reviewed == []

    # The same lease still reviews and permits the next command.
    lease = await supervisor.resolve_active_host_access_lease("root")
    assert lease is not None
    assert (lease["id"], lease["state"]) == (active["id"], "active")
    authorization = await _authorize(gate, tmp_path, "echo ok")
    assert authorization._permit is not None
    assert reviewed == ["bash"]


@pytest.mark.asyncio
async def test_a_command_that_needs_no_review_has_no_length_limit(
    isolated_db, monkeypatch, tmp_path,
):
    from host_access import supervisor
    from tools import host_access_gate as gate

    _seed_thread("root")
    await _activate(monkeypatch, supervisor, "root")

    authorization = await _authorize(gate, tmp_path, _MANY_WORDS, host=False)

    assert authorization._permit is None
