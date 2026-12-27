"""Which models an agent may load or keep loaded on an oMLX server, through the API.

The fake oMLX (``omlx_admin_fixtures``) stands in for the server; the routes, the provider
code and the caller check are real.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import AsyncMock

import pytest

from auth_fixtures import seed_account
from omlx_admin_fixtures import omlx  # noqa: F401
from test_agent_manages_omlx import _SERVERS, _TOKEN, BASE, client  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_PERSON = "test-person-session"
OWN = "/api/settings/network-servers/ns-own"

TEXT = {"id": "text", "engine_type": "batched", "config_model_type": "qwen3"}
VISION = {"id": "vision", "engine_type": "vlm", "config_model_type": "qwen3_vl"}
_PERSONS_MODELS = [
    {"id": "stt", "engine_type": "audio_stt", "config_model_type": "granite_speech"},
    {"id": "tts", "engine_type": "audio_tts", "config_model_type": ""},
    {"id": "sts", "engine_type": "audio_sts", "config_model_type": "lfm_audio"},
    {"id": "inkling", "engine_type": "vlm", "config_model_type": "inkling"},
    {"id": "inkling-small", "engine_type": "vlm", "config_model_type": "inkling_mm_model"},
    {"id": "got", "engine_type": "vlm", "config_model_type": "GOT"},
    {"id": "inkling2", "engine_type": "vlm", "config_model_type": "inkling2"},
    {"id": "inkling2-text", "engine_type": "batched", "config_model_type": "inkling2_loop"},
    {"id": "bailing", "engine_type": "vlm", "config_model_type": "bailing_moe_v3_vl"},
    {"id": "spark", "engine_type": "vlm", "config_model_type": "muse_spark"},
    {"id": "embedding", "engine_type": "embedding", "config_model_type": "embedding_gemma2"},
    # Listed as a text model, but its own file still says what it is.
    {"id": "relisted", "engine_type": "batched", "config_model_type": "inkling"},
]


@pytest.fixture(autouse=True)
def _listed(monkeypatch, omlx):  # noqa: F811
    from llm import network_discovery, network_endpoints

    monkeypatch.setattr(network_discovery, "discover_and_notify", AsyncMock())
    monkeypatch.setattr(network_endpoints, "get_endpoints", lambda _sid: [{"host": "127.0.0.1"}])
    monkeypatch.setattr(network_endpoints, "_server_port", lambda sid: _SERVERS[sid]["port"])
    omlx.models = [TEXT, VISION, *_PERSONS_MODELS]


def _load(client, model, *, server=BASE, token=_TOKEN):  # noqa: F811
    return client.post(f"{server}/models/load", params={"token": token}, json={"model": model})


def _save(client, model, body, *, server=BASE, token=_TOKEN):  # noqa: F811
    return client.put(f"{server}/models/{model}/settings", params={"token": token}, json=body)


def _loads(omlx):  # noqa: F811
    return [path for path in omlx.paths if path.endswith("/load")]


def _saves(omlx):  # noqa: F811
    return [body for method, _path, body in omlx.bodies if method == "PUT"]


@pytest.mark.parametrize("server", [BASE, OWN])
@pytest.mark.parametrize("model", [row["id"] for row in _PERSONS_MODELS])
def test_an_agent_is_refused_the_load(client, omlx, server, model):  # noqa: F811
    response = _load(client, model, server=server)

    assert response.status_code == 403
    assert "signed-in person" in response.json()["detail"]
    assert _loads(omlx) == []


@pytest.mark.parametrize("server", [BASE, OWN])
@pytest.mark.parametrize("model", [row["id"] for row in _PERSONS_MODELS])
@pytest.mark.parametrize("body", [{"pinned": True}, {"is_pinned": True}, {"pinned": "true"}, {"pinned": False, "is_pinned": 1}])
def test_an_agent_is_refused_the_pin(client, omlx, server, model, body):  # noqa: F811
    response = _save(client, model, body, server=server)

    assert response.status_code == 403
    assert "signed-in person" in response.json()["detail"]
    assert _saves(omlx) == []


@pytest.mark.parametrize("model", ["text", "vision"])
def test_an_agent_loads_and_pins_any_other_model(client, omlx, model):  # noqa: F811
    loaded = _load(client, model)
    assert loaded.status_code == 200, loaded.text
    assert _save(client, model, {"pinned": True}).status_code == 200

    assert _loads(omlx) == [f"/v1/models/{model}/load"]
    assert _saves(omlx) == [{"is_pinned": True}]


@pytest.mark.parametrize("body", [{"pinned": False}, {"pinned": None}, {"max_tokens": 1024}])
def test_an_agent_can_still_unpin_and_tune_such_a_model(client, omlx, body):  # noqa: F811
    assert _save(client, "stt", body).status_code == 200
    assert len(_saves(omlx)) == 1


@pytest.mark.parametrize("model", ["stt", "inkling", "got"])
def test_the_signed_in_person_loads_and_pins_any_model(client, omlx, model):  # noqa: F811
    seed_account("u-person", _PERSON, kind="session")

    assert _load(client, model, token=_PERSON).status_code == 200
    assert _save(client, model, {"pinned": True}, token=_PERSON).status_code == 200
    assert _loads(omlx) == [f"/v1/models/{model}/load"]
    assert _saves(omlx) == [{"is_pinned": True}]


def test_an_agent_cannot_change_the_type_the_check_reads(client, omlx):  # noqa: F811
    """A model's type is the person's to change, alone or beside another setting."""
    steps = [{"model_type_override": "llm"}, {"pinned": True}, {"model_type_override": None}]
    steps.append({"model_type_override": "llm", "pinned": True})

    for body in steps:
        assert _save(client, "tts", body).status_code == 403, body
    assert _save(client, "text", {"Model_Type_Override": "vlm"}).status_code == 403
    assert _saves(omlx) == []


def test_the_signed_in_person_can_change_a_models_type(client, omlx):  # noqa: F811
    seed_account("u-person", _PERSON, kind="session")

    assert _save(client, "text", {"model_type_override": "vlm"}, token=_PERSON).status_code == 200
    assert _saves(omlx) == [{"model_type_override": "vlm"}]


@pytest.mark.parametrize("listed,model,status", [
    (None, "text", 503),
    ([TEXT], "stt", 404),
    ([TEXT], "TEXT", 404),
    ([TEXT, "not a row"], "stt", 404),
])
def test_a_model_whose_type_cannot_be_read_is_not_loaded_or_pinned_for_an_agent(
    client, omlx, listed, model, status,  # noqa: F811
):
    omlx.models = listed

    assert _load(client, model).status_code == status
    assert _save(client, model, {"pinned": True}).status_code == status
    assert _loads(omlx) == [] and _saves(omlx) == []


_LANDING = [
    {"model_path": "/models/acme/text"},
    {"model_path": "/elsewhere/Acme/Text"},
    {"model_path": "/models/.omlx/text", "source_path": "/models/acme/text/q4/text-q4.gguf"},
]


@pytest.mark.parametrize("server", [BASE, OWN])
@pytest.mark.parametrize("status", ["pending", "downloading"])
@pytest.mark.parametrize("source", ["downloads", "modelscope"])
@pytest.mark.parametrize("where", _LANDING)
def test_an_agent_waits_for_a_models_download_to_finish(client, omlx, server, status, source, where):  # noqa: F811
    """A download that resumes after a restart can bring another kind of model into the same folder."""
    omlx.models = [{**TEXT, **where}]
    setattr(omlx, source, [{"repo_id": "acme/text", "status": status}])

    for response in (_load(client, "text", server=server), _save(client, "text", {"pinned": True}, server=server)):
        assert response.status_code == 403
        assert "still downloading" in response.json()["detail"]
    assert _loads(omlx) == [] and _saves(omlx) == []


@pytest.mark.parametrize("task", [
    {"repo_id": "acme/text", "status": "completed"},
    {"repo_id": "acme/text", "status": "failed"},
    {"repo_id": "acme/text", "status": "cancelled"},
    {"repo_id": "acme/text-2", "status": "downloading"},
    {"repo_id": "other/text", "status": "downloading"},
])
def test_other_downloads_do_not_hold_a_model_back(client, omlx, task):  # noqa: F811
    omlx.models = [{**TEXT, "model_path": "/models/acme/text"}]
    omlx.downloads = [task]

    assert _load(client, "text").status_code == 200
    assert _save(client, "text", {"pinned": True}).status_code == 200


def test_the_downloads_are_read_before_the_list(client, omlx):  # noqa: F811
    """oMLX rebuilds the list as a download ends, so a list read first could still show the old kind."""
    assert _load(client, "text").status_code == 200

    listed = omlx.paths.index("/v1/models/status")
    assert omlx.paths.index("/admin/api/hf/tasks") < listed
    assert omlx.paths.index("/admin/api/ms/tasks") < listed


@pytest.mark.parametrize("source,answer", [("downloads", None), ("modelscope", 500)])
def test_an_agent_does_not_load_while_the_downloads_cannot_be_read(client, omlx, source, answer):  # noqa: F811
    setattr(omlx, source, answer)

    assert _load(client, "text").status_code == 503
    assert _save(client, "text", {"pinned": True}).status_code == 503
    assert _loads(omlx) == [] and _saves(omlx) == []


@pytest.mark.parametrize("server,status", [(BASE, 503), (OWN, 200)])
def test_only_a_persons_own_server_may_give_no_admin_sign_in(client, omlx, monkeypatch, server, status):  # noqa: F811
    from infra import key_store_servers

    monkeypatch.setattr(key_store_servers, "resolve_server", lambda _sid: None)

    assert _load(client, "text", server=server).status_code == status
    assert _load(client, "stt", server=server).status_code == (403 if status == 200 else 503)


def test_the_signed_in_person_does_not_wait_for_a_download(client, omlx):  # noqa: F811
    seed_account("u-person", _PERSON, kind="session")
    omlx.models = [{**TEXT, "model_path": "/models/acme/text"}]
    omlx.downloads = [{"repo_id": "acme/text", "status": "downloading"}]

    assert _load(client, "text", token=_PERSON).status_code == 200
