"""Shared, JSON-serialisable data models used across every layer.

These dataclasses are the *contract* between layers (edge -> transport ->
analytics -> UI). Keep them free of behaviour that depends on other packages.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from enum import IntEnum
from typing import Any, Optional

WATERMARK = "SIMULATED / NON-CLINICAL PROTOTYPE"
DISCLAIMER = (
    "SIMULATED / NON-CLINICAL PROTOTYPE. All data are synthetic. This software is not a "
    "cleared or certified medical device and must not be used for diagnosis, monitoring "
    "or treatment of real patients."
)

VITALS_SCHEMA = "multipara.vitals.v1"


class Severity(IntEnum):
    """Alarm priority, loosely modelled on IEC 60601-1-8 priority levels."""

    NONE = 0
    ADVISORY = 1  # low priority
    WARNING = 2  # medium priority
    CRITICAL = 3  # high priority

    @property
    def label(self) -> str:
        return self.name.capitalize()

    @classmethod
    def from_name(cls, name: str) -> "Severity":
        return cls[str(name).upper()]


@dataclass
class VitalsFrame:
    """One fixed-duration chunk of device output (default 1 s).

    ``hr_bpm``/``spo2_pct``/``pulse_rate_bpm`` are the *device-reported* (simulated)
    values. The analytics layer re-derives equivalents from the raw waveforms.
    """

    device_id: str
    seq: int
    t_start: float
    duration_s: float
    ecg_fs: int
    ecg: list[float]
    ppg_fs: int
    ppg_ir: list[float]
    ppg_red: list[float]
    hr_bpm: Optional[float] = None
    spo2_pct: Optional[float] = None
    pulse_rate_bpm: Optional[float] = None
    nibp: Optional[dict[str, float]] = None  # {"sys","dia","map","t"} when a cuff cycle finished
    temp_core_c: Optional[float] = None
    temp_skin_c: Optional[float] = None
    flags: dict[str, bool] = field(default_factory=dict)  # lead_off, probe_off, motion, pvc
    image: Optional[dict[str, Any]] = None
    schema: str = VITALS_SCHEMA
    simulated: bool = True

    @property
    def t_end(self) -> float:
        return self.t_start + self.duration_s

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VitalsFrame":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    @classmethod
    def from_json(cls, text: str | bytes) -> "VitalsFrame":
        return cls.from_dict(json.loads(text))


@dataclass
class PhysioMetrics:
    """Per-frame metrics derived by the analytics pipeline (None = not available)."""

    t: float
    hr_bpm: Optional[float] = None
    ecg_sqi: float = 0.0
    rr_cv: Optional[float] = None
    spo2_pct: Optional[float] = None
    pulse_rate_bpm: Optional[float] = None
    ppg_sqi: float = 0.0
    perfusion_index_pct: Optional[float] = None
    lead_off: bool = False
    probe_off: bool = False
    warming_up: bool = True
    ecg_ready: bool = False  # enough ECG history for HR/SQI
    ppg_ready: bool = False
    temp_core_c: Optional[float] = None
    temp_skin_c: Optional[float] = None
    nibp_sys: Optional[float] = None
    nibp_dia: Optional[float] = None
    nibp_map: Optional[float] = None
    device_hr_bpm: Optional[float] = None  # simulator-reported, for cross-checks
    device_spo2_pct: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Alarm:
    """A raised alarm. Mutable: ack/clear/escalation update it in place."""

    alarm_id: int
    code: str
    severity: Severity
    message: str
    raised_at: float
    condition_since: float
    technical: bool = False
    value: Optional[float] = None
    acknowledged: bool = False
    acknowledged_at: Optional[float] = None
    cleared_at: Optional[float] = None
    peak_severity: Severity = Severity.NONE

    @property
    def active(self) -> bool:
        return self.cleared_at is None

    @property
    def onset_latency_s(self) -> float:
        """Time between the condition first being seen and the alarm being raised."""
        return self.raised_at - self.condition_since

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.name
        d["peak_severity"] = self.peak_severity.name
        d["active"] = self.active
        d["onset_latency_s"] = self.onset_latency_s
        return d


@dataclass
class AlarmEvent:
    """State-change notification: raised | escalated | deescalated | cleared | acknowledged."""

    kind: str
    t: float
    alarm: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
