"""In-process loopback transport.

Lets the whole stack (simulator -> analytics -> dashboard) run with **no broker**.
Delivery is synchronous and in-order, which keeps demos and tests deterministic.
Semantics mirror MQTT closely enough for development: topic wildcards, per-
subscriber callbacks, optional retained messages.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any

from .base import (
    DEFAULT_PREFIX,
    MessageCallback,
    TelemetryMessage,
    TelemetryPublisher,
    TelemetrySubscriber,
    encode_payload,
    topic_matches,
)

logger = logging.getLogger(__name__)


class LoopbackBroker:
    """A minimal thread-safe in-memory message broker."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subs: dict[int, tuple[str, MessageCallback]] = {}
        self._retained: dict[str, TelemetryMessage] = {}
        self._next_token = 0
        self.published_count = 0

    def subscribe(self, topic_filter: str, callback: MessageCallback) -> int:
        with self._lock:
            token = self._next_token
            self._next_token += 1
            self._subs[token] = (topic_filter, callback)
            retained = [m for t, m in self._retained.items() if topic_matches(topic_filter, t)]
        for msg in retained:
            self._deliver(callback, msg)
        return token

    def unsubscribe(self, token: int) -> None:
        with self._lock:
            self._subs.pop(token, None)

    def publish(self, msg: TelemetryMessage, retain: bool = False) -> int:
        """Deliver to all matching subscribers; returns the number delivered."""
        with self._lock:
            self.published_count += 1
            if retain:
                self._retained[msg.topic] = msg
            targets = [cb for f, cb in self._subs.values() if topic_matches(f, msg.topic)]
        for cb in targets:
            self._deliver(cb, msg)
        return len(targets)

    @staticmethod
    def _deliver(cb: MessageCallback, msg: TelemetryMessage) -> None:
        try:
            cb(msg)
        except Exception:  # a faulty subscriber must never break the publisher
            logger.exception("Loopback subscriber raised while handling %s", msg.topic)


_default_broker: LoopbackBroker | None = None
_default_lock = threading.Lock()


def get_default_broker() -> LoopbackBroker:
    """Process-wide broker used when none is passed explicitly."""
    global _default_broker
    with _default_lock:
        if _default_broker is None:
            _default_broker = LoopbackBroker()
        return _default_broker


class LoopbackPublisher(TelemetryPublisher):
    def __init__(
        self,
        broker: LoopbackBroker | None = None,
        qos: int = 0,
        topic_prefix: str = DEFAULT_PREFIX,
    ) -> None:
        self._broker = broker or get_default_broker()
        self._qos = qos
        self.topic_prefix = topic_prefix
        self._open = False

    def connect(self) -> None:
        self._open = True

    def publish(
        self,
        topic: str,
        payload: Mapping[str, Any] | bytes | str,
        *,
        qos: int | None = None,
        retain: bool = False,
    ) -> None:
        if not self._open:
            self.connect()
        msg = TelemetryMessage(topic=topic, payload=encode_payload(payload), qos=self._qos if qos is None else qos)
        self._broker.publish(msg, retain=retain)

    def close(self) -> None:
        self._open = False


class LoopbackSubscriber(TelemetrySubscriber):
    def __init__(self, broker: LoopbackBroker | None = None) -> None:
        self._broker = broker or get_default_broker()
        self._tokens: list[int] = []

    def connect(self) -> None:  # nothing to open
        return None

    def subscribe(self, topic_filter: str, callback: MessageCallback, *, qos: int | None = None) -> None:
        self._tokens.append(self._broker.subscribe(topic_filter, callback))
        logger.debug("Loopback subscribed to %s", topic_filter)

    def close(self) -> None:
        for token in self._tokens:
            self._broker.unsubscribe(token)
        self._tokens.clear()
