"""Transport factory with automatic fallback to the in-process loopback broker."""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass

from ..config import Settings
from .base import TelemetryPublisher, TelemetrySubscriber, TransportError
from .loopback import LoopbackBroker, LoopbackPublisher, LoopbackSubscriber
from .mqtt import MqttConfig, MqttPublisher, MqttSubscriber, paho_available

logger = logging.getLogger(__name__)


@dataclass
class Transport:
    """A connected publisher/subscriber pair plus a description of the backend in use."""

    publisher: TelemetryPublisher
    subscriber: TelemetrySubscriber
    backend: str  # "mqtt" | "loopback"
    detail: str = ""

    def close(self) -> None:
        self.subscriber.close()
        self.publisher.close()


def probe_broker(host: str, port: int, timeout_s: float = 1.0) -> bool:
    """Cheap TCP reachability check (no paho required)."""
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def create_loopback_transport(settings: Settings, broker: LoopbackBroker | None = None) -> Transport:
    broker = broker or LoopbackBroker()
    pub = LoopbackPublisher(broker, qos=settings.mqtt_qos, topic_prefix=settings.mqtt_topic_prefix)
    sub = LoopbackSubscriber(broker)
    pub.connect()
    sub.connect()
    return Transport(pub, sub, "loopback", "in-process loopback broker")


def create_transport(settings: Settings, *, allow_fallback: bool = True) -> Transport:
    """Build a connected transport according to ``settings.transport``.

    ``loopback`` -> always in-memory. ``auto``/``mqtt`` -> try MQTT, then fall back to
    loopback (unless ``allow_fallback`` is False, in which case :class:`TransportError`
    is raised so production callers fail loudly).
    """
    if settings.transport == "loopback":
        return create_loopback_transport(settings)

    reason = ""
    if not paho_available():
        reason = "paho-mqtt not installed"
    elif not probe_broker(settings.mqtt_host, settings.mqtt_port, min(settings.mqtt_connect_timeout_s, 1.5)):
        reason = f"no broker reachable at {settings.mqtt_host}:{settings.mqtt_port}"
    else:
        cfg = MqttConfig.from_settings(settings)
        pub, sub = MqttPublisher(cfg), MqttSubscriber(cfg)
        try:
            pub.connect()
            sub.connect()
            return Transport(pub, sub, "mqtt", f"{cfg.host}:{cfg.port}")
        except TransportError as exc:
            pub.close()
            sub.close()
            reason = str(exc)

    if not allow_fallback:
        raise TransportError(f"MQTT unavailable: {reason}")
    log = logger.warning if settings.transport == "mqtt" else logger.info
    log("MQTT unavailable (%s); using in-memory loopback transport", reason)
    transport = create_loopback_transport(settings)
    transport.detail = f"loopback fallback ({reason})"
    return transport
