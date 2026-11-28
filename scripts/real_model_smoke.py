import asyncio
import os
import tempfile
from pathlib import Path
from uuid import uuid4

from miniclaw.agent.loop import AgentLoop
from miniclaw.agent.state import RunStatus
from miniclaw.config import EnvironmentSecretProvider
from miniclaw.core.messages import ToolCall, ToolResultContent
from miniclaw.model.openai_compat import OpenAICompatibleClient
from miniclaw.observability.trace import JsonlTraceSink
from miniclaw.tools.builtin.files import make_file_tools
from miniclaw.tools.registry import ToolRegistry


async def run() -> None:
    base_url = os.environ["OPENAI_BASE_URL"]
    model = os.environ["OPENAI_MODEL"]
    api_key = EnvironmentSecretProvider().get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("OPENAI_API_KEY is required")

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        workspace = root / "workspace"
        workspace.mkdir()
        marker = uuid4().hex
        (workspace / "README.md").write_text(f"Verification code: {marker}\n")
        tools = ToolRegistry()
        tools.register(make_file_tools()[0])
        trace = JsonlTraceSink(root / "traces", secrets=(api_key,))
        client = OpenAICompatibleClient(base_url, api_key)
        try:
            result = await AgentLoop(
                client,
                model,
                tools=tools,
                workspace=workspace,
                trace_sinks=(trace,),
            ).run(
                "Use read_file to read README.md and reply with the exact "
                "verification code from that file."
            )
        finally:
            await client.aclose()

        read_ids = {
            part.id for message in result.messages for part in message.content
            if isinstance(part, ToolCall) and part.name == "read_file"
            and Path(str(part.arguments.get("path", ""))) == Path("README.md")
        }
        read_confirmed = any(
            isinstance(part, ToolResultContent) and part.tool_call_id in read_ids
            and not part.is_error and marker in part.output
            for message in result.messages for part in message.content
        )
        if not read_confirmed:
            raise SystemExit("read_file did not return the README verification code")
        if result.status is not RunStatus.COMPLETED or marker not in result.output:
            raise SystemExit("final response did not include the README verification code")
        trace_text = "\n".join(
            path.read_text() for path in (root / "traces").glob("*.jsonl")
        )
        if not trace_text:
            raise SystemExit("read-only smoke did not write a trace")
        if api_key in trace_text:
            raise SystemExit("real-model smoke leaked OPENAI_API_KEY into trace")
        print("read-only smoke passed: README tool result, final response, trace")


if __name__ == "__main__":
    asyncio.run(run())
