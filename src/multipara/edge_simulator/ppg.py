"""Synthetic dual-wavelength PPG (red / infrared) with SpO2-consistent amplitudes.

SpO2 is encoded through the classic "ratio of ratios":

    R = (AC_red / DC_red) / (AC_ir / DC_ir),    SpO2 ~= 110 - 25 * R

so ``R = (110 - SpO2) / 25`` is used to size the red channel's pulsatile part.
The analytics layer inverts the same (empirical, textbook) relation. A real
device uses a calibration curve derived from clinical desaturation studies.
"""

from __future__ import annotations

import numpy as np

from .ecg import Beat

IR_DC = 1.00
RED_DC = 0.90
PULSE_ARRIVAL_DELAY_S = 0.0  # pulse shape below already includes transit delay


def pulse_shape(d: np.ndarray) -> np.ndarray:
    """Single pulse (systolic peak + dicrotic wave), ``d`` = seconds since R-peak."""
    sys_peak = np.exp(-0.5 * ((d - 0.25) / 0.07) ** 2)
    dicrotic = 0.35 * np.exp(-0.5 * ((d - 0.50) / 0.10) ** 2)
    return sys_peak + dicrotic


def ratio_from_spo2(spo2: float) -> float:
    return float(np.clip((110.0 - spo2) / 25.0, 0.2, 2.5))


def render_pulse(times: np.ndarray, beats: list[Beat]) -> np.ndarray:
    """Normalised pulsatile component (peak ~1) summed over beats."""
    p = np.zeros_like(times, dtype=float)
    for b in beats:
        d = times - b.t
        mask = (d > -0.05) & (d < 1.2)
        if not mask.any():
            continue
        amp = 0.6 if b.pvc else 1.0  # PVC -> reduced stroke volume
        p[mask] += amp * pulse_shape(d[mask])
    return p


def render_ppg(
    times: np.ndarray,
    beats: list[Beat],
    spo2: float,
    perfusion: float = 0.02,
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(ir, red)`` raw channels (arbitrary units, DC ~1)."""
    pulse = render_pulse(times, beats)
    resp = 1.0 + 0.003 * np.sin(2 * np.pi * 0.25 * times)  # multiplicative respiratory mod.
    r = ratio_from_spo2(spo2)
    ir = IR_DC * resp + IR_DC * perfusion * pulse
    red = RED_DC * resp + RED_DC * perfusion * r * pulse
    return ir, red
