"""Analytics layer: filtering, R-peaks/HR, SpO2, SQI, alarms and diagnostic hooks."""

from .alarms import AlarmEngine, AlarmLimits, Ladder
from .diagnostics import (
    DiagnosticAnalyzer,
    DiagnosticResult,
    FeatureBasedRhythmAnalyzer,
    ImageQualityAnalyzer,
    SignalWindow,
)
from .ecg import HeartRateEstimate, detect_r_peaks, estimate_heart_rate
from .filters import StreamingFilter, bandpass, ecg_clean, notch
from .pipeline import AnalyticsPipeline, PipelineConfig, PipelineResult
from .spo2 import SpO2Estimate, estimate_pulse_rate, estimate_spo2
from .sqi import ecg_sqi, ppg_sqi

__all__ = [
    "AlarmEngine",
    "AlarmLimits",
    "AnalyticsPipeline",
    "DiagnosticAnalyzer",
    "DiagnosticResult",
    "FeatureBasedRhythmAnalyzer",
    "HeartRateEstimate",
    "ImageQualityAnalyzer",
    "Ladder",
    "PipelineConfig",
    "PipelineResult",
    "SignalWindow",
    "SpO2Estimate",
    "StreamingFilter",
    "bandpass",
    "detect_r_peaks",
    "ecg_clean",
    "ecg_sqi",
    "estimate_heart_rate",
    "estimate_pulse_rate",
    "estimate_spo2",
    "notch",
    "ppg_sqi",
]
