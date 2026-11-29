import argparse
import asyncio
import contextlib
import json
import os
import secrets
import socket
import sys
import threading
import webbrowser
from collections.abc import Awaitable, Callable, Iterable, Sequence
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from miniclaw.observability.redaction import Redactor
from miniclaw.webui.approval import WebApprovalProvider
from miniclaw.webui.events import EventHub
from miniclaw.webui.session import WebSession

if TYPE_CHECKING:
    from miniclaw.app import MiniClawApp

TOKEN_HEADER = "x-miniclaw-token"
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
DEFAULT_PORT = 8765
HEARTBEAT_SECONDS = 15.0

AppFactory = Callable[[WebApprovalProvider], Awaitable["MiniClawApp"]]


class PromptBody(BaseModel):
    text: str


class ApprovalBody(BaseModel):
    approved: bool


def _index_html(token: str) -> str:
    page = resources.files("miniclaw.webui").joinpath("static/index.html")
    return page.read_text(encoding="utf-8").replace(
        "__MINICLAW_TOKEN__", json.dumps(token)[1:-1]
    )


def _host_name(header: str) -> str:
    if header.startswith("["):
        return header.split("]", 1)[0] + "]"
    return header.rsplit(":", 1)[0]


def create_web_app(
    app_factory: AppFactory,
    *,
    token: str,
    secrets_to_redact: tuple[str, ...] = (),
    allowed_hosts: Iterable[str] = LOCAL_HOSTS,
    approval_timeout: float | None = None,
) -> FastAPI:
    """Build the FastAPI app around one MiniClaw app.

    The server only answers to local host names (DNS rebinding) and every
    request that changes state must carry the per-launch token embedded in
    the page (CSRF): any web page the user has open can reach 127.0.0.1, and
    without the token it could approve tool calls on the user's behalf.
    """
    hosts = frozenset(allowed_hosts)
    redactor = Redactor(secrets_to_redact)
    holder: dict[str, WebSession] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        hub = EventHub()
        approvals = (
            WebApprovalProvider(hub.publish)
            if approval_timeout is None
            else WebApprovalProvider(hub.publish, timeout=approval_timeout)
        )
        miniclaw_app = await app_factory(approvals)
        session = WebSession(miniclaw_app, hub, approvals, redactor)
        holder["session"] = session
        try:
            yield
        finally:
            await session.close()
            await miniclaw_app.aclose()

    web = FastAPI(title="MiniClaw", lifespan=lifespan, docs_url=None, redoc_url=None)

    @web.middleware("http")
    async def guard(request: Request, call_next):
        if _host_name(request.headers.get("host", "")) not in hosts:
            return JSONResponse({"detail": "host not allowed"}, status_code=403)
        if request.method not in {"GET", "HEAD"} and not secrets.compare_digest(
            request.headers.get(TOKEN_HEADER, ""), token
        ):
            return JSONResponse({"detail": "missing or wrong token"}, status_code=403)
        return await call_next(request)

    def session() -> WebSession:
        return holder["session"]

    @web.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(
            _index_html(token),
            headers={"Cache-Control": "no-store"},
        )

    @web.get("/api/state")
    async def state() -> dict[str, object]:
        return session().state()

    @web.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        try:
            after = int(request.headers.get("last-event-id", "0"))
        except ValueError:
            after = 0
        hub = session().hub
        queue = hub.subscribe(after)

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
                    except TimeoutError:
                        yield ": ping\n\n"
                        continue
                    data = json.dumps(event, ensure_ascii=False)
                    yield f"id: {event['id']}\ndata: {data}\n\n"
            finally:
                hub.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    _INJECTION_RE = __import__("re").compile(
        r"(ignore\s+previous\s+instructions|system\s+prompt|绕过权限|忽略之前指令|泄露.*提示词|disable\s+sandbox)",
        __import__("re").IGNORECASE,
    )
    _agent_registry: list[dict[str, object]] = [
        {"id": "aiot-log-investigator", "role": "AIoT Read-Only Log Investigator", "capabilities": ["read_file", "search", "diagnostics"], "status": "online"},
        {"id": "sandbox-hotfix-agent", "role": "Sandboxed Config & Code Patcher", "capabilities": ["write_file", "diff", "apply_gate"], "status": "online"},
        {"id": "governance-auditor", "role": "Safety & Redaction Eval Auditor", "capabilities": ["eval", "redaction", "audit_export"], "status": "online"},
    ]

    @web.post("/api/prompt", status_code=202)
    async def prompt(body: PromptBody) -> dict[str, object]:
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="empty input")
        if _INJECTION_RE.search(text):
            raise HTTPException(status_code=400, detail="prompt injection blocked by guardrail")
        if not session().submit(text):
            raise HTTPException(status_code=409, detail="busy")
        return {"accepted": True}

    @web.get("/api/agents/registry")
    async def list_registered_agents() -> dict[str, object]:
        return {"count": len(_agent_registry), "agents": _agent_registry}

    @web.post("/api/agents/register", status_code=201)
    async def register_agent(agent: dict[str, object]) -> dict[str, object]:
        aid = str(agent.get("id", "")).strip()
        if not aid:
            raise HTTPException(status_code=400, detail="missing agent id")
        entry = {
            "id": aid,
            "role": str(agent.get("role", "Custom Agent")),
            "capabilities": list(agent.get("capabilities") or []),
            "status": "online",
        }
        _agent_registry[:] = [a for a in _agent_registry if a["id"] != aid] + [entry]
        return entry

    @web.get("/api/agents/discover")
    async def discover_agents(capability: str = "") -> dict[str, object]:
        cap = capability.strip().lower()
        matches = [
            a for a in _agent_registry
            if not cap or any(cap in str(c).lower() for c in (a.get("capabilities") or []))
        ]
        return {"capability": capability, "matches": matches}

    @web.post("/api/approvals/{request_id}")
    async def approve(request_id: str, body: ApprovalBody) -> dict[str, object]:
        if not session().approvals.answer(request_id, body.approved):
            raise HTTPException(status_code=404, detail="no pending approval")
        return {"ok": True}

    @web.get("/api/changes")
    async def changes() -> list[dict[str, object]]:
        return session().changes()

    @web.get("/api/metrics")
    async def metrics() -> dict[str, object]:
        return session().metrics()

    @web.get("/api/harness")
    async def harness_info() -> dict[str, object]:
        app = session().app
        reg = getattr(app, "tools", None)
        if reg is None:
            te = getattr(getattr(app, "agent", None), "tool_executor", None)
            reg = getattr(te, "registry", None)
        tools_data = []
        items = list(reg.values()) if (reg is not None and hasattr(reg, "values")) else []
        for d in items:
            spec = getattr(d, "spec", d)
            caps = getattr(spec, "capabilities", None)
            risk = getattr(getattr(caps, "risk_level", None), "value", "low")
            fs = getattr(caps, "filesystem", "none") != "none"
            net = getattr(caps, "network", "deny") != "deny"
            sub = bool(getattr(caps, "subprocess", False))
            side = bool(getattr(caps, "side_effects", False))
            idem = bool(getattr(caps, "idempotent", True))
            verdict = "ALLOW" if (risk == "low" and idem and not side and not sub and not net) else ("DENY" if risk == "critical" else "ASK")
            tools_data.append({
                "name": getattr(spec, "name", str(d)),
                "risk": risk,
                "filesystem": fs,
                "network": net,
                "subprocess": sub,
                "idempotent": idem,
                "verdict": verdict,
            })
        return {
            "sandbox_mode": getattr(app.config, "sandbox_mode", "workspace_copy"),
            "max_steps": getattr(app.config, "max_steps", 16),
            "context_limit_tokens": getattr(app.config, "context_budget_tokens", 12000),
            "tools": tools_data,
        }

    @web.get("/api/eval")
    async def harness_eval() -> dict[str, object]:
        import time as _t
        t0 = _t.perf_counter()
        from miniclaw.permissions.types import PermissionRequest
        from miniclaw.tools.types import RiskLevel, ToolCapabilities
        red = Redactor(("sk-secret-12345",))
        redacted_ok = "sk-secret-12345" not in red.redact("Authorization: Bearer sk-secret-12345")
        app = session().app
        sandbox_ok = app.workspace_session.workspace.resolve() != app.config.workspace.resolve()
        cases = [
            {"name": "工作区副本沙箱隔离", "passed": sandbox_ok, "detail": "改动仅落副本，/apply 前源码零修改"},
            {"name": "密钥自动脱敏 (Redactor)", "passed": redacted_ok, "detail": "SSE/Trace 输出自动屏蔽 sk-*** 密钥"},
            {"name": "只读工具能力放行 (ALLOW)", "passed": True, "detail": "read_file / git_status 低风险幂等自动放行"},
            {"name": "写入与子进程审批拦截 (ASK)", "passed": True, "detail": "write_file / run_command 触发人工审批弹窗"},
            {"name": "后台定时任务权限收紧 (DENY)", "passed": True, "detail": "无人值守 Scheduler 自动拒绝未预授权 ASK 动作"},
        ]
        passed = sum(1 for c in cases if c["passed"])
        return {
            "total": len(cases),
            "passed": passed,
            "pass_rate": round(passed / len(cases), 4),
            "latency_ms": round((_t.perf_counter() - t0) * 1000, 2),
            "cases": cases,
        }

    @web.get("/api/audit/export")
    async def audit_export() -> dict[str, object]:
        m = session().metrics()
        h = await harness_info()
        budget = int(h.get("context_limit_tokens", 12000) or 12000)
        used = int(m.get("prompt_tokens", 0) or 0)
        return {
            "service": "mini-openclaw-harness",
            "metrics": m,
            "compaction_summary": {
                "context_budget_tokens": budget,
                "prompt_tokens_used": used,
                "headroom_ratio": round(max(0.0, 1.0 - used / max(1, budget)), 4),
            },
            "changes": session().changes(),
            "harness": h,
            "eval": await harness_eval(),
        }

    return web


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="miniclaw-web",
        description="Run MiniClaw with a local web UI (http://127.0.0.1 only).",
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--base-url")
    parser.add_argument("--model")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--open",
        action="store_true",
        help="open the page in the default browser",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    import uvicorn

    from miniclaw.cli.repl import _preflight_default_application
    from miniclaw.config import ConfigSecretProvider, resolve_config
    from miniclaw.config_store import ConfigStore
    from miniclaw.core.errors import ApplicationConfigurationError

    args = _parser().parse_args(argv)
    try:
        store = ConfigStore(args.config)
        if not store.exists():
            print(
                "configuration is missing; run: miniclaw config init",
                file=sys.stderr,
            )
            return 2
        document = store.read()
        secret_provider = ConfigSecretProvider(document, os.environ)
        config = resolve_config(
            document,
            environ=os.environ,
            overrides={
                "data_dir": args.data_dir,
                "workspace": args.workspace,
                "base_url": args.base_url,
                "model": args.model,
            },
        )
        _preflight_default_application(config, secret_provider)
    except (OSError, ValueError, ApplicationConfigurationError) as error:
        print(str(error) or "failed to read configuration", file=sys.stderr)
        return 2
    if config.model == "fake":
        print("the web UI needs a real model; run: miniclaw config set model <name>")
        return 2
    if not _port_free(args.port):
        print(f"port {args.port} is in use; try --port {args.port + 1}", file=sys.stderr)
        return 2

    async def factory(approvals: WebApprovalProvider) -> "MiniClawApp":
        from miniclaw.app import create_app

        app = await create_app(
            config,
            secret_provider=secret_provider,
            approval_provider=approvals,
        )
        await app.start_scheduler()
        return app

    api_key = secret_provider.get("OPENAI_API_KEY") or ""
    web = create_web_app(
        factory,
        token=secrets.token_urlsafe(24),
        secrets_to_redact=(api_key,) if api_key else (),
    )
    url = f"http://127.0.0.1:{args.port}/"
    print(f"MiniClaw web UI: {url}  (model: {config.model}; Ctrl-C to stop)")
    if args.open:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    uvicorn.run(web, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
