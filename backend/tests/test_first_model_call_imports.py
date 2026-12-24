"""The first model call after the backend starts imports nothing on the event loop."""

import os
import subprocess
import sys

# A provider on loopback that streams text, a tool call and usage. The finder sees every module
# as it is first looked for and never finds it, so imports go on as usual.
_CODE = '''
import asyncio, json, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import main
from llm.base import base_completion

on_loop, off_loop = [], []


class Recorder:
    @staticmethod
    def find_spec(name, path=None, target=None):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            off_loop.append(name)
        else:
            on_loop.append(name)
        return None


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        call = {"index": 0, "id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}
        for delta, finish, usage in (
            ({"role": "assistant", "content": "hi"}, None, None),
            ({"tool_calls": [call]}, None, None),
            ({}, "tool_calls", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}),
        ):
            chunk = {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "m",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], "usage": usage}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\\n\\n")
        self.wfile.write(b"data: [DONE]\\n\\n")

    def log_message(self, *args):
        pass


async def first_call(port):
    async def ignore(*args, **kwargs):
        pass

    function = {"name": "f", "parameters": {"type": "object", "properties": {}}}
    return await base_completion(
        [{"role": "user", "content": "x"}], [{"type": "function", "function": function}],
        model="openai/m", api_base=f"http://127.0.0.1:{port}/v1", api_key="placeholder",
        on_content_chunk=ignore, on_reasoning_chunk=ignore, on_tool_call_chunk=ignore,
        retry_transient_errors=False,
    )


server = HTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=server.serve_forever, daemon=True).start()
sys.meta_path.insert(0, Recorder)
response = asyncio.run(first_call(server.server_port))
assert response.content == "hi" and len(response.tool_calls) == 1, response
# Without this an import made before the recorder, or never made, would pass the check below.
assert "openai.resources.chat" in on_loop + off_loop
client = [name for name in on_loop if name.split(".")[0] in ("litellm", "openai", "jiter", "encodings")]
assert not client, f"imported on the event loop: {client}"
'''


def test_the_first_model_call_imports_no_client_code_on_the_loop(tmp_path):
    env = os.environ | {
        "CORSIA_WORKSPACE": str(tmp_path / "workspace"), "CORSIA_STATE_DIR": str(tmp_path / "state"),
        "CORSIA_TEST_MODE": "1", "CORSIA_ANALYTICS_DISABLE": "1",
    }
    # Ends a hung import or call; the limit test_startup_response_classes.py gives the same startup.
    result = subprocess.run(
        [sys.executable, "-c", _CODE], env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
