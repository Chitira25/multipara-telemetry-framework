"""Simulated multiparameter monitor: produces :class:`~multipara.models.VitalsFrame`.

Deterministic for a given ``seed`` (``numpy.random.Generator`` is the only RNG).
Events (tachycardia, SpO2 drop, motion, lead-off, ...) can be scheduled in
advance or injected on the fly (e.g. from the dashboard).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from ..models import VitalsFrame
from .ecg import BeatScheduler, add_baseline_wander, add_powerline, render_ecg
from .imaging import SyntheticImageSource
from .ppg import IR_DC, RED_DC, render_ppg

logger = logging.getLogger(__name__)


class EventType(str, Enum):
    TACHYCARDIA = "tachycardia"
    BRADYCARDIA = "bradycardia"
    SPO2_DROP = "spo2_drop"
    MOTION = "motion"
    LEAD_OFF = "lead_off"
    PROBE_OFF = "probe_off"
    PVC_BURST = "pvc_burst"
    FEVER = "fever"

    @classmethod
    def parse(cls, name: str) -> "EventType":
        try:
            return cls(name.strip().lower())
        except ValueError as exc:
            valid = ", ".join(e.value for e in cls)
            raise ValueError(f"Unknown event {name!r}. Valid events: {valid}") from exc


@dataclass(frozen=True)
class ScheduledEvent:
    type: EventType
    start_s: float
    duration_s: float

    def active_at(self, t: float) -> bool:
        return self.start_s <= t < self.start_s + self.duration_s


@dataclass
class SimulatorConfig:
    device_id: str = "SIM-MP-001"
    seed: int = 42
    ecg_fs: int = 250
    ppg_fs: int = 100
    frame_s: float = 1.0
    base_hr: float = 72.0
    base_spo2: float = 98.0
    base_temp_core: float = 36.8
    base_temp_skin: float = 34.2
    hrv: float = 0.03
    baseline_wander: bool = True
    powerline: bool = True
    powerline_hz: float = 50.0
    noise_std_mv: float = 0.01
    pvc_rate: float = 0.0  # probability that a beat is a PVC
    nibp_interval_s: float = 60.0
    nibp_sys: float = 118.0
    nibp_dia: float = 76.0
    include_images: bool = False
    image_interval_s: float = 30.0
    image_pixels: bool = False

    def __post_init__(self) -> None:
        for name, fs in (("ecg_fs", self.ecg_fs), ("ppg_fs", self.ppg_fs)):
            if fs <= 0 or abs(self.frame_s * fs - round(self.frame_s * fs)) > 1e-9:
                raise ValueError(f"frame_s * {name} must be a positive integer number of samples")
        if self.ecg_fs < 100:
            raise ValueError("ecg_fs must be >= 100 Hz for diagnostic-bandwidth ECG")


# target values while an event is active
_TACHY_HR = 160.0
_BRADY_HR = 36.0
_DROP_SPO2 = 82.0
_FEVER_DELTA = 2.6
_PVC_BURST_PROB = 0.4


@dataclass
class _State:
    t: float = 0.0
    seq: int = 0
    ecg_n: int = 0
    ppg_n: int = 0
    hr: float = 72.0
    spo2: float = 98.0
    temp_delta: float = 0.0
    next_nibp: float = 5.0
    next_image: float = 10.0
    manual_nibp: bool = False


@dataclass
class PatientSimulator:
    """Generates a continuous stream of synthetic multipara frames."""

    config: SimulatorConfig = field(default_factory=SimulatorConfig)

    def __post_init__(self) -> None:
        c = self.config
        self._rng = np.random.default_rng(c.seed)
        self._beats = BeatScheduler(self._rng, hrv=c.hrv)
        self._st = _State(hr=c.base_hr, spo2=c.base_spo2)
        self._events: list[ScheduledEvent] = []
        self._phase = float(self._rng.uniform(0, 2 * np.pi))
        self._images = SyntheticImageSource(seed=c.seed) if c.include_images else None

    # ------------------------------------------------------------------ events
    @property
    def time_s(self) -> float:
        return self._st.t

    def schedule(self, event: EventType | str, start_s: float, duration_s: float) -> ScheduledEvent:
        ev = ScheduledEvent(EventType.parse(event) if isinstance(event, str) else event, start_s, duration_s)
        self._events.append(ev)
        logger.info("Scheduled %s at t=%.1fs for %.1fs", ev.type.value, start_s, duration_s)
        return ev

    def inject(self, event: EventType | str, duration_s: float = 30.0) -> ScheduledEvent:
        """Start an event immediately (at the next frame boundary)."""
        return self.schedule(event, self._st.t, duration_s)

    def clear_events(self) -> None:
        self._events.clear()

    def trigger_nibp(self) -> None:
        """Request an immediate NIBP measurement (cuff cycle) in the next frame."""
        self._st.manual_nibp = True

    def active_events(self, t: float | None = None) -> set[EventType]:
        t = self._st.t if t is None else t
        return {e.type for e in self._events if e.active_at(t)}

    # ------------------------------------------------------------------ frames
    def next_frame(self) -> VitalsFrame:
        c, st = self.config, self._st
        t0, dur = st.t, c.frame_s
        active = self.active_events(t0)

        self._update_physiology(active, dur)
        n_e, n_p = int(round(dur * c.ecg_fs)), int(round(dur * c.ppg_fs))
        te = (st.ecg_n + np.arange(n_e)) / c.ecg_fs
        tp = (st.ppg_n + np.arange(n_p)) / c.ppg_fs

        pvc_prob = c.pvc_rate
        if EventType.PVC_BURST in active:
            pvc_prob = max(pvc_prob, _PVC_BURST_PROB)
        self._beats.extend_to(t0 + dur + 1.5, st.hr, pvc_prob)

        beats = self._beats.window(t0, t0 + dur, margin=1.3)
        ecg = render_ecg(te, beats)
        if c.baseline_wander:
            ecg += add_baseline_wander(te, self._phase)
        if c.powerline:
            ecg += add_powerline(te, c.powerline_hz)
        ecg += self._rng.normal(0.0, c.noise_std_mv, n_e)

        spo2_true = st.spo2
        ir, red = render_ppg(tp, beats, spo2_true)
        ir += self._rng.normal(0.0, 0.0005, n_p)
        red += self._rng.normal(0.0, 0.0005, n_p)

        flags = {
            "lead_off": EventType.LEAD_OFF in active,
            "probe_off": EventType.PROBE_OFF in active,
            "motion": EventType.MOTION in active,
            "pvc": any(t0 - 0.5 <= b.t < t0 + dur and b.pvc for b in beats),
        }
        if flags["motion"]:
            ecg += self._motion(te, amp=0.9)
            ir += self._motion(tp, amp=0.04)
            red += self._motion(tp, amp=0.04) * 0.9
        if flags["lead_off"]:
            ecg = 0.002 * self._rng.standard_normal(n_e) + 0.003 * np.sin(2 * np.pi * c.powerline_hz * te)
        if flags["probe_off"]:
            ir = 0.02 + 0.0002 * self._rng.standard_normal(n_p)
            red = 0.02 + 0.0002 * self._rng.standard_normal(n_p)

        hr_rep = None if flags["lead_off"] else round(float(st.hr + self._rng.normal(0, 0.4)), 1)
        spo2_rep = None if flags["probe_off"] else round(float(np.clip(spo2_true + self._rng.normal(0, 0.3), 50, 100)), 1)
        pr_rep = None if flags["probe_off"] else round(float(st.hr + self._rng.normal(0, 0.5)), 1)

        frame = VitalsFrame(
            device_id=c.device_id,
            seq=st.seq,
            t_start=round(t0, 6),
            duration_s=dur,
            ecg_fs=c.ecg_fs,
            ecg=np.round(ecg, 4).tolist(),
            ppg_fs=c.ppg_fs,
            ppg_ir=np.round(ir, 5).tolist(),
            ppg_red=np.round(red, 5).tolist(),
            hr_bpm=hr_rep,
            spo2_pct=spo2_rep,
            pulse_rate_bpm=pr_rep,
            nibp=self._maybe_nibp(t0, dur),
            temp_core_c=round(self._temp(c.base_temp_core, 0.05, t0) + st.temp_delta, 2),
            temp_skin_c=round(self._temp(c.base_temp_skin, 0.12, t0) + 0.4 * st.temp_delta, 2),
            flags=flags,
            image=self._maybe_image(t0, dur),
        )

        st.t = t0 + dur
        st.seq += 1
        st.ecg_n += n_e
        st.ppg_n += n_p
        self._beats.prune(st.t - 2.0)
        return frame

    # ----------------------------------------------------------------- helpers
    def _update_physiology(self, active: set[EventType], dt: float) -> None:
        c, st = self.config, self._st
        hr_target = c.base_hr
        if EventType.TACHYCARDIA in active:
            hr_target = _TACHY_HR
        elif EventType.BRADYCARDIA in active:
            hr_target = _BRADY_HR
        st.hr += (hr_target - st.hr) * (1 - np.exp(-dt / 3.0))

        spo2_target = _DROP_SPO2 if EventType.SPO2_DROP in active else c.base_spo2
        st.spo2 += (spo2_target - st.spo2) * (1 - np.exp(-dt / 3.0)) + self._rng.normal(0, 0.05)
        st.spo2 = float(np.clip(st.spo2, 50.0, 100.0))

        temp_target = _FEVER_DELTA if EventType.FEVER in active else 0.0
        st.temp_delta += (temp_target - st.temp_delta) * (1 - np.exp(-dt / 20.0))

    def _motion(self, times: np.ndarray, amp: float) -> np.ndarray:
        freqs = self._rng.uniform(1.0, 9.0, 5)
        phases = self._rng.uniform(0, 2 * np.pi, 5)
        sig = sum(np.sin(2 * np.pi * f * times + p) for f, p in zip(freqs, phases))
        return amp * (sig / 2.5 + 0.4 * self._rng.standard_normal(len(times)))

    def _temp(self, base: float, drift: float, t: float) -> float:
        return base + drift * np.sin(2 * np.pi * t / 600.0) + float(self._rng.normal(0, 0.01))

    def _maybe_nibp(self, t0: float, dur: float) -> dict[str, float] | None:
        c, st = self.config, self._st
        if not (st.manual_nibp or st.next_nibp < t0 + dur):
            return None
        if not st.manual_nibp:
            st.next_nibp += c.nibp_interval_s
        st.manual_nibp = False
        bump = 0.12 * (st.hr - c.base_hr)
        sys_ = c.nibp_sys + bump + float(self._rng.normal(0, 3.0))
        dia = c.nibp_dia + 0.4 * bump + float(self._rng.normal(0, 2.0))
        mean = dia + (sys_ - dia) / 3.0
        return {"sys": round(sys_), "dia": round(dia), "map": round(mean), "t": round(t0 + dur, 3)}

    def _maybe_image(self, t0: float, dur: float):
        if self._images is None or self._st.next_image >= t0 + dur:
            return None
        self._st.next_image += self.config.image_interval_s
        return self._images.next_payload(self.config.device_id, t0 + dur, self.config.image_pixels)


__all__ = ["EventType", "PatientSimulator", "ScheduledEvent", "SimulatorConfig", "IR_DC", "RED_DC"]
