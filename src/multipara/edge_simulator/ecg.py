"""Synthetic lead-II-style ECG: beat scheduling and waveform rendering.

The ECG is a sum of Gaussian waves (P, Q, R, S, T) placed around each R-peak.
A :class:`BeatScheduler` owns the beat timeline so the PPG can share it.
All amplitudes are in millivolts (R wave ~1 mV).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# (offset_s relative to R, width_s (sigma), amplitude_mV)
_NORMAL_WAVES = {
    "P": (-0.18, 0.025, 0.15),
    "Q": (-0.030, 0.010, -0.12),
    "R": (0.000, 0.012, 1.00),
    "S": (0.030, 0.012, -0.22),
    "T": (0.250, 0.050, 0.30),
}
# Premature ventricular contraction: wide, tall, no P wave, discordant T.
_PVC_WAVES = {
    "R": (0.000, 0.040, 1.40),
    "S": (0.090, 0.050, -0.45),
    "T": (0.300, 0.080, -0.40),
}


@dataclass
class Beat:
    """A single scheduled heartbeat."""

    t: float  # R-peak time (s)
    rr: float  # preceding RR interval used for rate-dependent scaling
    pvc: bool = False


class BeatScheduler:
    """Generates R-peak times with HRV and optional PVCs, lazily and continuously."""

    def __init__(self, rng: np.random.Generator, hrv: float = 0.03) -> None:
        self._rng = rng
        self._hrv = hrv
        self._last_r = 0.0
        self._pending_gap: float | None = None
        self.beats: list[Beat] = []

    def extend_to(self, t_until: float, hr_bpm: float, pvc_prob: float = 0.0) -> None:
        """Schedule beats until ``t_until`` using the current heart rate."""
        while self._last_r < t_until:
            hr = float(np.clip(hr_bpm, 25.0, 220.0))
            rr = 60.0 / hr * (1.0 + self._hrv * float(self._rng.standard_normal()))
            rr = float(np.clip(rr, 0.25, 2.5))
            is_pvc = pvc_prob > 0 and self._pending_gap is None and self._rng.random() < pvc_prob
            if is_pvc:
                t = self._last_r + 0.65 * rr  # premature
                self._pending_gap = 1.35 * rr  # compensatory pause
            else:
                t = self._last_r + (self._pending_gap if self._pending_gap else rr)
                self._pending_gap = None
            self.beats.append(Beat(t=t, rr=rr, pvc=is_pvc))
            self._last_r = t

    def prune(self, before_t: float) -> None:
        """Drop beats that can no longer influence rendered samples."""
        self.beats = [b for b in self.beats if b.t >= before_t]

    def window(self, t0: float, t1: float, margin: float = 1.0) -> list[Beat]:
        return [b for b in self.beats if t0 - margin <= b.t <= t1 + margin]


def render_ecg(times: np.ndarray, beats: list[Beat]) -> np.ndarray:
    """Render clean ECG (mV) at sample ``times`` from scheduled ``beats``."""
    x = np.zeros_like(times, dtype=float)
    for b in beats:
        d = times - b.t
        mask = np.abs(d) < 0.8
        if not mask.any():
            continue
        dm = d[mask]
        waves = _PVC_WAVES if b.pvc else _NORMAL_WAVES
        # Rate-dependent timing: P and T move closer to the QRS at high HR.
        scale = float(np.clip(np.sqrt(b.rr / 0.83), 0.6, 1.2))
        acc = np.zeros_like(dm)
        for name, (off, sig, amp) in waves.items():
            if name in ("P", "T") and not b.pvc:
                off = off * scale
            acc += amp * np.exp(-0.5 * ((dm - off) / sig) ** 2)
        x[mask] += acc
    return x


def add_baseline_wander(times: np.ndarray, phase: float = 0.0) -> np.ndarray:
    """Respiration/motion-like baseline drift (~0.12 and 0.3 Hz), mV."""
    return 0.15 * np.sin(2 * np.pi * 0.30 * times + phase) + 0.08 * np.sin(
        2 * np.pi * 0.12 * times + 1.3 * phase
    )


def add_powerline(times: np.ndarray, hz: float = 50.0, amp_mv: float = 0.05) -> np.ndarray:
    """Mains interference."""
    return amp_mv * np.sin(2 * np.pi * hz * times)
