"""Exercise the release smoke command through a scripted, loopback SSE endpoint."""

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

SMOKE = Path(__file__).resolve().parents[2] / "scripts" / "real_model_smoke.py"


def packet(delta: dict, finish: str | None = None) -> bytes:
    body = {"choices": [{"delta": delta, "finish_reason": finish}]}
    return ("data: " + json.dumps(body) + "\n\n").encode()


@pytest.mark.parametrize("uses_tool", [True, False], ids=["reads-file", "text-only"])
def test_model_smoke_requires_a_real_tool_result(uses_tool: bool) -> None:
    requests = []

    class Fixture(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(request)
            last = request["messages"][-1]
            if not uses_tool:
                data = packet({"content": "I have read the file."}, "stop")
            elif last["role"] == "tool":
                data = packet({"content": last["content"]}, "stop")
            else:
                call = {
                    "index": 0, "id": "fixture-read", "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path":'},
                }
                tail = {"index": 0, "function": {"arguments": '"README.md"}'}}
                data = packet({"tool_calls": [call]})
                data += packet({"tool_calls": [tail]}, "tool_calls")
            data += b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = {
                **os.environ,
                "OPENAI_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                "OPENAI_MODEL": "offline-stream-fixture",
                "OPENAI_API_KEY": "local-fixture-only",
                "no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1",
            }
            result = subprocess.run(
                [sys.executable, str(SMOKE)], env=env, capture_output=True,
                text=True, timeout=15, check=False,
            )
        finally:
            server.shutdown()
            thread.join()

    assert requests[0]["stream"] is True
    assert [t["function"]["name"] for t in requests[0]["tools"]] == ["read_file"]
    if uses_tool:
        assert result.returncode == 0, result.stderr
        assert len(requests) == 2
        tool_result = requests[1]["messages"][-1]
        assert tool_result["role"] == "tool"
        assert tool_result["tool_call_id"] == "fixture-read"
        assert tool_result["content"].startswith("Verification code: ")
        assert "read-only smoke passed" in result.stdout
    else:
        assert result.returncode != 0
        assert len(requests) == 1
        assert "read_file did not return" in result.stderr
