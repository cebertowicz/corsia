"""What an agent is told about the model switch it asked for, by the tool, the route and the command."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from delegation_fixtures import _TOKEN, client, deleg_db  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

_SOURCE = "omlx@local/qwen"
_TARGET = "anthropic/claude-3-5-sonnet"
_CAUSE = "the target cannot hold this history"


@pytest.fixture
def quiet_thread(deleg_db, monkeypatch):  # noqa: F811
    """An idle thread whose switch runs for real, with nothing sent to a browser or a model."""
    monkeypatch.setattr("subagents.cc_runtime.is_live", lambda _thread_id: False)
    monkeypatch.setattr("infra.state.broadcast_to_thread", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("thread.model_runtime.emit_product_event", lambda *_args, **_kwargs: None)
    deleg_db.execute(
        "INSERT INTO threads (id,user_id,model,title,created_at,updated_at) "
        "VALUES ('quiet','u-test',?,'Quiet','t','t')", (_SOURCE,),
    )
    deleg_db.commit()
    return deleg_db


@pytest.fixture
def refused(monkeypatch):
    """The destination can't be prepared, so the switch fails inside the call that asked for it."""
    from thread import model_pending
    from thread.model_state import ModelSwitchPreparationError

    async def refuse(_request):
        raise ModelSwitchPreparationError(_CAUSE)

    monkeypatch.setattr(model_pending, "_commit_fitting_switch", refuse)


def _route(client):  # noqa: F811
    return client.post(
        "/api/delegation/threads/quiet/set-model",
        headers={"Authorization": f"Bearer {_TOKEN}"},
        json={"model": _TARGET, "from_thread_id": "sender-self"},
    )


def _tool(**kwargs) -> str:
    from tools.delegation_model import DelegateSetModelTool

    return asyncio.run(DelegateSetModelTool().execute("quiet", _TARGET, _thread_id="sender-self", **kwargs))


def _by_route(client) -> dict:  # noqa: F811
    return _route(client).json()


def _by_tool(_client) -> dict:
    return json.loads(_tool())


def _switch_row(db) -> tuple:
    return tuple(db.execute(
        "SELECT model, switch_status, switch_error, switch_operation_id FROM threads WHERE id='quiet'").fetchone())


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
def test_a_switch_that_fails_inside_the_call_says_so_with_its_cause(client, quiet_thread, refused, ask):  # noqa: F811
    reply = ask(client)

    model, status, cause, operation_id = _switch_row(quiet_thread)
    assert (model, status, cause) == (_SOURCE, "failed", _CAUSE)
    assert reply == {
        "ok": False,
        "thread_id": "quiet",
        "status": "failed",
        "switched": False,
        "current_model": _SOURCE,
        "target_model": _TARGET,
        "operation_id": operation_id,
        "error": _CAUSE,
    }


def test_the_route_answers_a_failed_switch_with_a_body_agents_can_read(client, quiet_thread, refused):  # noqa: F811
    # The agents' API tool keeps no body of a 4xx, and 202 would say work is still under way.
    assert _route(client).status_code == 200


def test_the_tool_reports_the_failed_switch_as_a_failed_call(quiet_thread, refused):
    from infra.tool_result_errors import reported_failure

    assert reported_failure(_tool()) is True


def test_a_failed_switch_that_named_an_account_stays_a_failed_call(quiet_thread, monkeypatch):
    from infra.model_switch_types import SwitchTransition
    from infra.tool_result_errors import reported_failure

    async def failed(*_args, **_kwargs):
        return SwitchTransition("quiet", "op", False, _SOURCE, _TARGET, error=_CAUSE)

    monkeypatch.setattr("thread.model.switch_model", failed)
    monkeypatch.setattr("llm.delegation_model.eligible_switch_model", lambda model, **_kwargs: (model, None))
    result = _tool(account_id="account-2")

    assert reported_failure(result) is True
    assert json.loads(result)["account_id"] == "account-2"


def _make_untrusted(db):
    db.execute("UPDATE threads SET confinement='untrusted', confined_read_dirs='[\"/row\"]' WHERE id='quiet'")


def _put_in_another_project(db):
    db.execute("INSERT INTO projects (id,name,created_at,updated_at) VALUES ('beta','Beta','t','t')")
    db.execute("UPDATE threads SET project_id='beta' WHERE id='quiet'")


def _move_out_of_a_local_only_project(db):
    db.execute("UPDATE threads SET local_only_cut_seq=1 WHERE id='quiet'")


_UNREADABLE = [_make_untrusted, _put_in_another_project, _move_out_of_a_local_only_project]


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
@pytest.mark.parametrize("make_unreadable", _UNREADABLE)
def test_a_cause_from_a_thread_the_agent_may_not_read_is_withheld(
        client, quiet_thread, refused, monkeypatch, make_unreadable, ask):  # noqa: F811
    from thread.model_switch_reply import WITHHELD_CAUSE

    async def an_agent(_token):
        return {"id": "u-test", "token_kind": "internal", "thread_id": "sender-self"}

    monkeypatch.setattr("api.delegation_model.authenticate_async", an_agent)
    make_unreadable(quiet_thread)
    quiet_thread.commit()

    reply = ask(client)

    assert _switch_row(quiet_thread)[1:3] == ("failed", _CAUSE)
    assert reply["status"] == "failed" and reply["error"] == WITHHELD_CAUSE
    assert _CAUSE not in json.dumps(reply)


@pytest.mark.parametrize("make_unreadable", _UNREADABLE)
def test_the_person_still_reads_every_cause(client, quiet_thread, refused, make_unreadable):  # noqa: F811
    make_unreadable(quiet_thread)
    quiet_thread.commit()

    assert _by_route(client)["error"] == _CAUSE


@pytest.mark.parametrize("ask", [_by_route, _by_tool])
def test_a_switch_waiting_on_a_checkpoint_says_it_is_still_going(client, quiet_thread, monkeypatch, ask):  # noqa: F811
    from thread import model_pending
    from thread.model_state import ModelSwitchCheckpointRequired

    async def needs_checkpoint(_request):
        raise ModelSwitchCheckpointRequired(_SOURCE, _TARGET)

    async def started(request):
        return request

    monkeypatch.setattr(model_pending, "_commit_fitting_switch", needs_checkpoint)
    monkeypatch.setattr(model_pending, "_resolve_required_checkpoint", started)

    reply = ask(client)

    operation_id = _switch_row(quiet_thread)[3]
    assert (reply["accepted"], reply["status"], reply["checkpoint_required"]) == (True, "preparing", True)
    assert reply["pending_model"] == _TARGET and operation_id in reply["instruction"]
    assert "error" not in reply


def test_a_committed_transition_reads_as_done():
    from infra.model_switch_types import SwitchTransition
    from infra.thread_confinement import Reader
    from thread.model_switch_reply import switch_reply

    done = SwitchTransition("quiet", "op", True, _SOURCE, _TARGET)
    assert asyncio.run(switch_reply("quiet", _TARGET, None, done, Reader.agent("sender-self"))) == {
        "ok": True, "thread_id": "quiet", "old_model": _SOURCE, "new_model": _TARGET, "changed": True,
    }


def test_an_unknown_result_is_never_reported_as_accepted():
    from infra.thread_confinement import Reader
    from thread.model_switch_reply import switch_reply

    with pytest.raises(TypeError, match="not a model switch result"):
        asyncio.run(switch_reply("quiet", _TARGET, None, object(), Reader.agent("sender-self")))


@pytest.mark.parametrize(("reply", "code"), [
    ({"ok": False, "status": "failed", "error": _CAUSE}, 1),
    ({"accepted": True, "status": "preparing"}, 0),
    ({"ok": True, "changed": True}, 0),
])
def test_the_command_exits_1_only_for_a_failed_switch(monkeypatch, capsys, reply, code):
    import delegate_cli

    monkeypatch.setattr(delegate_cli, "_resolve_token", lambda _explicit: "tok")
    monkeypatch.setattr(delegate_cli, "_request", lambda *_args, **_kwargs: reply)
    monkeypatch.setenv("CORSIA_THREAD_ID", "sender-self")

    assert delegate_cli.main(["set-model", "quiet", _TARGET]) == code
    assert json.loads(capsys.readouterr().out) == reply
