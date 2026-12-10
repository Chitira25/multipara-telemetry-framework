"""Signal-quality indices (0 = unusable, 1 = excellent) for ECG and PPG.

These are simple, explainable heuristics suitable for a prototype:

* ECG: beat-template correlation x RR plausibility (flat-line -> 0).
* PPG: spectral concentration of power at the pulse fundamental + harmonics.
"""

from __future__ import annotations

import numpy as np
from scipy.signal import periodogram

from .filters import bandpass


def ecg_sqi(clean_ecg: np.ndarray, peaks: np.ndarray, fs: float) -> float:
    x = np.asarray(clean_ecg, float)
    if x.size == 0 or float(np.std(x)) < 0.02:
        return 0.0  # flat line / lead-off
    pre, post = int(0.25 * fs), int(0.40 * fs)
    beats = [x[p - pre : p + post] for p in peaks if p - pre >= 0 and p + post <= x.size]
    if len(beats) < 3:
        return 0.0
    mat = np.vstack(beats)
    template = np.median(mat, axis=0)
    if float(np.std(template)) < 1e-9:
        return 0.0
    corrs = [np.corrcoef(b, template)[0, 1] if np.std(b) > 1e-9 else 0.0 for b in mat]
    corr = float(np.mean(np.clip(np.nan_to_num(corrs), 0.0, 1.0)))
    rr = np.diff(peaks) / fs
    plausible = float(np.mean((rr >= 0.25) & (rr <= 2.0))) if rr.size else 0.0
    return float(np.clip(corr * plausible, 0.0, 1.0))


def ppg_sqi(ppg: np.ndarray, fs: float) -> float:
    x = np.asarray(ppg, float)
    if x.size < int(3 * fs):
        return 0.0
    ac = bandpass(x, fs, 0.3, 8.0, order=3)
    trim = int(0.5 * fs)
    ac = ac[trim:-trim] if ac.size > 4 * trim else ac
    if float(np.std(ac)) < 1e-6:
        return 0.0
    f, p = periodogram(ac - ac.mean(), fs=fs, window="hann")
    band = (f >= 0.3) & (f <= 8.0)
    total = float(p[band].sum())
    if total <= 0:
        return 0.0
    pulse_band = (f >= 0.5) & (f <= 3.5)  # 30-210 bpm
    f0 = float(f[pulse_band][np.argmax(p[pulse_band])])
    concentrated = 0.0
    for k in (1, 2, 3):
        concentrated += float(p[(np.abs(f - k * f0) <= 0.2) & band].sum())
    frac = concentrated / total
    return float(np.clip((frac - 0.3) / 0.5, 0.0, 1.0))
