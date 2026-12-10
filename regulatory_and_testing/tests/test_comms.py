"""Transport layer: topics, serialisation, loopback, MQTT (fake paho), fallback.  Verifies: SRS-COM-001..006."""

from __future__ import annotations

import json
import sys
import types
from dataclasses import replace

import numpy as np
import pytest

from multipara.comms import (
    HttpIngestPublisher,
    LoopbackBroker,
    LoopbackPublisher,
    LoopbackSubscriber,
    MqttConfig,
    MqttPublisher,
    MqttSubscriber,
    TransportError,
    WebSocketPublisher,
    alerts_topic,
    create_transport,
    decode_payload,
    encode_payload,
    topic_matches,
    vitals_topic,
)
from multipara.config import Settings, load_settings, parse_dotenv
from multipara.models import VitalsFrame


def test_topic_hierarchy():
    """SRS-COM-001: devices/{id}/vitals and /alerts."""
    assert vitals_topic("D1") == "devices/D1/vitals"
    assert alerts_topic("D1") == "devices/D1/alerts"
    assert vitals_topic("D1", "site/a") == "site/a/D1/vitals"


@pytest.mark.parametrize(
    "flt,topic,ok",
    [
        ("devices/+/vitals", "devices/D1/vitals", True),
        ("devices/+/vitals", "devices/D1/alerts", False),
        ("devices/#", "devices/D1/vitals", True),
        ("devices/D1/#", "devices/D2/vitals", False),
        ("#", "a/b/c", True),
        ("devices/D1", "devices/D1/vitals", False),
        ("devices/D1/vitals/x", "devices/D1/vitals", False),
    ],
)
def test_topic_matching(flt, topic, ok):
    """SRS-COM-001: MQTT wildcard semantics."""
    assert topic_matches(flt, topic) is ok


def test_vitals_frame_serialisation_roundtrip(make_frames):
    """SRS-COM-002: a full frame survives encode -> decode with no loss."""
    f = make_frames(3, events=[("tachycardia", 0, 5)])[-1]
    raw = encode_payload(f.to_dict())
    assert isinstance(raw, bytes) and b"\n" not in raw
    assert VitalsFrame.from_dict(decode_payload(raw)) == f


def test_encode_payload_variants():
    """SRS-COM-002: bytes/str pass through, numpy values and to_dict objects serialise."""
    assert encode_payload(b"x") == b"x" and encode_payload("y") == b"y"
    out = json.loads(encode_payload({"a": np.arange(3), "b": np.float64(1.5)}))
    assert out == {"a": [0, 1, 2], "b": 1.5}
    with pytest.raises(TypeError):
        encode_payload({"bad": object()})
    with pytest.raises(ValueError):
        decode_payload(b"[1,2,3]")
    with pytest.raises(json.JSONDecodeError):
        decode_payload(b"not json")


def test_loopback_pubsub_routing():
    """SRS-COM-003: in-memory broker routes by topic filter, in order, to all subscribers."""
    broker = LoopbackBroker()
    pub, sub = LoopbackPublisher(broker), LoopbackSubscriber(broker)
    got_v, got_all = [], []
    sub.subscribe("devices/D1/vitals", lambda m: got_v.append(m.json()["n"]))
    sub.subscribe("devices/+/+", lambda m: got_all.append(m.topic))
    for n in range(3):
        pub.publish("devices/D1/vitals", {"n": n})
    pub.publish_alert("D1", {"n": 99})
    pub.publish("other/topic", {"n": 5})
    assert got_v == [0, 1, 2]
    assert got_all == ["devices/D1/vitals"] * 3 + ["devices/D1/alerts"]


def test_loopback_retain_unsubscribe_and_fault_isolation(caplog):
    """SRS-COM-003: retained replay, unsubscribe on close, faulty subscriber doesn't hurt publisher."""
    broker = LoopbackBroker()
    pub = LoopbackPublisher(broker)
    pub.publish("t/x", {"v": 1}, retain=True)
    seen = []
    sub = LoopbackSubscriber(broker)
    sub.subscribe("t/#", lambda m: seen.append(m.json()["v"]))
    assert seen == [1]  # retained message delivered on subscribe

    def boom(_):
        raise RuntimeError("subscriber bug")

    sub.subscribe("t/#", boom)
    pub.publish("t/x", {"v": 2})  # must not raise
    assert seen == [1, 2]
    sub.close()
    pub.publish("t/x", {"v": 3})
    assert seen == [1, 2]


def test_publisher_context_manager():
    """SRS-COM-003: publishers support ``with`` and close idempotently."""
    with LoopbackPublisher(LoopbackBroker()) as pub:
        pub.publish("a/b", {"x": 1})
    pub.close()


# -------------------------------------------------------------- fake paho
class _FakeInfo:
    def wait_for_publish(self, timeout=None):
        return None


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, api_version=None, client_id=None):
        self.client_id, self.published, self.subscribed = client_id, [], []
        self.tls = None
        self.insecure = False
        self.auth = None
        self.on_connect = self.on_disconnect = self.on_message = None
        _FakeClient.instances.append(self)

    def username_pw_set(self, u, p):
        self.auth = (u, p)

    def tls_set(self, **kw):
        self.tls = kw

    def tls_insecure_set(self, v):
        self.insecure = v

    def connect(self, host, port, keepalive):
        self.addr = (host, port)

    def loop_start(self):
        self.on_connect(self, None, {}, 0, None)  # reason code 0 == success

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return _FakeInfo()

    def subscribe(self, topic, qos=0):
        self.subscribed.append((topic, qos))


@pytest.fixture
def fake_paho(monkeypatch):
    _FakeClient.instances.clear()
    mqtt_mod = types.ModuleType("paho.mqtt.client")
    mqtt_mod.Client = _FakeClient
    mqtt_mod.CallbackAPIVersion = types.SimpleNamespace(VERSION2=2)
    paho, paho_mqtt = types.ModuleType("paho"), types.ModuleType("paho.mqtt")
    paho.mqtt, paho_mqtt.client = paho_mqtt, mqtt_mod
    for name, mod in (("paho", paho), ("paho.mqtt", paho_mqtt), ("paho.mqtt.client", mqtt_mod)):
        monkeypatch.setitem(sys.modules, name, mod)
    return _FakeClient


def test_mqtt_publisher_serialisation_and_qos(fake_paho, make_frames):
    """SRS-COM-004: MQTT publisher sends JSON on the right topic with configured QoS."""
    pub = MqttPublisher(MqttConfig(host="broker.test", port=8883, qos=1, username="u", password="p"))
    pub.connect()
    client = fake_paho.instances[-1]
    assert client.addr == ("broker.test", 8883) and client.auth == ("u", "p")
    frame = make_frames(1)[0]
    pub.publish_vitals("D1", frame.to_dict())
    pub.publish_alert("D1", {"k": 1})
    pub.publish("devices/D1/vitals", {"k": 2}, qos=0, retain=True)
    (t1, p1, q1, r1), (t2, _, q2, _), (_, _, q3, r3) = client.published
    assert (t1, q1, r1) == ("devices/D1/vitals", 1, False) and t2 == "devices/D1/alerts" and q2 == 1
    assert VitalsFrame.from_json(p1) == frame
    assert q3 == 0 and r3 is True
    pub.close()
    with pytest.raises(TransportError):
        pub.publish("x/y", {})


def test_mqtt_tls_hooks(fake_paho):
    """SRS-COM-005: TLS options are passed through; insecure mode is explicit opt-in."""
    cfg = MqttConfig(tls_enabled=True, tls_ca_certs="ca.pem", tls_certfile="c.pem", tls_keyfile="k.pem")
    MqttPublisher(cfg).connect()
    c = fake_paho.instances[-1]
    assert c.tls["ca_certs"] == "ca.pem" and c.tls["certfile"] == "c.pem" and c.tls["keyfile"] == "k.pem"
    assert c.insecure is False
    MqttPublisher(replace(cfg, tls_insecure=True)).connect()
    assert fake_paho.instances[-1].insecure is True
    MqttPublisher(MqttConfig()).connect()
    assert fake_paho.instances[-1].tls is None


def test_mqtt_subscriber_dispatch_and_resubscribe(fake_paho):
    """SRS-COM-004: subscriber routes inbound messages and re-subscribes after reconnect."""
    sub = MqttSubscriber(MqttConfig(qos=1))
    got = []
    sub.subscribe("devices/+/alerts", lambda m: got.append((m.topic, m.json())))  # before connect
    sub.connect()
    client = fake_paho.instances[-1]
    assert client.subscribed == [("devices/+/alerts", 1)]
    msg = types.SimpleNamespace(topic="devices/D1/alerts", payload=b'{"a":1}', qos=1)
    client.on_message(client, None, msg)
    client.on_message(client, None, types.SimpleNamespace(topic="devices/D1/vitals", payload=b"{}", qos=0))
    assert got == [("devices/D1/alerts", {"a": 1})]
    client.on_connect(client, None, {}, 0, None)  # simulated reconnect
    assert client.subscribed.count(("devices/+/alerts", 1)) == 2


def test_mqtt_connect_failure_raises(fake_paho):
    """SRS-COM-004: unreachable broker -> TransportError (not a raw OSError)."""

    def refuse(self, host, port, keepalive):
        raise ConnectionRefusedError("nope")

    fake_paho.connect = refuse
    try:
        with pytest.raises(TransportError):
            MqttPublisher(MqttConfig()).connect()
    finally:
        del fake_paho.connect


def test_mqtt_without_paho_gives_clear_error(monkeypatch):
    """SRS-COM-006: missing dependency is reported clearly."""
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", None)
    with pytest.raises(TransportError, match="paho-mqtt"):
        MqttPublisher().connect()


def test_factory_falls_back_to_loopback(monkeypatch):
    """SRS-COM-006: with no reachable broker, the app still runs on loopback."""
    s = replace(load_settings({}, dotenv_path=None), transport="auto", mqtt_port=1, mqtt_connect_timeout_s=0.2)
    tr = create_transport(s)
    assert tr.backend == "loopback" and "loopback fallback" in tr.detail
    got = []
    tr.subscriber.subscribe("devices/D/vitals", lambda m: got.append(m.json()))
    tr.publisher.publish_vitals("D", {"ok": True})
    assert got == [{"ok": True}]
    with pytest.raises(TransportError):
        create_transport(s, allow_fallback=False)
    tr.close()


def test_factory_explicit_loopback():
    """SRS-COM-006: TRANSPORT_BACKEND=loopback never touches the network."""
    tr = create_transport(replace(load_settings({}, dotenv_path=None), transport="loopback"))
    assert tr.backend == "loopback"


def test_http_adapter_posts_envelope(monkeypatch):
    """SRS-COM-007: HTTP ingest adapter builds an authenticated JSON envelope."""
    captured = {}

    class Resp:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        captured.update(url=req.full_url, body=json.loads(req.data), auth=req.get_header("Authorization"), timeout=timeout)
        return Resp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    pub = HttpIngestPublisher("https://ingest.example/v1/telemetry", token="tok", timeout_s=2.0)
    pub.publish("devices/D1/vitals", {"hr": 70})
    assert captured["url"] == "https://ingest.example/v1/telemetry" and captured["auth"] == "Bearer tok"
    assert captured["body"] == {"topic": "devices/D1/vitals", "qos": 1, "payload": {"hr": 70}}
    with pytest.raises(ValueError):
        HttpIngestPublisher("ftp://x")


def test_websocket_stub_is_documented_not_implemented():
    """SRS-COM-007: stub adapters fail loudly rather than silently dropping data."""
    with pytest.raises(NotImplementedError):
        WebSocketPublisher("wss://x").connect()


def test_settings_loading(tmp_path):
    """SRS-COM-005: config from .env with env overrides and validation."""
    envfile = tmp_path / ".env"
    envfile.write_text("# c\nDEVICE_ID='X1'\nMQTT_PORT=1884\nMQTT_QOS=2\nMQTT_TLS_ENABLED=true\n")
    s = load_settings({"MQTT_PORT": "9999"}, dotenv_path=envfile)
    assert (s.device_id, s.mqtt_port, s.mqtt_qos, s.mqtt_tls_enabled) == ("X1", 9999, 2, True)
    assert isinstance(s, Settings) and s.transport == "auto"
    with pytest.raises(ValueError):
        load_settings({"MQTT_QOS": "3"}, dotenv_path=None)
    with pytest.raises(ValueError):
        load_settings({"TRANSPORT_BACKEND": "carrier-pigeon"}, dotenv_path=None)
    assert parse_dotenv("A=1\nbad line\nB = 'two'") == {"A": "1", "B": "two"}


def test_env_example_matches_settings_defaults():
    """SRS-COM-005: shipped .env.example parses and yields valid defaults."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / ".env.example").read_text()
    s = load_settings(parse_dotenv(text), dotenv_path=None)
    assert s.device_id == "SIM-MP-001" and s.mqtt_port == 1883 and s.ecg_fs == 250
