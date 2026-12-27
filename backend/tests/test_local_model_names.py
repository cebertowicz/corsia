"""A download never takes the name of another repository's model, and never acts on one.

The fake oMLX (``omlx_admin_fixtures``) stands in for the server; the routes, the provider
code, the caller check and the two download flows' own check are real.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx
import pytest

from auth_fixtures import seed_account
from omlx_admin_fixtures import CFG, MODEL_DIR, omlx  # noqa: F401
from service_log_fixtures import service_log  # noqa: F401
from test_agent_manages_omlx import _TOKEN, BASE, client  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm.local_model import LocalModel
from llm.local_setup_results import LoadFailed
from llm.providers import omlx_model_names
from llm.providers.omlx_model_names import NamesUnreadable, held_by_another

_PERSON = "test-person-session"
OURS = "mlx-community/Model-4bit"
THEIRS = "another-owner/Model-4bit"


def _row(repo, name=None, **more):
    """What oMLX lists for a repository downloaded into its own folder, before 0.8.9 named the source."""
    return {"id": name or repo.split("/")[1], "model_path": f"{MODEL_DIR}/{repo}", "source_repo_id": None, **more}


def _gguf(repo, file, **more):
    return {"id": file.rsplit("/", 1)[-1].removesuffix(".gguf"), "model_path": "/omlx/gguf/made-up",
            "source_path": f"{MODEL_DIR}/{repo}/{file}", "source_repo_id": None, **more}


def _download(client, repo, who=_TOKEN):  # noqa: F811
    return client.post(f"{BASE}/models/download?token={who}", json={"repo_id": repo})


def _started(omlx):  # noqa: F811
    return [body["repo_id"] for body in omlx.writes("/hf/download")]


@pytest.mark.parametrize("row", [
    _row(OURS),
    _row(OURS, source_repo_id=OURS),
    _row("mlx-community/model-4BIT"),
    {"id": "Model-4bit", "model_path": f"{MODEL_DIR}/Model-4bit", "source_repo_id": None},
    {"id": "Model-4bit", "model_path": "/elsewhere/mlx-community/Model-4bit"},
    {"id": "Model-4bit"},
    _gguf("mlx-community/other", "Model-4bit.gguf"),
], ids=["older oMLX", "source named", "other case", "no owner folder", "another folder", "no path", "a GGUF file"])
def test_an_agent_is_refused_a_download_whose_name_another_model_has(client, omlx, row):  # noqa: F811
    omlx.models = [row]

    refused = _download(client, THEIRS)

    assert refused.status_code == 403
    assert row["id"] in refused.json()["detail"]
    # Deleting the other model holds its name until the server starts again, so the refusal says so.
    assert "signed-in person" in refused.json()["detail"] and "next starts" in refused.json()["detail"]
    assert _started(omlx) == []


@pytest.mark.parametrize("files", [
    ["Model-4bit.gguf"],
    ["README.md", "model-4BIT.GGUF"],
    ["Model-4bit-00001-of-00002.gguf", "Model-4bit-00002-of-00002.gguf"],
    ["Q4/Model-4bit-00001-of-00002.gguf"],
], ids=["file", "file in another case", "split", "split in a folder"])
def test_a_files_name_counts_as_the_repositorys(client, omlx, files):  # noqa: F811
    omlx.models = [_row(OURS)]
    omlx.repositories["another-owner/Other"] = files

    assert _download(client, "another-owner/Other").status_code == 403
    assert _started(omlx) == []


def test_a_split_file_takes_its_folders_name_too(client, omlx):  # noqa: F811
    omlx.models = [_row("mlx-community/Model-UD-PLE4")]
    omlx.repositories["another-owner/Other"] = ["UD-PLE4/Model-00001-of-00002.gguf"]

    assert _download(client, "another-owner/Other").status_code == 403


@pytest.mark.parametrize("row", [
    _row(OURS),
    _row(OURS, source_repo_id=OURS),
    _gguf(OURS, "Model-4bit.gguf"),
    {"id": "Model-4bit", "model_path": "/hf/snapshots/1", "source_repo_id": OURS},
], ids=["older oMLX", "source named", "a GGUF", "from the cache"])
@pytest.mark.parametrize("repo", [OURS, OURS.lower()])
def test_a_model_already_here_is_the_persons_to_download_again(client, omlx, row, repo):  # noqa: F811
    omlx.models = [row]
    seed_account("u-person", _PERSON, kind="session")

    refused = _download(client, repo)

    assert refused.status_code == 403
    assert "already has" in refused.json()["detail"] and "next starts" in refused.json()["detail"]
    assert _started(omlx) == []
    assert _download(client, repo, who=_PERSON).status_code == 200


def test_an_agent_downloads_a_free_name_and_retries_one_that_stopped(client, omlx):  # noqa: F811
    omlx.models = [_row("mlx-community/Another-4bit")]
    omlx.downloads = [{"task_id": "task-2", "repo_id": OURS, "status": "failed"}]

    assert _download(client, OURS).status_code == 200
    assert _started(omlx) == [OURS]


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "body", "told"), [
    ("models/download", {"repo_id": OURS}, "already has"),
    ("models/download", {"repo_id": THEIRS}, "Model-4bit"),
    ("models/load", {"model": "Model-4bit"}, "this kind of model"),
])
async def test_the_agents_api_tool_says_why_and_the_attempt_is_logged(client, omlx, service_log, path, body, told):  # noqa: F811
    """Agents reach these routes through ``corsia_api``, which drops an error's body."""
    from infra.corsia_agent import set_corsia_agent
    from infra.database import get_db
    from tests.registry_helpers import make_thread
    from tools.corsia_api import CorsiaApiTool

    omlx.models = [_row(OURS, engine_type="audio_tts")]
    db = get_db()
    agent = make_thread(db, prefix="conductor")
    assert set_corsia_agent(agent, db=db)

    answer = json.loads(await CorsiaApiTool().execute("POST", f"{BASE}/{path}", body=body, _thread_id=agent))

    assert answer["status"] == 403
    assert told in answer["remedy"] and "signed-in person" in answer["remedy"]
    [line] = [line for line in service_log if "local model change refused" in line]
    assert agent in line and "ns-test" in line and repr(next(iter(body.values()))) in line
    assert _started(omlx) == []


@pytest.mark.parametrize("status", ["pending", "downloading"])
@pytest.mark.parametrize("files", [["model.safetensors"], ["Model-4bit.gguf"]])
def test_a_name_a_running_download_will_get_is_taken(client, omlx, status, files):  # noqa: F811
    running = "mlx-community/other" if files[0].endswith(".gguf") else OURS
    omlx.repositories[running] = files
    omlx.downloads = [{"task_id": "task-2", "repo_id": running, "status": status}]

    assert _download(client, THEIRS).status_code == 403
    assert _started(omlx) == []


def test_a_finished_download_or_the_same_one_running_does_not_hold_the_name(client, omlx):  # noqa: F811
    omlx.downloads = [{"task_id": "task-2", "repo_id": THEIRS, "status": "completed"},
                      {"task_id": "task-3", "repo_id": OURS, "status": "downloading"}]

    assert _download(client, OURS).status_code == 200


def test_nothing_is_downloaded_when_the_names_cannot_be_read(client, omlx):  # noqa: F811
    def unreadable():
        answer = _download(client, THEIRS)
        assert answer.status_code == 503
        assert _started(omlx) == []

    omlx.models = None
    unreadable()
    omlx.models, omlx.downloads = [], None
    unreadable()
    omlx.downloads, omlx.saved = [], {"model": {}}
    unreadable()


def test_a_repository_that_is_not_there_is_named(client, omlx):  # noqa: F811
    omlx.repositories[THEIRS] = None

    answer = _download(client, THEIRS)

    assert answer.status_code == 404
    assert THEIRS in answer.json()["detail"]
    assert _started(omlx) == []


def test_the_signed_in_person_is_not_checked(client, omlx):  # noqa: F811
    omlx.models = [_row(OURS)]
    seed_account("u-person", _PERSON, kind="session")

    assert _download(client, THEIRS, who=_PERSON).status_code == 200


@pytest.fixture(autouse=True)
def _server(monkeypatch, omlx):  # noqa: F811
    from infra import key_store_servers
    from llm import network_discovery, network_endpoints

    real = network_discovery.get_server
    monkeypatch.setattr(network_discovery, "get_server", lambda sid: real(sid) or {"id": sid, "provider": "omlx", "port": 8000})
    monkeypatch.setattr(key_store_servers, "resolve_server", lambda _sid: omlx.key)
    monkeypatch.setattr(network_endpoints, "get_active_endpoint", lambda _sid: {"host": "127.0.0.1"})
    monkeypatch.setattr(network_endpoints, "get_endpoints", lambda _sid: [{"host": "127.0.0.1"}])
    monkeypatch.setattr(network_endpoints, "_server_port", lambda sid: network_discovery.get_server(sid)["port"])
    return omlx


@pytest.mark.parametrize(("row", "anothers"), [
    (_row(OURS), False),
    (_row(OURS, source_repo_id=OURS), False),
    (_row(THEIRS), True),
    (_row(THEIRS, source_repo_id=THEIRS), True),
    (_row("mlx-community/Model-4bit-other", "Model-4bit"), True),
    (_row("mlx-community/Another-4bit"), False),
], ids=["own, older oMLX", "own", "another's, older oMLX", "another's", "a longer folder name", "not listed yet"])
def test_a_name_is_anothers_when_its_files_are(_server, row, anothers):
    _server.models = [row]

    assert asyncio.run(held_by_another(CFG, "Model-4bit", OURS)) is anothers


def test_a_model_list_that_cannot_be_read_is_not_an_answer(_server):
    _server.models = None

    with pytest.raises(NamesUnreadable):
        asyncio.run(held_by_another(CFG, "Model-4bit", OURS))


MODEL = LocalModel(OURS, 1_000_000, 32_768, "Model")


@pytest.mark.parametrize(("repo", "ok"), [(THEIRS, False), (OURS, True)])
def test_a_settings_download_saves_and_loads_nothing_under_anothers_name(_server, monkeypatch, tmp_path, repo, ok):
    from test_local_downloads import _flight_world

    from llm import local_settings_download
    from llm.local_setup_runtime import OptimalResult

    _model, _server_id, listed = _flight_world(monkeypatch, tmp_path, server_status="online")
    kept, saved = [], []

    async def keep(*args, **_kwargs):
        kept.append(args)

    async def save(*args, **_kwargs):
        saved.append(args)
        return OptimalResult("offline")

    monkeypatch.setattr(local_settings_download, "keep_loaded", keep)
    monkeypatch.setattr("llm.local_setup_runtime.apply_optimal_settings", save)
    _server.models = [_row(repo)]

    result = asyncio.run(local_settings_download._run_flight(MODEL))

    assert result["ok"] is ok
    assert (bool(saved), bool(listed), bool(kept)) == (ok, ok, ok)
    assert "/v1/models/status" in _server.paths
    if not ok:
        assert result["downloaded"] is True


@pytest.mark.parametrize("retry", [False, True])
def test_setup_saves_and_loads_nothing_under_anothers_name(_server, monkeypatch, tmp_path, retry):
    from unittest.mock import AsyncMock

    from llm import local_keep_loaded, local_model, local_setup, local_setup_flow, local_setup_operation, local_sources

    monkeypatch.setattr(local_setup_operation, "_state_root", lambda: tmp_path)
    monkeypatch.setattr(local_setup, "_flight", local_setup._Flight())
    monkeypatch.setattr(local_setup_flow.prepare, "join", AsyncMock())
    monkeypatch.setattr(local_sources, "local_server_for_install", AsyncMock(return_value=("srv", 8000, retry)))
    monkeypatch.setattr(local_setup, "_download", AsyncMock())
    monkeypatch.setattr(local_model, "set_up_model", lambda: MODEL)
    monkeypatch.setattr(local_keep_loaded, "_model_rows", AsyncMock(return_value=[{"id": MODEL.model}]))
    acted = {name: AsyncMock() for name in ("apply_optimal_settings", "configure_model_settings", "_check_load")}
    for name, stub in acted.items():
        monkeypatch.setattr(local_setup_flow, name, stub)
    _server.models = [_row(THEIRS)]

    with pytest.raises(LoadFailed):
        asyncio.run(local_setup_flow._setup_new_omlx(lambda *_a, **_k: None, [], MODEL, retry_after_load_failure=retry))

    assert not any(stub.called for stub in acted.values())


@pytest.mark.parametrize("shared", ["mmproj-F16.gguf", "Model-MMPROJ-F16.GGUF", "imatrix_unsloth.gguf",
                                    "mtp-head.gguf", "DFlash-draft.gguf"])
def test_a_helper_file_two_repositories_share_is_no_clash(client, omlx, shared):  # noqa: F811
    """oMLX names no model after a projector, an imatrix or a draft head."""
    omlx.repositories["good/one-GGUF"] = ["One-Q4.gguf", shared]
    omlx.repositories["good/two-GGUF"] = ["Two-Q4.gguf", shared]
    omlx.downloads = [{"task_id": "t", "repo_id": "good/one-GGUF", "status": "downloading"}]

    assert _download(client, "good/two-GGUF").status_code == 200
    assert _started(omlx) == ["good/two-GGUF"]


@pytest.mark.parametrize("file", ["Model-mtp.gguf", "Model-dflash-4bit.gguf"])
def test_a_model_that_only_mentions_a_draft_head_still_clashes(client, omlx, file):  # noqa: F811
    omlx.models = [_gguf(OURS, file)]
    omlx.repositories["another-owner/Other"] = ["mmproj-F16.gguf", file]

    assert _download(client, "another-owner/Other").status_code == 403
    assert _started(omlx) == []


@pytest.mark.asyncio
async def test_a_slow_repository_lookup_is_left_to_omlx_to_end(monkeypatch):
    waits = []

    async def admin_request(_cfg, _method, _path, *, timeout):
        waits.append(timeout)
        return httpx.Response(200, json={"files": []})

    monkeypatch.setattr(omlx_model_names, "admin_request", admin_request)

    assert await omlx_model_names.look_up_names(CFG, [OURS], {}) is None
    assert waits[0].read is None and waits[0].connect is not None


@pytest.mark.asyncio
async def test_a_setup_download_waits_for_an_agents_check_and_start(omlx, monkeypatch):  # noqa: F811
    """Started between the two, setup's model could be kept loaded under a name the agent's model then takes."""
    from api.local_model_guard import free_model_name
    from llm import local_setup_download, local_setup_operation
    from llm.providers.omlx import start_model_download

    monkeypatch.setattr(local_setup_operation, "read", lambda: None)
    omlx.downloads = []
    recorded = []

    async with free_model_name({"id": CFG["server_id"], "provider": "omlx"}, THEIRS, {"token_kind": "agent"}):
        setup = asyncio.create_task(local_setup_download.wait_for_download(
            CFG["server_id"], lambda _stage: None, LocalModel(OURS, 1_000_000, 32_768),
            record_task=lambda _model, task_id: recorded.append(task_id), on_progress=lambda *_a: None,
        ))
        await asyncio.wait({setup}, timeout=0.2)
        assert _started(omlx) == []
        await start_model_download(CFG, THEIRS)

    omlx.downloads = [{"task_id": "task-1", "status": "completed"}]
    await asyncio.wait_for(setup, 5)
    assert _started(omlx) == [THEIRS, OURS] and recorded == ["task-1"]
