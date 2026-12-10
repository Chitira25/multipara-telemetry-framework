"""SpO2 (ratio-of-ratios) and pulse-rate estimation from red/IR PPG."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import find_peaks

from .filters import bandpass

# Textbook empirical linear calibration. Real devices use per-sensor calibration curves.
CAL_A = 110.0
CAL_B = 25.0


@dataclass
class SpO2Estimate:
    spo2_pct: float | None
    ratio: float | None
    perfusion_index_pct: float | None
    dc_ir: float
    valid: bool


def _ac_rms(x: np.ndarray, fs: float) -> tuple[float, float, np.ndarray]:
    ac = bandpass(x, fs, 0.5, 5.0, order=3)
    trim = int(0.5 * fs)  # discard filter edge transients
    core = ac[trim:-trim] if ac.size > 4 * trim else ac
    return float(np.sqrt(np.mean(core**2))), float(np.mean(x)), core


def estimate_spo2(red: np.ndarray, ir: np.ndarray, fs: float) -> SpO2Estimate:
    """Compute SpO2 from one analysis window of red and IR channels."""
    red, ir = np.asarray(red, float), np.asarray(ir, float)
    if red.size != ir.size or red.size < int(3 * fs):
        return SpO2Estimate(None, None, None, float(np.mean(ir)) if ir.size else 0.0, False)
    ac_r, dc_r, _ = _ac_rms(red, fs)
    ac_i, dc_i, core_i = _ac_rms(ir, fs)
    if dc_r <= 1e-6 or dc_i <= 1e-6 or ac_i <= 1e-9:
        return SpO2Estimate(None, None, None, dc_i, False)
    ratio = (ac_r / dc_r) / (ac_i / dc_i)
    spo2 = float(np.clip(CAL_A - CAL_B * ratio, 50.0, 100.0))
    pi = 100.0 * float(np.ptp(core_i)) / dc_i
    return SpO2Estimate(spo2, float(ratio), pi, dc_i, True)


def estimate_pulse_rate(ppg: np.ndarray, fs: float) -> float | None:
    """Pulse rate (bpm) from systolic peak intervals of a PPG window."""
    x = np.asarray(ppg, float)
    if x.size < int(3 * fs):
        return None
    ac = bandpass(x, fs, 0.5, 5.0, order=3)
    sd = float(np.std(ac))
    if sd <= 1e-9:
        return None
    peaks, _ = find_peaks(ac, distance=int(0.3 * fs), prominence=0.5 * sd)
    if peaks.size < 3:
        return None
    rr = np.diff(peaks) / fs
    rr = rr[(rr > 0.25) & (rr < 2.0)]
    if rr.size < 2:
        return None
    return 60.0 / float(np.median(rr))
