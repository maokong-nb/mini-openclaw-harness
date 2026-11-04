import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict

from miniclaw.permissions.types import ApprovalResolution, PermissionRequest

DEFAULT_APPROVAL_TIMEOUT_SECONDS = 600.0

Publish = Callable[[dict[str, object]], Awaitable[None]]


def approval_payload(request: PermissionRequest) -> dict[str, object]:
    capabilities = {
        name: getattr(value, "value", value)
        for name, value in asdict(request.capabilities).items()
    }
    return {
        "type": "approval_requested",
        "request_id": request.request_id,
        "run_id": request.run_id,
        "tool_call_id": request.tool_call_id,
        "tool_name": request.tool_name,
        "arguments_preview": request.arguments_preview,
        "reason": request.reason,
        "capabilities": capabilities,
    }


class WebApprovalProvider:
    """Turn each approval request into a question waiting on the web page.

    It keeps the CLI provider's contract: a request id can be answered once,
    and anything other than an explicit approval is a denial. That includes
    nobody answering, so an unattended browser tab cannot hold a run open
    forever or let it through by default.
    """

    def __init__(
        self,
        publish: Publish | None = None,
        *,
        timeout: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
    ) -> None:
        self.publish = publish
        self.timeout = timeout
        self.pending: dict[str, tuple[PermissionRequest, asyncio.Future[bool]]] = {}
        self.consumed: set[str] = set()

    async def resolve(self, request: PermissionRequest) -> ApprovalResolution:
        if request.request_id in self.consumed:
            return ApprovalResolution(
                request.request_id, False, "approval already consumed"
            )
        self.consumed.add(request.request_id)
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.pending[request.request_id] = (request, future)
        try:
            if self.publish is not None:
                await self.publish(approval_payload(request))
            try:
                approved = await asyncio.wait_for(future, self.timeout)
                reason = "approved" if approved else "denied"
            except TimeoutError:
                approved, reason = False, "approval timed out"
        finally:
            self.pending.pop(request.request_id, None)
        if self.publish is not None:
            # Tells every open tab the question is closed, including tabs that
            # replay history after a reload.
            await self.publish(
                {
                    "type": "approval_resolved",
                    "request_id": request.request_id,
                    "approved": approved,
                    "reason": reason,
                }
            )
        return ApprovalResolution(request.request_id, approved, reason)

    def answer(self, request_id: str, approved: bool) -> bool:
        """Record the human's answer; False if nothing is waiting under that id."""
        entry = self.pending.get(request_id)
        if entry is None or entry[1].done():
            return False
        entry[1].set_result(bool(approved))
        return True

    def deny_all(self) -> None:
        for _, future in self.pending.values():
            if not future.done():
                future.set_result(False)

    def pending_payloads(self) -> list[dict[str, object]]:
        return [approval_payload(request) for request, _ in self.pending.values()]
