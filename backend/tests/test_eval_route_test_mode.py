"""The evaluation route is served only by a backend started with CORSIA_TEST_MODE=1.

The route is mounted while ``main`` is imported and pytest itself runs in test mode, so each
case imports the real application in its own process, with its own workspace, state and home.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

# Both callers send a request with no model. The route refuses that with 422 after it has
# accepted the caller, so a 422 shows the route is there and no model is ever called.
_SCRIPT = """
import asyncio
import json

from fastapi.testclient import TestClient

from infra.database import init_db

init_db()

from eval.credentials import AUTH_QUERY_KEY, mint_disposable_token
from infra.corsia_agent import get_corsia_agent
from main import app
from tools.corsia_api import CorsiaApiTool

token = mint_disposable_token("person")  # the first account, so it also gets the CORSIA agent
agent = get_corsia_agent()
assert agent

body = {"input": "hi", "metadata": {}}
client = TestClient(app)
person = client.post("/api/eval/turn", params={AUTH_QUERY_KEY: token}, json=body).status_code
signed_in = client.get("/api/threads", params={AUTH_QUERY_KEY: token}).status_code


async def ask(method, path, **kwargs):
    return await CorsiaApiTool().execute(method, path, _thread_id=agent, **kwargs)


async def ask_both():
    return await ask("GET", "/api/threads"), await ask("POST", "/api/eval/turn", body=body)


control, answer = asyncio.run(ask_both())
print("RESULT " + json.dumps({
    "signed_in": signed_in, "person": person,
    "agent_control": json.loads(control)["status"], "agent": answer,
}))
"""


def _answers(tmp_path: Path, test_mode: str | None) -> dict:
    script = tmp_path / "ask_the_route.py"
    script.write_text(_SCRIPT)
    roots = {name: tmp_path / name for name in ("home", "workspace", "state")}
    for root in roots.values():
        root.mkdir()
    env = {**os.environ, "HOME": str(roots["home"]), "PYTHONPATH": str(BACKEND),
           "CORSIA_WORKSPACE": str(roots["workspace"]), "CORSIA_STATE_DIR": str(roots["state"]),
           "CORSIA_ANALYTICS_DISABLE": "1"}
    env.pop("CORSIA_TEST_MODE", None)
    if test_mode is not None:
        env["CORSIA_TEST_MODE"] = test_mode
    result = subprocess.run([sys.executable, str(script)], cwd=BACKEND, env=env,
                            capture_output=True, text=True, timeout=120)
    lines = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    assert result.returncode == 0 and lines, result.stderr[-4000:]
    answers = json.loads(lines[0].removeprefix("RESULT "))
    # Both callers are accepted elsewhere, so what the route answers is about the route.
    assert (answers["signed_in"], answers["agent_control"]) == (200, 200), answers
    return answers


def test_an_ordinary_backend_does_not_serve_the_evaluation_route(tmp_path: Path) -> None:
    answers = _answers(tmp_path, None)

    assert answers["person"] == 405, answers
    assert "No CORSIA API route matches POST /api/eval/turn" in answers["agent"], answers


def test_a_backend_in_test_mode_serves_the_evaluation_route(tmp_path: Path) -> None:
    answers = _answers(tmp_path, "1")

    assert answers["person"] == 422, answers
    assert json.loads(answers["agent"])["status"] == 422, answers
