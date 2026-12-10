"""MQTT transport (paho-mqtt >= 2.0).

Topic hierarchy::

    {prefix}/{device_id}/vitals    waveform + vitals frames   (QoS 0/1, high rate)
    {prefix}/{device_id}/alerts    alarm state changes        (QoS 1)
    {prefix}/{device_id}/images    image/diagnostic metadata

TLS is opt-in through :class:`MqttConfig`. For anything beyond a local demo use
TLS 1.2+, per-device client certificates and broker ACLs restricting each
device to its own ``devices/{id}/#`` subtree.

``paho`` is imported lazily so the rest of the framework works without it.
"""

from __future__ import annotations

import logging
import ssl
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .base import (
    DEFAULT_PREFIX,
    MessageCallback,
    TelemetryMessage,
    TelemetryPublisher,
    TelemetrySubscriber,
    TransportError,
    encode_payload,
    topic_matches,
)

logger = logging.getLogger(__name__)


def paho_available() -> bool:
    try:
        import paho.mqtt.client  # noqa: F401
    except ImportError:
        return False
    return True


@dataclass
class MqttConfig:
    host: str = "localhost"
    port: int = 1883
    qos: int = 1
    keepalive: int = 30
    client_id: str | None = None
    username: str | None = None
    password: str | None = None
    topic_prefix: str = DEFAULT_PREFIX
    connect_timeout_s: float = 3.0
    # TLS hooks
    tls_enabled: bool = False
    tls_ca_certs: str | None = None
    tls_certfile: str | None = None
    tls_keyfile: str | None = None
    tls_insecure: bool = False  # NEVER enable outside local experiments

    @classmethod
    def from_settings(cls, s: Any) -> "MqttConfig":
        return cls(
            host=s.mqtt_host,
            port=s.mqtt_port,
            qos=s.mqtt_qos,
            username=s.mqtt_username,
            password=s.mqtt_password,
            topic_prefix=s.mqtt_topic_prefix,
            connect_timeout_s=s.mqtt_connect_timeout_s,
            tls_enabled=s.mqtt_tls_enabled,
            tls_ca_certs=s.mqtt_tls_ca_certs,
            tls_certfile=s.mqtt_tls_certfile,
            tls_keyfile=s.mqtt_tls_keyfile,
            tls_insecure=s.mqtt_tls_insecure,
        )


class _MqttConnection:
    """Shared connect/disconnect logic for publisher and subscriber."""

    _role = "client"

    def __init__(self, config: MqttConfig) -> None:
        self.config = config
        self._client: Any = None
        self._connected = threading.Event()
        self._client_id = config.client_id or f"multipara-{self._role}-{uuid.uuid4().hex[:8]}"

    # -- hooks -----------------------------------------------------------
    def _on_connected(self) -> None:
        """Called (paho thread) after a successful (re)connect."""

    def _on_message(self, msg: TelemetryMessage) -> None:
        """Called for each incoming message."""

    # -- lifecycle -------------------------------------------------------
    def connect(self) -> None:
        try:
            import paho.mqtt.client as mqtt
        except ImportError as exc:
            raise TransportError("paho-mqtt is not installed (pip install paho-mqtt>=2.0)") from exc

        cfg = self.config
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self._client_id)
        if cfg.username:
            client.username_pw_set(cfg.username, cfg.password)
        if cfg.tls_enabled:
            client.tls_set(
                ca_certs=cfg.tls_ca_certs,
                certfile=cfg.tls_certfile,
                keyfile=cfg.tls_keyfile,
                cert_reqs=ssl.CERT_REQUIRED,
            )
            if cfg.tls_insecure:
                logger.warning("MQTT TLS hostname verification DISABLED (tls_insecure=True)")
                client.tls_insecure_set(True)

        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        self._client = client
        try:
            client.connect(cfg.host, cfg.port, cfg.keepalive)
        except OSError as exc:
            self._client = None
            raise TransportError(f"Cannot reach MQTT broker {cfg.host}:{cfg.port}: {exc}") from exc
        client.loop_start()
        if not self._connected.wait(cfg.connect_timeout_s):
            self.close()
            raise TransportError(f"MQTT connect to {cfg.host}:{cfg.port} timed out")
        logger.info("MQTT %s connected to %s:%d as %s", self._role, cfg.host, cfg.port, self._client_id)

    def close(self) -> None:
        client, self._client = self._client, None
        self._connected.clear()
        if client is not None:
            try:
                client.loop_stop()
                client.disconnect()
            except Exception:  # best-effort teardown
                logger.debug("Error during MQTT teardown", exc_info=True)

    # -- paho callbacks (API v2) ----------------------------------------
    def _handle_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        failed = getattr(reason_code, "is_failure", reason_code not in (0, None))
        if failed:
            logger.error("MQTT connection refused: %s", reason_code)
            return
        self._connected.set()
        self._on_connected()

    def _handle_disconnect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        self._connected.clear()
        logger.warning("MQTT disconnected (%s); paho will auto-reconnect", reason_code)

    def _handle_message(self, client: Any, userdata: Any, msg: Any) -> None:
        self._on_message(TelemetryMessage(topic=msg.topic, payload=bytes(msg.payload), qos=msg.qos))


class MqttPublisher(_MqttConnection, TelemetryPublisher):
    _role = "pub"

    def __init__(self, config: MqttConfig | None = None) -> None:
        super().__init__(config or MqttConfig())
        self.topic_prefix = self.config.topic_prefix

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any] | bytes | str,
        *,
        qos: int | None = None,
        retain: bool = False,
    ) -> None:
        if self._client is None:
            raise TransportError("MqttPublisher is not connected")
        use_qos = self.config.qos if qos is None else qos
        info = self._client.publish(topic, encode_payload(payload), qos=use_qos, retain=retain)
        if use_qos > 0:
            try:
                info.wait_for_publish(timeout=2.0)
            except (ValueError, RuntimeError) as exc:
                raise TransportError(f"MQTT publish to {topic} failed: {exc}") from exc


class MqttSubscriber(_MqttConnection, TelemetrySubscriber):
    _role = "sub"

    def __init__(self, config: MqttConfig | None = None) -> None:
        super().__init__(config or MqttConfig())
        self._subs: list[tuple[str, MessageCallback, int]] = []
        self._lock = threading.Lock()

    def subscribe(self, topic_filter: str, callback: MessageCallback, *, qos: int | None = None) -> None:
        use_qos = self.config.qos if qos is None else qos
        with self._lock:
            self._subs.append((topic_filter, callback, use_qos))
        if self._client is not None and self._connected.is_set():
            self._client.subscribe(topic_filter, use_qos)

    def _on_connected(self) -> None:  # (re)subscribe after every reconnect
        with self._lock:
            subs = list(self._subs)
        for topic_filter, _cb, qos in subs:
            self._client.subscribe(topic_filter, qos)

    def _on_message(self, msg: TelemetryMessage) -> None:
        with self._lock:
            targets = [cb for f, cb, _ in self._subs if topic_matches(f, msg.topic)]
        for cb in targets:
            try:
                cb(msg)
            except Exception:
                logger.exception("MQTT subscriber callback failed for %s", msg.topic)
