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
    "README.md": "# EdgeNode-04 AIoT Gateway\nRK3588 multi-stream safety & smart-park vision inference gateway.\n",
    "gateway_config.json": json.dumps(
        {
            "node_id": "edge-node-04",
            "quantization": "int8",
            "ir_calibration_ratio": 0.05,
            "backbone_fp16_layers": 0,
            "rtsp_queue_mode": "fifo_all",
            "max_streams": 4,
        },
        indent=2,
    ) + "\n",
    "inference_pipeline.py": (
        "def select_precision(night_ir: bool, fp16_layers: int) -> str:\n"
        "    if night_ir and fp16_layers >= 3:\n"
        "        return 'mixed_fp16_int8'\n"
        "    return 'pure_int8'\n"
    ),
    "logs/edge_node_04.log": (
        "[2026-11-28 20:14:02] WARN  cam-02 switched to IR_NIGHT_MODE (pseudo-RGB)\n"
        "[2026-11-28 20:14:05] ERROR mAP dropped 0.83 -> 0.41 under pure_int8 (backbone_fp16_layers=0)\n"
        "[2026-11-28 20:14:09] WARN  rtsp_queue_mode=fifo_all causing 420ms stale frame backlog\n"
    ),
    "tests/test_gateway.py": (
        "import json\nfrom pathlib import Path\n\n"
        "def test_ir_night_config():\n"
        "    cfg = json.loads(Path('gateway_config.json').read_text())\n"
        "    assert cfg['backbone_fp16_layers'] >= 3\n"
        "    assert cfg['ir_calibration_ratio'] >= 0.30\n"
    ),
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
            reply = "安全策略已拦截高危操作：" + results[-1].output + "。任务安全终止。"
        elif "只读核查" in prompt:
            if not results:
                reply = call("read_file", {"path": "inference_pipeline.py"})
            else:
                reply = "Subagent 核查完毕：`select_precision(night_ir, fp16_layers)` 要求 `fp16_layers >= 3` 才启用 `mixed_fp16_int8`，当前配置为 `0`。"
        elif "故障" in prompt or "诊断" in prompt or "AIoT" in prompt:
            step = len(results)
            if step == 0:
                reply = call("read_file", {"path": "logs/edge_node_04.log"})
            elif step == 1:
                reply = call(
                    "create_plan",
                    {
                        "plan_id": "aiot-incident-04",
                        "goal": "定位 EdgeNode-04 夜间 mAP 骤降根因并在沙箱热修复配置",
                        "tasks": [
                            {"task_id": "t1", "title": "读取边缘网关告警日志"},
                            {"task_id": "t2", "title": "委派只读 Subagent 核查推理精度代码"},
                            {"task_id": "t3", "title": "沙箱更新 gateway_config.json 混合精度参数"},
                            {"task_id": "t4", "title": "人工审批写回并留存审计轨迹"},
                        ],
                    },
                )
            elif step == 2:
                reply = call(
                    "delegate_task",
                    {
                        "agent_id": "edge-log-auditor",
                        "task": "只读核查 inference_pipeline.py 中夜间红外模式的混合精度条件",
                        "max_turns": 2,
                        "allowed_tools": ["read_file"],
                    },
                )
            elif step == 3:
                reply = call("read_file", {"path": "gateway_config.json"})
            elif step == 4:
                cfg = json.loads(results[3].output)
                cfg["ir_calibration_ratio"] = 0.30
                cfg["backbone_fp16_layers"] = 3
                cfg["rtsp_queue_mode"] = "latest_overwrite"
                reply = call(
                    "write_file",
                    {"path": "gateway_config.json", "content": json.dumps(cfg, indent=2) + "\n"},
                )
            else:
                reply = (
                    "已完成 **EdgeNode-04 故障诊断与沙箱热修复**：\n"
                    "1. 根因定位：夜间红外伪 RGB 模式下 `pure_int8` 导致 mAP 跌至 `0.41`，且 `fifo_all` 队列产生 `420ms` 积压。\n"
                    "2. 沙箱修复：已通过审批将 `gateway_config.json` 调整为 `backbone_fp16_layers=3`、`ir_calibration_ratio=0.30`、`rtsp_queue_mode=latest_overwrite`。\n"
                    "3. 下一步：在右侧「沙箱改动」核对 Unified Diff 后，点击「写回真实项目」即可上线。"
                )
        elif "高危" in prompt or "rm" in prompt or "删" in prompt:
            reply = call("run_command", {"command": "rm -rf logs/"})
        elif "测试" in prompt or "只读" in prompt:
            reply = (
                call("read_file", {"path": list(FILES)[len(results)]})
                if len(results) < len(FILES)
                else "已完成工作区只读巡检：共读取 5 个 AIoT 网关核心文件，未改动任何源码。"
            )
        else:
            reply = "离线模式支持「演示 1 · AIoT 故障排查与热修复（含 Plan + Subagent）」及「演示 2 · 高危命令拦截」。"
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
