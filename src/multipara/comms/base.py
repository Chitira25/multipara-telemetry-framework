"""Transport abstractions: topics, message envelope and publisher/subscriber ABCs.

Every concrete transport (MQTT, loopback, HTTP, ...) implements the same two
small interfaces, so the rest of the system never imports a protocol library.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

DEFAULT_PREFIX = "devices"


class TransportError(RuntimeError):
    """Raised when a transport cannot connect or deliver."""


# ----------------------------------------------------------------- topics
def vitals_topic(device_id: str, prefix: str = DEFAULT_PREFIX) -> str:
    return f"{prefix}/{device_id}/vitals"


def alerts_topic(device_id: str, prefix: str = DEFAULT_PREFIX) -> str:
    return f"{prefix}/{device_id}/alerts"


def images_topic(device_id: str, prefix: str = DEFAULT_PREFIX) -> str:
    return f"{prefix}/{device_id}/images"


def topic_matches(topic_filter: str, topic: str) -> bool:
    """MQTT-style wildcard match: ``+`` = one level, ``#`` = remaining levels."""
    f_parts, t_parts = topic_filter.split("/"), topic.split("/")
    for i, part in enumerate(f_parts):
        if part == "#":
            return i == len(f_parts) - 1
        if i >= len(t_parts):
            return False
        if part != "+" and part != t_parts[i]:
            return False
    return len(f_parts) == len(t_parts)


# ---------------------------------------------------------- serialisation
def _json_default(obj: Any) -> Any:
    if hasattr(obj, "tolist"):  # numpy arrays / scalars
        return obj.tolist()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serialisable")


def encode_payload(payload: Mapping[str, Any] | bytes | str) -> bytes:
    """Serialise a payload to compact UTF-8 JSON bytes (bytes pass through)."""
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return json.dumps(payload, separators=(",", ":"), default=_json_default).encode("utf-8")


def decode_payload(raw: bytes | str) -> dict[str, Any]:
    """Inverse of :func:`encode_payload` for JSON-object payloads."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Telemetry payload must be a JSON object")
    return data


@dataclass
class TelemetryMessage:
    """Envelope delivered to subscribers."""

    topic: str
    payload: bytes
    qos: int = 0
    received_at: float = field(default_factory=time.time)

    def json(self) -> dict[str, Any]:
        return decode_payload(self.payload)


MessageCallback = Callable[[TelemetryMessage], None]


# --------------------------------------------------------------------ABCs
class TelemetryPublisher(ABC):
    """Publishes telemetry. Implementations must be safe to call from one thread."""

    topic_prefix: str = DEFAULT_PREFIX

    @abstractmethod
    def connect(self) -> None:
        """Open the underlying connection (raise :class:`TransportError` on failure)."""

    @abstractmethod
    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any] | bytes | str,
        *,
        qos: int | None = None,
        retain: bool = False,
    ) -> None:
        """Publish one message."""

    @abstractmethod
    def close(self) -> None:
        """Release resources. Must be idempotent."""

    # Convenience helpers built on publish() ---------------------------------
    def publish_vitals(self, device_id: str, payload: Mapping[str, Any]) -> None:
        self.publish(vitals_topic(device_id, self.topic_prefix), payload)

    def publish_alert(self, device_id: str, payload: Mapping[str, Any]) -> None:
        self.publish(alerts_topic(device_id, self.topic_prefix), payload, qos=1)

    def __enter__(self) -> "TelemetryPublisher":
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class TelemetrySubscriber(ABC):
    """Subscribes to topic filters and dispatches to callbacks."""

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def subscribe(self, topic_filter: str, callback: MessageCallback, *, qos: int | None = None) -> None:
        """Register ``callback`` for messages matching ``topic_filter``."""

    @abstractmethod
    def close(self) -> None: ...

    def __enter__(self) -> "TelemetrySubscriber":
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
