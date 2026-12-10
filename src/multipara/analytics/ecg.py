"""ECG R-peak detection and heart-rate estimation (Pan-Tompkins-inspired)."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import find_peaks

from .filters import bandpass, ecg_clean

MIN_RR_S = 0.25  # 240 bpm upper physiological bound for detection
MAX_RR_S = 2.0  # 30 bpm lower bound for a valid interval


@dataclass
class HeartRateEstimate:
    hr_bpm: float | None
    n_beats: int
    rr_s: np.ndarray = field(default_factory=lambda: np.empty(0))
    rr_cv: float | None = None  # coefficient of variation of RR (irregularity index)
    peaks: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=int))


def detect_r_peaks(ecg: np.ndarray, fs: float, powerline_hz: float | None = 50.0) -> np.ndarray:
    """Return sample indices of R-peaks.

    Steps: clean -> 5-15 Hz QRS emphasis -> squared & smoothed energy -> candidate
    peaks -> adaptive threshold from the *median* candidate height (robust to PVCs
    and single artefacts) -> refine each peak on the cleaned ECG.
    """
    x = np.asarray(ecg, dtype=float)
    if x.size < int(1.5 * fs):
        return np.empty(0, dtype=int)
    clean = ecg_clean(x, fs, powerline_hz)
    qrs = bandpass(clean, fs, 5.0, 15.0, order=2)
    energy = qrs**2
    w = max(1, int(0.04 * fs))
    smooth = np.convolve(energy, np.ones(w) / w, mode="same")
    if smooth.max() <= 0:
        return np.empty(0, dtype=int)

    cand, props = find_peaks(smooth, height=0.05 * smooth.max(), distance=int(MIN_RR_S * fs))
    if cand.size == 0:
        return np.empty(0, dtype=int)
    thr = 0.3 * float(np.median(props["peak_heights"]))
    cand = cand[props["peak_heights"] >= thr]

    half = max(1, int(0.06 * fs))
    refined: list[int] = []
    for c in cand:
        lo, hi = max(0, c - half), min(len(clean), c + half + 1)
        refined.append(lo + int(np.argmax(np.abs(clean[lo:hi]))))
    out = np.unique(np.asarray(refined, dtype=int))
    # enforce refractory period after refinement
    keep = [int(out[0])] if out.size else []
    for p in out[1:]:
        if p - keep[-1] >= int(MIN_RR_S * fs):
            keep.append(int(p))
    return np.asarray(keep, dtype=int)


def estimate_heart_rate(ecg: np.ndarray, fs: float, powerline_hz: float | None = 50.0) -> HeartRateEstimate:
    """Median-RR heart rate with an irregularity index; ``hr_bpm`` None if < 3 beats."""
    peaks = detect_r_peaks(ecg, fs, powerline_hz)
    if peaks.size < 3:
        return HeartRateEstimate(None, int(peaks.size), peaks=peaks)
    rr = np.diff(peaks) / fs
    valid = rr[(rr >= MIN_RR_S) & (rr <= MAX_RR_S)]
    if valid.size < 2:
        return HeartRateEstimate(None, int(peaks.size), rr, None, peaks)
    hr = 60.0 / float(np.median(valid))
    cv = float(np.std(valid) / np.mean(valid))
    return HeartRateEstimate(hr, int(peaks.size), valid, cv, peaks)
