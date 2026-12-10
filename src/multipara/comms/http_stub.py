"""Device-to-cloud ingestion adapters (HTTP implemented, WebSocket/gRPC stubs).

Production architecture sketch::

    [bedside device] --MQTT/TLS--> [broker] --bridge--> [ingest service] --> [store/analytics]
    [bedside device] --HTTPS POST-> [ingest service]                                  (this adapter)
    [bedside device] --gRPC stream-> [ingest service]                                 (stub below)

``HttpIngestPublisher`` is intentionally dependency-free (stdlib ``urllib``) so
it also works on constrained gateways. It POSTs one JSON envelope per message::

    POST {url}
    Authorization: Bearer <token>
    {"topic": "devices/ID/vitals", "qos": 1, "payload": {...}}

For real deployments add: mutual TLS, request signing / idempotency keys
(``seq`` + ``device_id``), an on-disk retry queue for connectivity loss, and
back-pressure handling. None of that is implemented in this prototype.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

from .base import DEFAULT_PREFIX, TelemetryPublisher, TransportError, decode_payload, encode_payload

logger = logging.getLogger(__name__)


class HttpIngestPublisher(TelemetryPublisher):
    """POST telemetry to an HTTPS ingestion endpoint."""

    def __init__(
        self,
        url: str,
        token: str | None = None,
        timeout_s: float = 3.0,
        topic_prefix: str = DEFAULT_PREFIX,
    ) -> None:
        if not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        self.url = url
        self.token = token
        self.timeout_s = timeout_s
        self.topic_prefix = topic_prefix
        self._open = False

    def connect(self) -> None:
        self._open = True  # connectionless; kept for interface symmetry

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any] | bytes | str,
        *,
        qos: int | None = None,
        retain: bool = False,
    ) -> None:
        body = json.dumps(
            {"topic": topic, "qos": 1 if qos is None else qos, "payload": decode_payload(encode_payload(payload))}
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310 (scheme checked)
                if resp.status >= 300:
                    raise TransportError(f"Ingest endpoint returned HTTP {resp.status}")
        except (urllib.error.URLError, TimeoutError) as exc:
            raise TransportError(f"HTTP ingest to {self.url} failed: {exc}") from exc

    def close(self) -> None:
        self._open = False


class WebSocketPublisher(TelemetryPublisher):
    """STUB: stream telemetry over a persistent WebSocket.

    Plug-in recipe (``websockets`` or ``websocket-client``)::

        connect():  open wss://ingest.example/ws?device=ID with a bearer token
        publish():  send_text(json.dumps({"topic": topic, "payload": payload}))
        close():    send a close frame, join the reader thread

    Prefer WebSocket when a browser/UI client must receive the same stream.
    """

    def __init__(self, url: str, token: str | None = None, topic_prefix: str = DEFAULT_PREFIX) -> None:
        self.url, self.token, self.topic_prefix = url, token, topic_prefix

    def connect(self) -> None:
        raise NotImplementedError("WebSocketPublisher is a documented stub; see class docstring")

    def publish(self, topic, payload, *, qos=None, retain=False) -> None:  # type: ignore[override]
        raise NotImplementedError

    def close(self) -> None:
        return None


class GrpcIngestPublisher(TelemetryPublisher):
    """STUB: gRPC client-streaming ingestion.

    Suggested contract (``ingest.proto``)::

        service Ingest {
          rpc StreamVitals (stream VitalsFrame) returns (Ack);
          rpc PublishAlert (Alert) returns (Ack);
        }
        message VitalsFrame {
          string device_id = 1;  uint64 seq = 2;  double t_start = 3;
          repeated float ecg = 4; repeated float ppg_ir = 5; ...
        }

    Generate stubs with ``grpcio-tools`` and implement ``publish`` by writing to
    the open stream (use ``seq`` for at-least-once de-duplication server side).
    """

    def __init__(self, target: str, topic_prefix: str = DEFAULT_PREFIX) -> None:
        self.target, self.topic_prefix = target, topic_prefix

    def connect(self) -> None:
        raise NotImplementedError("GrpcIngestPublisher is a documented stub; see class docstring")

    def publish(self, topic, payload, *, qos=None, retain=False) -> None:  # type: ignore[override]
        raise NotImplementedError

    def close(self) -> None:
        return None
