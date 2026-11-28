"""Run the repository's interactive UI in a fresh local sample project."""

import argparse
import ast
import getpass
import json
import secrets
import socket
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import uvicorn

from miniclaw.app import create_app
from miniclaw.config import MiniClawConfig
from miniclaw.core.messages import (
    ResponseCompleted,
    TextContent,
    TextDelta,
    ToolCallDelta,
    ToolResultContent,
)
from miniclaw.webui.server import create_web_app

FILES = {
    "README.md": "# Calculator\nSmall integer arithmetic utilities.\n",
    "calc.py": "def add(a, b):\n    return a + b\n\ndef subtract(a, b):\n    return a - b\n",
    "utils.py": "def double(value):\n    return value * 2\n\ndef square(value):\n    return value * value\n",
    "tests/test_calc.py": "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
}


def call(name, arguments):
    return ToolCallDelta(
        0, uuid4().hex, name, json.dumps(arguments, ensure_ascii=False)
    )


def uncovered(results):
    functions = [
        node.name
        for result in results[1:3]
        for node in ast.parse(result.output).body
        if isinstance(node, ast.FunctionDef)
    ]
    called = {
        node.func.id
        for node in ast.walk(ast.parse(results[3].output))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    return "示例测试中未直接调用的函数：" + "、".join(
        name for name in functions if name not in called
    )


class OfflineDemo:
    async def stream(self, request):
        messages = request.messages
        start = max(i for i, m in enumerate(messages) if m.role == "user")
        prompt = "".join(
            p.text for p in messages[start].content if isinstance(p, TextContent)
        )
        results = [
            p
            for m in messages[start + 1 :]
            for p in m.content
            if isinstance(p, ToolResultContent)
        ]
        if results and results[-1].is_error:
            reply = "工具返回：" + results[-1].output + "。本次任务已停止。"
        elif "注解" in prompt or "改代码" in prompt:
            if not results:
                reply = call("read_file", {"path": "utils.py"})
            elif len(results) == 1:
                original = results[0].output
                updated = original.replace(
                    "def double(value):", "def double(value: int) -> int:"
                ).replace("def square(value):", "def square(value: int) -> int:")
                reply = (
                    call("write_file", {"path": "utils.py", "content": updated})
                    if updated != original
                    else "该文件已没有待补充的示例注解。"
                )
            else:
                reply = "沙箱内的 utils.py 已写入。展开文件差异，点「写回真实项目」可以将它保存到本次示例目录。"
        elif "测试" in prompt or "只读" in prompt:
            reply = (
                call("read_file", {"path": list(FILES)[len(results)]})
                if len(results) < len(FILES)
                else uncovered(results)
            )
        else:
            reply = "离线模式支持「演示 1 · 只读分析」和「演示 2 · 改代码」。可在演示 2 的审批窗口体验批准或拒绝。"
        if isinstance(reply, ToolCallDelta):
            yield reply
            yield ResponseCompleted("tool_calls")
        else:
            yield TextDelta(reply)
            yield ResponseCompleted("stop")


class SessionKey:
    def __init__(self, value):
        self.value = value

    def get(self, name):
        return self.value if name == "OPENAI_API_KEY" else None


def build(root, token, *, base_url=None, model="offline-demo", api_key=None):
    project = root / "project"
    for name, content in FILES.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(content)

    async def factory(approvals):
        return await create_app(
            MiniClawConfig(root / "data", project, model=model, base_url=base_url),
            provider=None if api_key else OfflineDemo(),
            secret_provider=SessionKey(api_key),
            approval_provider=approvals,
        )

    return create_web_app(
        factory, token=token, secrets_to_redact=(api_key,) if api_key else ()
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    options = {}
    if args.live:
        url = input("OpenAI-compatible HTTPS base URL (including /v1): ").strip()
        if urlparse(url).scheme != "https" or not urlparse(url).hostname:
            parser.error("Enter the HTTPS base URL from your provider.")
        model = input("Model ID from this provider: ").strip()
        key = getpass.getpass("API key (hidden, current process only): ").strip()
        if not model or not key:
            parser.error("A model ID and API key are required for live mode.")
        options = dict(base_url=url, model=model, api_key=key)
    parent = Path.home() / "MiniClaw-Demos"
    parent.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    app = build(root, secrets.token_urlsafe(24), **options)
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 8765))
        except OSError:
            sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        address = f"http://127.0.0.1:{port}/"
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )

        def open_when_ready():
            while not server.started and not server.should_exit:
                time.sleep(0.1)
            if server.started:
                webbrowser.open(address)

        threading.Thread(target=open_when_ready, daemon=True).start()
        print(
            f"Browser: {address}\nProject: {root / 'project'}\nCtrl+C to stop.",
            flush=True,
        )
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
