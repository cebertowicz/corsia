"""An action over a review limit is refused with that limit, and the lease stays active."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from host_access.shell_view import MAX_COMMAND_WORDS
from infra.host_access_lease_types import MAX_ACTION_DESCRIPTOR_CHARS
from tests.test_host_access_authority_capsule import (  # noqa: F401
    _action_review,
    _activate,
    _clear_process_private_owners,
    _seed_thread,
)

_TOO_MANY_WORDS = " ".join(["x"] * (MAX_COMMAND_WORDS + 1))
_LONG_WORD = "python3 -c '" + "x=1;" * 4250 + "'"
_LONG_IN_TOTAL = "echo " + " ".join(["fifteen-letters"] * 1000)
_LONG_HEREDOC = "cat <<'END'\n" + "one line of the body\n" * 740 + "END"

_WORD_LIMIT = f"at most {MAX_COMMAND_WORDS:,} words"
_LENGTH_LIMIT = f"the limit is {MAX_ACTION_DESCRIPTOR_CHARS:,}"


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


def _prepared(tool_name: str, params: dict):
    from tools.host_access_gate import _prepare_action

    action = _prepare_action(tool_name, params, tool=None)
    assert action is not None
    return action


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "limit"),
    [
        (_TOO_MANY_WORDS, _WORD_LIMIT),
        (_LONG_WORD, _LENGTH_LIMIT),
        (_LONG_IN_TOTAL, _LENGTH_LIMIT),
        (_LONG_HEREDOC, _LENGTH_LIMIT),
    ],
    ids=["many-words", "long-word", "long-in-total", "long-heredoc"],
)
async def test_a_command_over_a_limit_is_refused_before_review(
    isolated_db, monkeypatch, tmp_path, command, limit,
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
    assert limit in message
    assert "read that file" in message
    assert reviewed == []

    # The same lease still reviews and permits the next command.
    lease = await supervisor.resolve_active_host_access_lease("root")
    assert lease is not None
    assert (lease["id"], lease["state"]) == (active["id"], "active")
    authorization = await _authorize(gate, tmp_path, "echo ok")
    assert authorization._permit is not None
    assert reviewed == ["bash"]


@pytest.mark.asyncio
async def test_a_command_at_the_length_limit_is_reviewed_and_recorded(
    isolated_db, monkeypatch, tmp_path,
):
    """The refusal starts exactly where the lease store stops recording."""
    from host_access import supervisor
    from tools import host_access_gate as gate

    params = {"command": "echo x", "host": True, "working_dir": str(tmp_path)}
    room = MAX_ACTION_DESCRIPTOR_CHARS - len(_prepared("bash", params).descriptor_json)
    longest = "echo x" + "x" * room

    _seed_thread("root")
    await _activate(monkeypatch, supervisor, "root")

    async def review_action(_target, _application, _action):
        return _action_review()

    monkeypatch.setattr(supervisor, "_invoke_action_review", review_action)

    authorization = await _authorize(gate, tmp_path, longest)
    assert authorization._permit is not None

    with pytest.raises(gate.HostAccessBlocked, match=_LENGTH_LIMIT):
        await _authorize(gate, tmp_path, longest + "x")
    assert (await _authorize(gate, tmp_path, "echo ok"))._permit is not None


def test_a_command_at_the_word_limit_can_be_shown_to_a_reviewer(tmp_path):
    command = " ".join(["x"] * MAX_COMMAND_WORDS)
    action = _prepared("bash", {"command": command, "working_dir": str(tmp_path)})

    assert len(action.review_descriptor()["command"]["tokens"]) == MAX_COMMAND_WORDS


def test_the_length_limit_holds_for_an_action_that_is_not_a_command(tmp_path):
    from tools.host_access_errors import HostAccessBlocked

    target = tmp_path / "notes.txt"
    target.write_text("a")
    edits = [{"old_string": f"a{n}", "new_string": f"b{n}"} for n in range(200)]
    action = _prepared("multi_edit", {"path": str(target), "edits": edits})

    with pytest.raises(HostAccessBlocked) as refused:
        action.review_descriptor()

    message = str(refused.value)
    assert _LENGTH_LIMIT in message
    assert f"is {len(action.descriptor_json):,} characters" in message
    assert "Bash" not in message


@pytest.mark.asyncio
async def test_a_command_that_needs_no_review_has_no_length_limit(
    isolated_db, monkeypatch, tmp_path,
):
    from host_access import supervisor
    from tools import host_access_gate as gate

    _seed_thread("root")
    await _activate(monkeypatch, supervisor, "root")

    for command in (_TOO_MANY_WORDS, _LONG_IN_TOTAL):
        authorization = await _authorize(gate, tmp_path, command, host=False)
        assert authorization._permit is None
