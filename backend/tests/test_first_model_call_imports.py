"""The first model call after the backend starts imports nothing on the event loop."""

import asyncio
import os
import subprocess
import sys
import threading
import time

import pytest
from llm import first_call_modules

# A provider on loopback that answers each route streamed and whole. The finder sees every module
# as it is first looked for and never finds it, so imports go on as usual.
_CODE = '''
import asyncio, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

CALL = {"index": 0, "id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}
CHAT = {"id": "x", "created": 1, "model": "m", "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
MESSAGE = {"id": "m", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn",
           "content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
RESPONSE = {"id": "r", "object": "response", "created_at": 1, "model": "m", "status": "completed", "tools": [],
            "tool_choice": "auto", "parallel_tool_calls": False, "output": [
                {"id": "i", "type": "message", "role": "assistant", "status": "completed",
                 "content": [{"type": "output_text", "text": "hi", "annotations": []}]}]}


def chat(delta, finish):
    return CHAT | {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


STREAMED = {
    "litellm": [chat({"role": "assistant", "content": "hi"}, None), chat({"tool_calls": [CALL]}, "tool_calls")],
    "openai": [
        {"type": "response.output_text.delta", "sequence_number": 0, "item_id": "i", "output_index": 0,
         "content_index": 0, "delta": "hi", "logprobs": []},
        {"type": "response.completed", "sequence_number": 1, "response": RESPONSE}],
    "anthropic": [
        {"type": "message_start", "message": MESSAGE | {"content": [], "stop_reason": None}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hi"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"}],
}
WHOLE = {
    "litellm": CHAT | {"object": "chat.completion", "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}]},
    "openai": RESPONSE, "anthropic": MESSAGE,
}
case = sys.argv[1]
# The built-in local server is called through LiteLLM too, after a step of its own.
route = "litellm" if case == "omlx" else case


class Provider(BaseHTTPRequestHandler):
    def do_GET(self):
        # The built-in server is asked first whether the model is loaded.
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"models": [{"id": "m", "loaded": True}]}).encode())

    def do_POST(self):
        streamed = json.loads(self.rfile.read(int(self.headers["content-length"]))).get("stream")
        self.send_response(200)
        self.send_header("content-type", "text/event-stream" if streamed else "application/json")
        self.end_headers()
        if not streamed:
            self.wfile.write(json.dumps(WHOLE[route]).encode())
            return
        for event in STREAMED[route]:
            name = f"event: {event['type']}\\n" if "type" in event else ""
            self.wfile.write(f"{name}data: {json.dumps(event)}\\n\\n".encode())
        if route == "litellm":
            self.wfile.write(b"data: [DONE]\\n\\n")

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
os.environ["OPENAI_BASE_URL"] = f"{base}/v1"

import main
from infra.database import init_db
from llm.first_call_modules import MODULES
from llm.router import chat_completion

init_db()
on_loop = []


class Recorder:
    @staticmethod
    def find_spec(name, path=None, target=None):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return None
        on_loop.append(name)


async def calls():
    async def ignore(*args, **kwargs):
        pass

    target = {
        "litellm": {"model": "openai/m", "api_base": f"{base}/v1"},
        "omlx": {"model": "openai/m", "api_base": f"{base}/v1"}, "openai": {"model": "openai/m"},
        "anthropic": {"model": "anthropic/m", "api_base": base},
    }[case]
    chunks = {"on_content_chunk": ignore, "on_reasoning_chunk": ignore, "on_tool_call_chunk": ignore}
    tools = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}]
    for callbacks in (chunks, {}):
        response = await chat_completion(
            [{"role": "user", "content": "x"}], tools, api_key=case, max_tokens=9,
            retry_transient_errors=False, **target, **callbacks,
        )
        assert response.content == "hi", response


sys.meta_path.insert(0, Recorder)
asyncio.run(calls())
assert not on_loop, f"imported on the event loop: {on_loop}"
gone = [name for name in MODULES[route] if name not in sys.modules]
assert not gone, f"listed for this route, but no longer importable: {gone}"
'''


@pytest.mark.parametrize("case", [*first_call_modules.MODULES, "omlx"])
def test_the_first_model_call_imports_nothing_on_the_loop(tmp_path, case):
    env = os.environ | {
        "CORSIA_WORKSPACE": str(tmp_path / "workspace"), "CORSIA_STATE_DIR": str(tmp_path / "state"),
        "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1",
    }
    (tmp_path / "state").mkdir()
    # Ends a hung import or call; the limit test_startup_response_classes.py gives the same startup.
    result = subprocess.run(
        [sys.executable, "-c", _CODE, case], env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("error", [ImportError("moved"), OSError(5, "disk"), AttributeError("upgrade")])
async def test_a_module_that_cannot_load_never_fails_the_call(monkeypatch, error):
    tried = []

    def fail(name):
        tried.append(name)
        raise error

    monkeypatch.setattr(first_call_modules, "_loaded", set())
    monkeypatch.setattr(first_call_modules.importlib, "import_module", fail)
    for _ in range(2):
        await first_call_modules.load_first_call_modules("openai")
    assert tried == list(first_call_modules.MODULES["openai"])


async def test_first_calls_on_different_routes_load_one_at_a_time(monkeypatch):
    """Two threads importing overlapping packages can each hold a lock the other needs."""
    loading, overlapped = set(), []

    def load(name):
        thread = threading.get_ident()
        loading.add(thread)
        time.sleep(0.002)
        overlapped.append(len(loading) > 1)
        loading.discard(thread)

    monkeypatch.setattr(first_call_modules, "_loaded", set())
    monkeypatch.setattr(first_call_modules.importlib, "import_module", load)
    await asyncio.gather(*map(first_call_modules.load_first_call_modules, first_call_modules.MODULES))
    assert len(overlapped) == sum(map(len, first_call_modules.MODULES.values()))
    assert not any(overlapped)
