"""Pluggable diagnostic / AI inference hook.

Subclass :class:`DiagnosticAnalyzer` and register it with the pipeline. The
bundled analyzers are **explainable placeholders**, not diagnostic algorithms.

Integration recipes
-------------------
PyTorch / TensorFlow rhythm classifier::

    class TorchRhythmAnalyzer(DiagnosticAnalyzer):
        name = "torch-rhythm-v0"
        def __init__(self, path):
            self.model = torch.jit.load(path).eval()
        def analyze(self, window):
            x = torch.from_numpy(resample(window.ecg_clean, window.ecg_fs, 250)).float()[None, None]
            with torch.no_grad():
                probs = self.model(x).softmax(-1)[0]
            return DiagnosticResult(self.name, LABELS[int(probs.argmax())], float(probs.max()), {...})

OpenCV / NumPy imaging QA::

    img = cv2.imdecode(np.frombuffer(base64.b64decode(payload["pixels_b64"]), np.uint8), 0)
    -> compute blur/exposure/SNR and return a DiagnosticResult (see ImageQualityAnalyzer).

Regulatory note: any ML component affecting clinical decisions needs its own lifecycle
(data governance, validation, change control) well beyond this prototype.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import numpy as np

from ..models import PhysioMetrics

NON_DIAGNOSTIC_NOTE = "Placeholder output from a SIMULATED prototype - not a diagnosis."


@dataclass
class SignalWindow:
    """Input handed to analyzers: the latest analysis window plus pipeline metrics."""

    t_end: float
    ecg_clean: np.ndarray
    ecg_fs: int
    ppg_ir: np.ndarray
    ppg_red: np.ndarray
    ppg_fs: int
    r_peaks: np.ndarray
    metrics: PhysioMetrics
    image: Optional[dict[str, Any]] = None


@dataclass
class DiagnosticResult:
    analyzer: str
    label: str
    confidence: float
    features: dict[str, Any] = field(default_factory=dict)
    note: str = NON_DIAGNOSTIC_NOTE

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DiagnosticAnalyzer(ABC):
    """Base class for analytics plug-ins."""

    name: str = "analyzer"

    @abstractmethod
    def analyze(self, window: SignalWindow) -> DiagnosticResult | None:
        """Return a result, or ``None`` when the window is unsuitable (e.g. low SQI)."""


class FeatureBasedRhythmAnalyzer(DiagnosticAnalyzer):
    """Transparent rule-based rhythm descriptor (placeholder for an ML model)."""

    name = "feature-rhythm-v0"

    def __init__(self, irregular_cv: float = 0.12, min_sqi: float = 0.5) -> None:
        self.irregular_cv = irregular_cv
        self.min_sqi = min_sqi

    def analyze(self, window: SignalWindow) -> DiagnosticResult | None:
        m = window.metrics
        if m.hr_bpm is None or m.ecg_sqi < self.min_sqi:
            return None
        rr = np.diff(window.r_peaks) / window.ecg_fs
        # Wide-complex proxy: width of the QRS at half amplitude, averaged over beats.
        widths = [_qrs_width_ms(window.ecg_clean, int(p), window.ecg_fs) for p in window.r_peaks[1:-1]]
        qrs_ms = float(np.median(widths)) if widths else float("nan")
        cv = float(m.rr_cv or 0.0)
        feats = {"hr_bpm": round(m.hr_bpm, 1), "rr_cv": round(cv, 3), "qrs_width_ms": round(qrs_ms, 1),
                 "n_beats": int(window.r_peaks.size)}
        if cv >= self.irregular_cv:
            label, conf = "Irregular rhythm pattern (possible ectopy)", min(0.95, 0.5 + cv)
        elif m.hr_bpm > 100:
            label, conf = "Regular tachycardic pattern", 0.8
        elif m.hr_bpm < 60:
            label, conf = "Regular bradycardic pattern", 0.8
        else:
            label, conf = "Regular rhythm pattern", 0.85
        return DiagnosticResult(self.name, label, round(conf, 2), feats)


def _qrs_width_ms(x: np.ndarray, peak: int, fs: int) -> float:
    lo, hi = max(0, peak - int(0.12 * fs)), min(len(x), peak + int(0.12 * fs))
    seg = np.abs(x[lo:hi])
    if seg.size == 0 or seg.max() <= 0:
        return float("nan")
    above = np.where(seg >= 0.5 * seg.max())[0]
    return float((above[-1] - above[0] + 1) / fs * 1000.0)


class ImageQualityAnalyzer:
    """Scores an image payload's quality metadata (OpenCV/NumPy pipelines plug in here)."""

    name = "image-qa-v0"

    def __init__(self, min_quality: float = 0.4) -> None:
        self.min_quality = min_quality

    def analyze_payload(self, payload: dict[str, Any]) -> DiagnosticResult:
        q = float(payload.get("quality_score", 0.0))
        label = "Acceptable image quality" if q >= self.min_quality else "Rescan suggested (low quality)"
        return DiagnosticResult(self.name, label, round(q, 2),
                                {k: payload.get(k) for k in ("image_id", "snr_db", "sharpness")})
