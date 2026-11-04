import json

from miniclaw.agent.loop import (
    AgentLoop,
    ApprovalRequested,
    ApprovalResolved,
    arguments_preview,
)
from miniclaw.core.messages import ResponseCompleted, TextDelta, ToolCallDelta
from miniclaw.model.scripted import ScriptedModel
from miniclaw.observability.redaction import Redactor
from miniclaw.permissions.approval import InMemoryApprovalProvider
from miniclaw.permissions.policy import DefaultPermissionPolicy
from miniclaw.permissions.types import ApprovalResolution, PermissionRequest
from miniclaw.tools.registry import ToolRegistry
from miniclaw.tools.types import RegisteredTool, RiskLevel, ToolCapabilities, ToolSpec


async def test_approval_is_bound_to_one_request() -> None:
    provider = InMemoryApprovalProvider({"approval-1": True})
    request = PermissionRequest(
        "approval-1",
        "run-1",
        "call-1",
        "run_command",
        '{"argv":["python","-V"]}',
        ToolCapabilities(
            filesystem="workspace-write",
            subprocess=True,
            risk_level=RiskLevel.HIGH,
            side_effects=True,
            idempotent=False,
        ),
        "subprocess with side effects",
    )

    first = await provider.resolve(request)
    second = await provider.resolve(request)

    assert first.approved is True
    assert second.approved is False
    assert second.reason == "approval already consumed"


async def test_denied_tool_is_not_executed() -> None:
    calls = 0

    async def dangerous(arguments, context) -> str:
        nonlocal calls
        calls += 1
        return "executed"

    registry = ToolRegistry()
    registry.register(
        RegisteredTool(
            ToolSpec(
                "dangerous",
                "Dangerous action",
                {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
                ToolCapabilities(
                    filesystem="workspace-write",
                    subprocess=True,
                    risk_level=RiskLevel.HIGH,
                    side_effects=True,
                    idempotent=False,
                ),
            ),
            dangerous,
        )
    )
    provider = ScriptedModel(
        (
            (
                ToolCallDelta(0, "call-1", "dangerous", "{}"),
                ResponseCompleted("tool_calls"),
            ),
            (TextDelta("denied safely"), ResponseCompleted("stop")),
        )
    )
    loop = AgentLoop(
        provider,
        "fake",
        tools=registry,
        permission_policy=DefaultPermissionPolicy(),
        approval_provider=InMemoryApprovalProvider({}),
    )

    result = await loop.run("do it")

    assert calls == 0
    assert result.messages[2].content[0].is_error is True
    assert result.messages[2].content[0].output == "permission denied"
    assert any(isinstance(event.payload, ApprovalRequested) for event in result.events)
    assert any(isinstance(event.payload, ApprovalResolved) for event in result.events)


class RecordingApprovalProvider:
    def __init__(self) -> None:
        self.requests: list[PermissionRequest] = []

    async def resolve(self, request: PermissionRequest) -> ApprovalResolution:
        self.requests.append(request)
        return ApprovalResolution(request.request_id, False, "denied")


async def test_approver_sees_arguments_with_secrets_masked() -> None:
    async def run_command(arguments, context) -> str:
        return "executed"

    registry = ToolRegistry()
    registry.register(
        RegisteredTool(
            ToolSpec(
                "run_command",
                "Run a command",
                {"type": "object", "properties": {}, "required": []},
                ToolCapabilities(
                    filesystem="workspace-write",
                    subprocess=True,
                    risk_level=RiskLevel.HIGH,
                    side_effects=True,
                    idempotent=False,
                ),
            ),
            run_command,
        )
    )
    arguments = {
        "argv": ["curl", "-H", "Bearer sk-live-123", "https://example.com"],
        "env": {"token": "plain-token"},
    }
    provider = ScriptedModel(
        (
            (
                ToolCallDelta(0, "call-1", "run_command", json.dumps(arguments)),
                ResponseCompleted("tool_calls"),
            ),
            (TextDelta("stopped"), ResponseCompleted("stop")),
        )
    )
    approvals = RecordingApprovalProvider()
    loop = AgentLoop(
        provider,
        "fake",
        tools=registry,
        permission_policy=DefaultPermissionPolicy(),
        approval_provider=approvals,
        argument_redactor=Redactor(("sk-live-123",)),
    )

    await loop.run("call the api")

    preview = approvals.requests[0].arguments_preview
    assert '"curl"' in preview and "https://example.com" in preview
    assert "sk-live-123" not in preview
    assert "plain-token" not in preview
    assert preview.count("[REDACTED]") == 2


def test_arguments_preview_is_capped() -> None:
    preview = arguments_preview({"content": "x" * 5000}, Redactor(), limit=100)

    assert len(preview) < 200
    assert preview.endswith("chars)")
