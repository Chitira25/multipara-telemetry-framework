"""Runtime configuration loaded from environment variables / ``.env``.

No third-party dependency: a tiny ``.env`` parser is included so the package
runs out-of-the-box. Real environment variables override ``.env`` values.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}


def parse_dotenv(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` lines (supports comments and simple quoting)."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def _bool(value: str | None, default: bool = False) -> bool:
    return default if value in (None, "") else str(value).strip().lower() in _TRUE


def _opt(value: str | None) -> str | None:
    return value if value not in (None, "") else None


@dataclass(frozen=True)
class Settings:
    """Immutable application settings."""

    device_id: str = "SIM-MP-001"
    transport: str = "auto"  # auto | mqtt | loopback
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_qos: int = 1
    mqtt_topic_prefix: str = "devices"
    mqtt_connect_timeout_s: float = 2.0
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    mqtt_tls_enabled: bool = False
    mqtt_tls_ca_certs: str | None = None
    mqtt_tls_certfile: str | None = None
    mqtt_tls_keyfile: str | None = None
    mqtt_tls_insecure: bool = False
    http_ingest_url: str | None = None
    http_ingest_token: str | None = None
    seed: int = 42
    ecg_fs: int = 250
    ppg_fs: int = 100
    powerline_hz: float = 50.0
    log_level: str = "INFO"
    log_json: bool = False


def load_settings(env: Mapping[str, str] | None = None, dotenv_path: str | os.PathLike | None = ".env") -> Settings:
    """Build :class:`Settings` from ``.env`` (if present) overlaid by ``env``/``os.environ``."""
    merged: dict[str, str] = {}
    if dotenv_path and Path(dotenv_path).is_file():
        merged.update(parse_dotenv(Path(dotenv_path).read_text(encoding="utf-8")))
        logger.debug("Loaded settings from %s", dotenv_path)
    merged.update(os.environ if env is None else env)

    g = merged.get
    qos = int(g("MQTT_QOS") or 1)
    if qos not in (0, 1, 2):
        raise ValueError(f"MQTT_QOS must be 0, 1 or 2 (got {qos})")
    transport = (g("TRANSPORT_BACKEND") or "auto").lower()
    if transport not in {"auto", "mqtt", "loopback"}:
        raise ValueError(f"TRANSPORT_BACKEND must be auto|mqtt|loopback (got {transport!r})")

    return Settings(
        device_id=g("DEVICE_ID") or "SIM-MP-001",
        transport=transport,
        mqtt_host=g("MQTT_HOST") or "localhost",
        mqtt_port=int(g("MQTT_PORT") or 1883),
        mqtt_qos=qos,
        mqtt_topic_prefix=(g("MQTT_TOPIC_PREFIX") or "devices").strip("/"),
        mqtt_connect_timeout_s=float(g("MQTT_CONNECT_TIMEOUT_S") or 2.0),
        mqtt_username=_opt(g("MQTT_USERNAME")),
        mqtt_password=_opt(g("MQTT_PASSWORD")),
        mqtt_tls_enabled=_bool(g("MQTT_TLS_ENABLED")),
        mqtt_tls_ca_certs=_opt(g("MQTT_TLS_CA_CERTS")),
        mqtt_tls_certfile=_opt(g("MQTT_TLS_CERTFILE")),
        mqtt_tls_keyfile=_opt(g("MQTT_TLS_KEYFILE")),
        mqtt_tls_insecure=_bool(g("MQTT_TLS_INSECURE")),
        http_ingest_url=_opt(g("HTTP_INGEST_URL")),
        http_ingest_token=_opt(g("HTTP_INGEST_TOKEN")),
        seed=int(g("SIM_SEED") or 42),
        ecg_fs=int(g("SIM_ECG_FS") or 250),
        ppg_fs=int(g("SIM_PPG_FS") or 100),
        powerline_hz=float(g("POWERLINE_HZ") or 50.0),
        log_level=(g("LOG_LEVEL") or "INFO").upper(),
        log_json=_bool(g("LOG_JSON")),
    )
