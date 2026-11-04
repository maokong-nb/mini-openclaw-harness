import asyncio
import contextlib
import difflib
import logging
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from miniclaw.core.messages import ToolCall, ToolResultContent
from miniclaw.observability.metrics import metrics_from_events
from miniclaw.observability.redaction import Redactor
from miniclaw.tools.types import ToolContext
from miniclaw.webui.approval import WebApprovalProvider
from miniclaw.webui.events import EventHub, HubTraceSink

if TYPE_CHECKING:
    from miniclaw.app import MiniClawApp

logger = logging.getLogger(__name__)

RESULT_PREVIEW_LIMIT = 4000
DIFF_LIMIT = 20_000


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…(+{len(text) - limit} chars)"


class ObservedToolExecutor:
    """Pass tool results to the browser as they happen.

    The agent loop records results in the conversation but does not emit them
    as events, so the web UI wraps the executor instead of changing the loop.
    """

    def __init__(self, inner, hub: EventHub, redactor: Redactor) -> None:
        self.inner = inner
        self.hub = hub
        self.redactor = redactor

    async def execute(self, call: ToolCall, context: ToolContext) -> ToolResultContent:
        result = await self.inner.execute(call, context)
        await self.hub.publish(
            {
                "type": "tool_result",
                "run_id": context.run_id,
                "tool_call_id": result.tool_call_id,
                "tool_name": call.name,
                "is_error": result.is_error,
                "output": self.redactor.redact(
                    _truncate(result.output, RESULT_PREVIEW_LIMIT)
                ),
            }
        )
        return result

    def __getattr__(self, name: str):
        return getattr(self.inner, name)


class WebSession:
    """One MiniClaw app driven from the browser, one input at a time."""

    def __init__(
        self,
        app: "MiniClawApp",
        hub: EventHub,
        approvals: WebApprovalProvider,
        redactor: Redactor,
    ) -> None:
        self.app = app
        self.hub = hub
        self.approvals = approvals
        self.redactor = redactor
        self.task: asyncio.Task[None] | None = None
        if app.agent.tool_executor is not None:
            app.agent.tool_executor = ObservedToolExecutor(
                app.agent.tool_executor, hub, redactor
            )

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    def submit(self, text: str) -> bool:
        """Start processing one input; False while the previous one still runs."""
        if self.busy:
            return False
        self.task = asyncio.create_task(self._process(text))
        return True

    async def _process(self, text: str) -> None:
        await self.hub.publish({"type": "user_input", "text": text})
        try:
            command = await self.app.handle_command(text)
            if command.handled:
                output = command.output
                if command.exit_requested:
                    output = "网页版不用退出命令：关掉浏览器标签，再在终端按 Ctrl-C 即可。"
                await self.hub.publish(
                    {
                        "type": "command_result",
                        "command": text.split(" ", 1)[0],
                        "output": self.redactor.redact(output or ""),
                    }
                )
                return
            result = await self.app.run_prompt(
                text,
                trace_sinks=(HubTraceSink(self.hub, self.redactor),),
            )
            await self.hub.publish(
                {
                    "type": "run_finished",
                    "run_id": result.run_id,
                    "status": result.status.value,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.exception("web input failed")
            await self.hub.publish(
                {"type": "error", "message": f"{type(error).__name__}: 处理失败"}
            )
        finally:
            with contextlib.suppress(Exception):
                await self.hub.publish({"type": "idle"})

    async def close(self) -> None:
        self.approvals.deny_all()
        if self.task is not None and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task

    def state(self) -> dict[str, object]:
        return {
            "busy": self.busy,
            "model": self.app.config.model,
            "workspace": self.app.config.workspace.as_posix(),
            "sandbox": self.app.workspace_session.workspace.as_posix(),
            "pending_approvals": self.approvals.pending_payloads(),
        }

    def metrics(self) -> dict[str, object]:
        events = self.app.last_result.events if self.app.last_result else ()
        return asdict(metrics_from_events(events))

    def changes(self) -> list[dict[str, object]]:
        """Unified diffs of what the agent changed in the sandbox copy."""
        source_root = self.app.config.workspace
        sandbox_root = self.app.workspace_session.workspace
        entries: list[dict[str, object]] = []
        for path in self.app.workspace_changes():
            before = _read_text(source_root / path)
            after = _read_text(sandbox_root / path)
            if not (source_root / path).exists():
                state = "new"
            elif not (sandbox_root / path).exists():
                state = "deleted"
            else:
                state = "modified"
            if before is _BINARY or after is _BINARY:
                diff = "(二进制文件，不显示差异)"
            else:
                diff = "".join(
                    difflib.unified_diff(
                        (before or "").splitlines(keepends=True),
                        (after or "").splitlines(keepends=True),
                        fromfile=f"项目/{path.as_posix()}",
                        tofile=f"沙箱/{path.as_posix()}",
                    )
                )
            entries.append(
                {
                    "path": path.as_posix(),
                    "state": state,
                    "diff": self.redactor.redact(_truncate(diff, DIFF_LIMIT)),
                }
            )
        return entries


_BINARY = object()


def _read_text(path: Path):
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return _BINARY
