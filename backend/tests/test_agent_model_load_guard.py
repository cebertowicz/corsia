"""Which models an agent may load or keep loaded on an oMLX server, through the API.

The fake oMLX (``omlx_admin_fixtures``) stands in for the server; the routes, the provider
code and the caller check are real.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace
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
def _listed(monkeypatch, omlx, tmp_path):  # noqa: F811
    from llm import local_model_load, network_discovery, network_endpoints
    from llm.providers import omlx_model_names

    monkeypatch.setattr(local_model_load, "_SEAT_LOCKS", {})  # a lock belongs to the event loop it first waited in
    monkeypatch.setattr(omlx_model_names, "_DELETED", {})
    monkeypatch.setattr(network_discovery, "discover_and_notify", AsyncMock())
    monkeypatch.setattr(network_endpoints, "get_endpoints", lambda _sid: [{"host": "127.0.0.1"}])
    monkeypatch.setattr(network_endpoints, "_server_port", lambda sid: _SERVERS[sid]["port"])
    omlx.models = [_on_disk(tmp_path, row) for row in [TEXT, VISION, *_PERSONS_MODELS]]


def _on_disk(root, row, **config):
    """``row`` as oMLX lists it, with its folder and the config.json in it."""
    folder = root / "acme" / row["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps({"model_type": row["config_model_type"], **config}))
    return {**row, "model_path": str(folder)}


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


_UP = 3600.0  # how long the fake server has been up, in seconds


def _ran(status, ago, repo="acme/text"):
    """A download that began ``ago`` seconds before the test asks; ``_began`` sets the time."""
    return {"repo_id": repo, "status": status, "ago": ago}


def _began(tasks):
    return [{"started_at": time.time() - task["ago"], **task} if "ago" in task else task for task in tasks]


@pytest.mark.parametrize("tasks", [
    [_ran("completed", 60)],
    [_ran("failed", 60), _ran("completed", 30)],
    [_ran("failed", _UP + 60)],
    [_ran("cancelled", _UP + 60)],
    [{"repo_id": "acme/text", "status": "cancelled", "started_at": 0.0}],
    [_ran("downloading", 60, "acme/text-2")],
    [_ran("downloading", 60, "other/text")],
    [_ran("failed", 60, "other/text")],
], ids=["completed", "tried again", "failed before the start", "cancelled before the start", "cancelled in the queue",
        "near name", "other owner", "other owner failed"])
def test_other_downloads_do_not_hold_a_model_back(client, omlx, tasks):  # noqa: F811
    omlx.uptime, omlx.downloads = _UP, _began(tasks)

    assert _load(client, "text").status_code == 200
    assert _save(client, "text", {"pinned": True}).status_code == 200


@pytest.mark.parametrize("server", [BASE, OWN])
@pytest.mark.parametrize("source", ["downloads", "modelscope"])
@pytest.mark.parametrize("tasks", [
    [_ran("failed", 60)],
    [_ran("cancelled", 60)],
    [_ran("failed", _UP - 0.5)],
    [_ran("completed", 60), _ran("failed", 30)],
], ids=["failed", "cancelled", "resumed at the start", "failed after one that completed"])
def test_a_download_that_stopped_holds_its_model_until_the_next_start(client, omlx, server, source, tasks):  # noqa: F811
    """oMLX lists a model again only after a download completes, so what it lists can be from before this one."""
    omlx.uptime = _UP
    setattr(omlx, source, _began(tasks))

    for response in (_load(client, "text", server=server), _save(client, "text", {"pinned": True}, server=server)):
        assert response.status_code == 403
        assert "until the model server next starts" in response.json()["detail"]
    assert _loads(omlx) == [] and _saves(omlx) == []


def test_a_download_the_server_took_up_again_as_it_started_counts(client, omlx, monkeypatch):  # noqa: F811
    """oMLX rounds its uptime, so such a download can look a moment older than the server."""
    from llm.providers import omlx_model_names

    now = time.time()
    monkeypatch.setattr(omlx_model_names, "time", SimpleNamespace(time=lambda: now))
    omlx.uptime = _UP
    omlx.downloads = [{"repo_id": "acme/text", "status": "failed", "started_at": now - _UP - 0.05}]

    assert _load(client, "text").status_code == 403
    assert _loads(omlx) == []


@pytest.mark.parametrize("uptime", [None, "an hour"])
def test_an_agent_does_not_load_when_the_servers_start_cannot_be_read(client, omlx, uptime):  # noqa: F811
    omlx.uptime, omlx.downloads = uptime, _began([_ran("failed", 60)])

    assert _load(client, "text").status_code == 503
    assert _loads(omlx) == []


@pytest.mark.parametrize("content,status", [
    ('{"model_type": "inkling"}', 403),
    ('{"model_type": "qwen3_vl"}', 403),
    ("{}", 403),
    ("[]", 503),
    ("{", 503),
    (None, 503),
])
def test_an_agent_loads_only_the_type_that_was_listed(client, omlx, tmp_path, content, status):  # noqa: F811
    """oMLX keeps what it listed for a model that is loaded while its download completes."""
    file = tmp_path / "acme" / "text" / "config.json"
    if content is None:
        file.unlink()
    else:
        file.write_text(content)

    assert _load(client, "text").status_code == status
    assert _save(client, "text", {"pinned": True}).status_code == status
    assert _loads(omlx) == [] and _saves(omlx) == []


def test_a_model_that_gives_no_type_loads_when_its_file_gives_none(client, omlx, tmp_path):  # noqa: F811
    omlx.models = [_on_disk(tmp_path, {"id": "bare", "engine_type": "batched", "config_model_type": ""})]
    (tmp_path / "acme" / "bare" / "config.json").write_text("{}")

    assert _load(client, "bare").status_code == 200


def test_a_persons_own_servers_files_are_not_read(client, omlx):  # noqa: F811
    """They can be on another computer."""
    omlx.models = [{**TEXT, "model_path": "/on/another/computer/text"}]

    assert _load(client, "text", server=OWN).status_code == 200


@pytest.mark.asyncio
async def test_a_download_is_checked_again_after_hugging_face_answers(client, omlx, monkeypatch):  # noqa: F811
    """The first download of a repository ends while a second request for it waits on Hugging Face."""
    from fastapi import HTTPException

    from api import local_model_guard as guard
    from llm.local_model_load import seat_lock
    from llm.providers import omlx as provider
    from llm.providers import omlx_model_names

    server, agent = {"id": "ns-test", "provider": "omlx"}, {"token_kind": "agent"}
    text = {**omlx.models[0], "source_repo_id": "acme/text"}
    omlx.models, omlx.downloads = [], _began([_ran("downloading", 60)])
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow(cfg, repo_id):
        asked.set()
        await answer.wait()
        return {"text"}

    monkeypatch.setattr(omlx_model_names, "_repository_names", slow)

    async def second():
        async with guard.free_model_name(server, "acme/text", agent):
            await provider.start_model_download({"server_id": server["id"]}, "acme/text")

    download = asyncio.create_task(second())
    await asyncio.wait_for(asked.wait(), 5)
    omlx.models, omlx.downloads = [text], _began([_ran("completed", 60)])  # the first one finishes
    async with asyncio.timeout(5), seat_lock("ns-test"):  # the slow lookup holds up no load
        await guard.require_person_for_model(server, "text", agent)
    answer.set()

    with pytest.raises(HTTPException) as refused:
        await asyncio.wait_for(download, 5)
    assert refused.value.status_code == 403 and "already has acme/text" in refused.value.detail
    assert "/admin/api/hf/download" not in omlx.paths


@pytest.mark.asyncio
async def test_a_download_that_starts_during_the_lookup_is_looked_up_too(client, omlx, monkeypatch):  # noqa: F811
    from fastapi import HTTPException

    from api import local_model_guard as guard
    from llm.providers import omlx_model_names

    omlx.models, omlx.downloads, looked_up = [], [], []

    async def names(cfg, repo_id):
        looked_up.append(repo_id)
        omlx.downloads = _began([{**_ran("downloading", 0), "repo_id": "other/repo"}])
        return {"text"}

    monkeypatch.setattr(omlx_model_names, "_repository_names", names)

    with pytest.raises(HTTPException) as refused:
        async with guard.free_model_name({"id": "ns-test", "provider": "omlx"}, "acme/text", {"token_kind": "agent"}):
            pytest.fail("started a download whose name another one is taking")
    assert refused.value.status_code == 403
    assert looked_up == ["acme/text", "other/repo"]


@pytest.mark.asyncio
async def test_a_load_is_checked_after_it_waits_for_another_load(client, omlx, tmp_path):  # noqa: F811
    from fastapi import HTTPException

    from api import network_servers
    from llm.local_model_load import seat_lock

    async with seat_lock("ns-test"):
        body = network_servers.ModelBody(model="text")
        load = asyncio.create_task(network_servers.load_model("ns-test", body, user={"token_kind": "agent"}))
        await asyncio.sleep(0.1)
        assert not load.done()
        # Meanwhile the model is deleted, and another repository's of that name is downloaded.
        omlx.models = [_on_disk(tmp_path, {"id": "text", "engine_type": "vlm", "config_model_type": "GOT"})]

    with pytest.raises(HTTPException) as refused:
        await asyncio.wait_for(load, 5)
    assert refused.value.status_code == 403 and "signed-in person" in refused.value.detail
    assert _loads(omlx) == []


def _slow_load(monkeypatch):
    """Make oMLX hold a load until told to answer: the models it was asked for, when it is asked, and the answer."""
    from api import network_servers
    from llm.providers import omlx as provider

    models, asked, answer = [], asyncio.Event(), asyncio.Event()

    async def slow(cfg, model_id):
        models.append(model_id)
        asked.set()
        await answer.wait()
        return {"ok": True}

    monkeypatch.setattr(provider, "load_model", slow)
    monkeypatch.setattr(network_servers, "notify_cached_model_loaded", lambda *_: None)
    return models, asked, answer


_AGENT, _SESSION = {"token_kind": "agent"}, {"token_kind": "session"}


@pytest.fixture
def disk(omlx, monkeypatch, tmp_path):  # noqa: F811
    """The server's download folder, with ``acme/text`` in it, and the delete route able to run."""
    from api import provider_local_models
    from llm import catalog_network_models, local_downloads, local_settings_download, server_observation

    async def server():
        return {**_SERVERS["ns-test"], "status": "online"}

    monkeypatch.setattr(provider_local_models, "_server", server)
    monkeypatch.setattr(provider_local_models.local_setup_operation, "read", lambda: None)
    monkeypatch.setattr(local_downloads, "get", lambda _model: None)
    monkeypatch.setattr(local_settings_download, "note_reachable", AsyncMock())
    monkeypatch.setattr(catalog_network_models, "discover_network_models", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(server_observation, "record_discovery", lambda *_: None)
    monkeypatch.setattr("llm.local_model.set_up_model", lambda: None)
    monkeypatch.setattr("llm.local_setup._emit", lambda *_, **__: None)
    monkeypatch.setattr("llm.providers.omlx_lifecycle.list_loaded", AsyncMock(return_value=[]))
    monkeypatch.setattr("infra.state.ws.notify_models_changed", lambda *_, **__: None)
    omlx.saved["model"] = {"model_dir": str(tmp_path)}
    omlx.models = [{**row, "loaded": False} for row in omlx.models if row["id"] == "text"]
    for folder in (tmp_path / "acme").iterdir():
        if folder.name != "text":
            (folder / "config.json").unlink()
    return tmp_path


async def _delete(omlx, disk, user=_AGENT):  # noqa: F811
    """Delete ``acme/text`` through the route, as oMLX would."""
    from api import provider_local_models

    await provider_local_models.delete_download("text", user)
    omlx.models = [row for row in omlx.models if row["id"] != "text"]
    (disk / "acme" / "text" / "config.json").unlink(missing_ok=True)


async def _download(repo, user=_AGENT):
    """What a download is refused with, or None once it has started."""
    from fastapi import HTTPException

    from api import network_server_lifecycle

    wanted = network_server_lifecycle.ModelDownload(repo_id=repo)
    try:
        await asyncio.wait_for(network_server_lifecycle.download_daemon_model("ns-test", wanted, user=user), 5)
    except HTTPException as refused:
        return refused.status_code, refused.detail
    return None


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["load_model", "update_model_settings"])
async def test_a_deleted_name_is_not_reused_while_the_server_may_still_load_it(  # noqa: F811
    client, omlx, disk, monkeypatch, change,
):
    """A load or a settings change can leave oMLX with a load of that name waiting after its caller has gone."""
    from api import network_server_lifecycle, network_servers
    from llm.providers import omlx as provider

    asked = asyncio.Event()

    async def waiting(cfg, model_id, *_body):
        asked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(provider, change, waiting)
    if change == "load_model":
        call = network_servers.load_model("ns-test", network_servers.ModelBody(model="text"), user=_AGENT)
    else:
        call = network_server_lifecycle.update_daemon_model_settings("ns-test", "text", {"index_cache_freq": 4}, user=_AGENT)
    call = asyncio.create_task(call)
    await asyncio.wait_for(asked.wait(), 5)
    call.cancel()
    await asyncio.wait({call})

    await _delete(omlx, disk)
    for repo in ("other/text", "other/TEXT", "acme/text"):
        status, reason = await _download(repo)
        assert status == 403 and "was deleted since" in reason
    assert "/admin/api/hf/download" not in omlx.paths
    assert await _download("other/new") is None  # any other name is free


@pytest.mark.asyncio
async def test_a_deleted_name_is_free_again_once_the_server_has_started(client, omlx, disk):  # noqa: F811
    await _delete(omlx, disk)
    assert (await _download("other/text"))[0] == 403

    omlx.uptime = -1.5  # less than the time since the delete, with the second that covers oMLX's rounding
    assert await _download("other/text") is None


@pytest.mark.asyncio
async def test_a_deleted_name_is_free_again_after_a_start_and_a_long_sleep(client, omlx, disk, monkeypatch):  # noqa: F811
    """A monotonic clock stops while a Mac sleeps; the clock behind oMLX's uptime doesn't."""
    from llm.providers import omlx_model_names

    clock = SimpleNamespace(wall=1_000_000.0, awake=500.0)
    monkeypatch.setattr(omlx_model_names, "time", SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.awake))
    await _delete(omlx, disk)
    clock.wall, clock.awake = clock.wall + 600, clock.awake + 600
    omlx.uptime = 660.0  # the server has not started since the delete
    assert (await _download("other/text"))[0] == 403

    asleep = 8 * 3600
    clock.wall, clock.awake = clock.wall + 60 + asleep, clock.awake + 60
    omlx.uptime = 60.0 + asleep  # it started 10 minutes after the delete, then the Mac slept
    assert await _download("other/text") is None


@pytest.mark.asyncio
async def test_a_deleted_name_stays_held_when_the_servers_start_cannot_be_read(client, omlx, disk):  # noqa: F811
    await _delete(omlx, disk)
    omlx.uptime = None

    assert (await _download("other/text"))[0] == 503
    assert await _download("other/new") is None  # nothing to ask about


@pytest.mark.asyncio
async def test_the_signed_in_persons_delete_holds_the_name_for_agents_only(client, omlx, disk):  # noqa: F811
    await _delete(omlx, disk, _SESSION)

    assert (await _download("other/text"))[0] == 403
    assert await _download("other/text", _SESSION) is None


@pytest.mark.asyncio
async def test_a_name_is_held_before_its_delete_is_sent(client, omlx, disk, monkeypatch):  # noqa: F811
    """oMLX removes the files and drops the model from its list before it answers the delete."""
    from llm.providers import omlx_endpoints

    refused, real = [], omlx_endpoints.admin_request

    async def request(cfg, method, path, **kwargs):
        if method == "DELETE":
            omlx.models = []
            (disk / "acme" / "text" / "config.json").unlink()
            refused.append(await _download("other/text"))
        return await real(cfg, method, path, **kwargs)

    monkeypatch.setattr(omlx_endpoints, "admin_request", request)
    await _delete(omlx, disk)
    assert refused and refused[0][0] == 403 and "was deleted since" in refused[0][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("files,taken", [
    (["zzz/text/config.json"], True),
    (["zzz/Text/config.json"], True),
    (["text/config.json"], True),
    (["zzz/some-gguf/text.gguf"], True),
    (["zzz/some-gguf/q4/text-00001-of-00002.gguf"], True),
    (["zzz/some-gguf/text.GGUF"], True),
    (["text.gguf"], True),
    (["zzz/text/README.md"], False),
    (["zzz/text-2/config.json"], False),
    (["text/other/config.json"], False),
    (["other/text/config.json"], False),
    ([".cache/text/config.json"], False),
], ids=["same name", "other case", "no owner", "gguf", "split gguf", "gguf in capitals", "loose gguf", "nothing to load", "near name", "owner's name",
        "its own files", "hidden"])
async def test_a_name_on_disk_is_taken_before_the_server_lists_it(client, omlx, disk, files, taken):  # noqa: F811
    """A download that wrote its files and then stopped is not listed until oMLX next looks; a delete makes it look."""
    omlx.models = []
    (disk / "acme" / "text" / "config.json").unlink()
    for file in files:
        (disk / file).parent.mkdir(parents=True, exist_ok=True)
        (disk / file).write_text("{}")

    refused = await _download("other/text")
    if taken:
        assert refused[0] == 403 and files[0].rsplit("/", 1)[0].split("/q4")[0] in refused[1]
    else:
        assert refused is None


@pytest.mark.asyncio
async def test_an_agent_does_not_delete_one_of_two_models_with_one_name(client, omlx, disk):  # noqa: F811
    """oMLX picks the copy it deletes, and the name is the other's at once."""
    from fastapi import HTTPException

    from api import provider_local_models

    (disk / "zzz" / "text").mkdir(parents=True)
    (disk / "zzz" / "text" / "config.json").write_text("{}")

    with pytest.raises(HTTPException) as refused:
        await provider_local_models.delete_download("text", _AGENT)
    assert refused.value.status_code == 403 and "acme/text, zzz/text" in refused.value.detail
    omlx.saved["model"] = {}
    with pytest.raises(HTTPException) as refused:
        await provider_local_models.delete_download("text", _AGENT)
    assert refused.value.status_code == 503
    assert not [path for method, path, _body in omlx.bodies if method == "DELETE"]

    await provider_local_models.delete_download("text", _SESSION)
    assert [path for method, path, _body in omlx.bodies if method == "DELETE"] == ["/admin/api/hf/models/text"]


@pytest.mark.asyncio
async def test_a_load_given_up_before_its_turn_never_starts(client, omlx, monkeypatch):  # noqa: F811
    from api import network_servers
    from llm.local_model_load import seat_lock

    models, _asked, answer = _slow_load(monkeypatch)
    answer.set()
    body = network_servers.ModelBody(model="text")
    async with seat_lock("ns-test"):
        load = asyncio.create_task(network_servers.load_model("ns-test", body, user={"token_kind": "agent"}))
        await asyncio.sleep(0.1)
        load.cancel()
        await asyncio.wait({load})
    await asyncio.sleep(0.1)
    assert models == [] and not seat_lock("ns-test").locked()


@pytest.mark.asyncio
async def test_the_signed_in_persons_pin_does_not_wait_for_a_load(client, omlx):  # noqa: F811
    from api import network_server_lifecycle
    from llm.local_model_load import seat_lock

    async with seat_lock("ns-test"), asyncio.timeout(5):
        await network_server_lifecycle.update_daemon_model_settings(
            "ns-test", "text", {"pinned": True}, user={"token_kind": "session"})
    assert len(_saves(omlx)) == 1


@pytest.mark.asyncio
async def test_no_agent_download_starts_while_a_restart_loads_models_again(client, omlx, monkeypatch, tmp_path):  # noqa: F811
    """The restart loads by name what was loaded before; a model deleted meanwhile must not come back as another."""
    from fastapi import HTTPException

    from api import network_server_lifecycle
    from llm import local_keep_loaded
    from llm.providers import omlx_lifecycle, omlx_supervisor
    from llm.providers.omlx_restart import Life

    refused, sent = [], []
    text = {**omlx.models[0], "estimated_size": 1000}
    omlx.models = [{**text, "id": "big"}, text]

    async def load(cfg, model_id, **_):
        sent.append(model_id)
        omlx.models = [row for row in omlx.models if row["id"] != "text"]
        return {"ok": True}

    async def none_loaded(cfg):
        return []

    async def rows(_server_id):
        # Between two reloads, when neither holds the lock.
        if sent and not refused:
            wanted = network_server_lifecycle.ModelDownload(repo_id="other/text")
            with pytest.raises(HTTPException) as error:
                await network_server_lifecycle.download_daemon_model("ns-test", wanted, user={"token_kind": "agent"})
            refused.append(error.value)
        return list(omlx.models)

    monkeypatch.setattr(omlx_lifecycle, "load_model", load)
    monkeypatch.setattr(omlx_lifecycle, "list_loaded", none_loaded)
    monkeypatch.setattr(omlx_lifecycle, "read_loaded", none_loaded)
    monkeypatch.setattr(local_keep_loaded, "model_room_bytes", lambda: 10**12)
    monkeypatch.setattr(local_keep_loaded, "_model_rows", rows)
    life = Life()
    monkeypatch.setattr(omlx_supervisor, "_life", {"ns-test": life})
    life.restart = asyncio.create_task(local_keep_loaded.reload_after_restart("ns-test", ["big", "text"]))
    await asyncio.wait_for(life.restart, 5)

    assert sent == ["big"]
    assert [(e.status_code, "is restarting" in e.detail) for e in refused] == [(403, True)]
    assert "/admin/api/hf/download" not in omlx.paths

    life.restart = None
    wanted = network_server_lifecycle.ModelDownload(repo_id="other/text")
    await network_server_lifecycle.download_daemon_model("ns-test", wanted, user={"token_kind": "agent"})
    assert "/admin/api/hf/download" in omlx.paths


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["load_model", "update_model_settings"])
async def test_no_agent_download_starts_until_the_server_answers_a_load_or_pin(client, omlx, monkeypatch, change):  # noqa: F811
    """oMLX can make a load wait behind another, and looks the name up again when its turn comes."""
    from api import network_server_lifecycle, network_servers
    from llm.providers import omlx as provider

    agent = {"token_kind": "agent"}
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow(cfg, model_id, *_body):
        asked.set()
        await answer.wait()
        return {"ok": True}

    monkeypatch.setattr(provider, change, slow)
    monkeypatch.setattr(network_servers, "notify_cached_model_loaded", lambda *_: None)
    if change == "load_model":
        first = network_servers.load_model("ns-test", network_servers.ModelBody(model="text"), user=agent)
    else:
        first = network_server_lifecycle.update_daemon_model_settings("ns-test", "text", {"pinned": True}, user=agent)
    first = asyncio.create_task(first)
    await asyncio.wait_for(asked.wait(), 5)
    wanted = network_server_lifecycle.ModelDownload(repo_id="other/new")
    download = asyncio.create_task(network_server_lifecycle.download_daemon_model("ns-test", wanted, user=agent))
    await asyncio.sleep(0.1)
    assert "/admin/api/hf/download" not in omlx.paths

    answer.set()
    await asyncio.wait_for(asyncio.gather(first, download), 5)
    assert "/admin/api/hf/download" in omlx.paths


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
    omlx.downloads = _began([_ran("downloading", 60)])

    assert _load(client, "text", token=_PERSON).status_code == 200
