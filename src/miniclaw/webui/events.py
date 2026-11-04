import asyncio
from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

from miniclaw.core.events import EventEnvelope
from miniclaw.observability.redaction import Redactor

HISTORY_LIMIT = 5000


class EventHub:
    """Fan events out to every connected browser.

    Each event gets an increasing id. A browser that reconnects sends the last
    id it saw and only receives what it missed; a fresh page gets the whole
    history, so reloading the tab restores the conversation.
    """

    def __init__(self, *, history_limit: int = HISTORY_LIMIT) -> None:
        self.history_limit = history_limit
        self.history: list[dict[str, object]] = []
        self.subscribers: set[asyncio.Queue[dict[str, object]]] = set()
        self.last_id = 0

    async def publish(self, event: dict[str, object]) -> None:
        self.last_id += 1
        stamped = {"id": self.last_id, **event}
        self.history.append(stamped)
        if len(self.history) > self.history_limit:
            del self.history[: len(self.history) - self.history_limit]
        for queue in tuple(self.subscribers):
            queue.put_nowait(stamped)

    def subscribe(self, after_id: int = 0) -> asyncio.Queue[dict[str, object]]:
        queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        for event in self.history:
            if int(event["id"]) > after_id:
                queue.put_nowait(event)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, object]]) -> None:
        self.subscribers.discard(queue)


def plain(value: object) -> object:
    """Convert event payloads into JSON-friendly data."""
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def envelope_to_event(envelope: EventEnvelope, redactor: Redactor) -> dict[str, object]:
    return {
        "type": "run_event",
        "event": type(envelope.payload).__name__,
        "run_id": envelope.run_id,
        "sequence": envelope.sequence,
        "timestamp": envelope.timestamp.isoformat(),
        "data": redactor.redact(plain(envelope.payload)),
    }


class HubTraceSink:
    """A trace sink that streams a run's events to the browser."""

    def __init__(self, hub: EventHub, redactor: Redactor) -> None:
        self.hub = hub
        self.redactor = redactor

    async def emit(self, envelope: EventEnvelope) -> None:
        await self.hub.publish(envelope_to_event(envelope, self.redactor))
