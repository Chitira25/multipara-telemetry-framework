"""Digital filters for physiological signals (numpy/scipy).

* Zero-phase (``sosfiltfilt``) helpers for windowed analysis.
* :class:`StreamingFilter` for sample-by-sample / chunked real-time use.
"""

from __future__ import annotations

import numpy as np
from scipy import signal


def bandpass_sos(fs: float, low: float, high: float, order: int = 3) -> np.ndarray:
    nyq = fs / 2.0
    high = min(high, 0.95 * nyq)
    if not 0 < low < high:
        raise ValueError(f"Invalid band [{low}, {high}] Hz for fs={fs}")
    return signal.butter(order, [low / nyq, high / nyq], btype="bandpass", output="sos")


def notch_sos(fs: float, f0: float, q: float = 30.0) -> np.ndarray:
    if not 0 < f0 < fs / 2:
        raise ValueError(f"Notch frequency {f0} Hz must be below Nyquist ({fs / 2} Hz)")
    b, a = signal.iirnotch(f0, q, fs=fs)
    return signal.tf2sos(b, a)


def _apply(sos: np.ndarray, x: np.ndarray, zero_phase: bool) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    if zero_phase:
        try:
            return signal.sosfiltfilt(sos, x)
        except ValueError:  # signal shorter than the filter's padding requirement
            pass
    return signal.sosfilt(sos, x)


def bandpass(x: np.ndarray, fs: float, low: float, high: float, order: int = 3, zero_phase: bool = True) -> np.ndarray:
    return _apply(bandpass_sos(fs, low, high, order), x, zero_phase)


def notch(x: np.ndarray, fs: float, f0: float = 50.0, q: float = 30.0, zero_phase: bool = True) -> np.ndarray:
    return _apply(notch_sos(fs, f0, q), x, zero_phase)


def ecg_clean(x: np.ndarray, fs: float, powerline_hz: float | None = 50.0) -> np.ndarray:
    """Monitoring-bandwidth ECG conditioning: 0.5-40 Hz band-pass + mains notch."""
    y = np.asarray(x, dtype=float)
    if powerline_hz and powerline_hz < 0.95 * fs / 2:
        y = notch(y, fs, powerline_hz)
    return bandpass(y, fs, 0.5, 40.0, order=3)


class StreamingFilter:
    """Causal cascaded IIR filter that keeps state between chunks (real-time use)."""

    def __init__(self, sos: np.ndarray) -> None:
        self._sos = np.asarray(sos, dtype=float)
        self._zi: np.ndarray | None = None

    @classmethod
    def ecg(cls, fs: float, powerline_hz: float | None = 50.0) -> "StreamingFilter":
        sections = [bandpass_sos(fs, 0.5, 40.0, 3)]
        if powerline_hz and powerline_hz < 0.95 * fs / 2:
            sections.insert(0, notch_sos(fs, powerline_hz))
        return cls(np.vstack(sections))

    def process(self, chunk: np.ndarray) -> np.ndarray:
        x = np.asarray(chunk, dtype=float)
        if x.size == 0:
            return x
        if self._zi is None:
            self._zi = signal.sosfilt_zi(self._sos) * x[0]
        y, self._zi = signal.sosfilt(self._sos, x, zi=self._zi)
        return y

    def reset(self) -> None:
        self._zi = None
