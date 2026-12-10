"""Windowed real-time analytics pipeline.

``VitalsFrame`` (1 s chunks) -> rolling buffers -> filtering / R-peaks / HR ->
SpO2 + pulse rate -> SQI -> :class:`PhysioMetrics` -> alarm engine + analyzers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np

from ..models import Alarm, AlarmEvent, PhysioMetrics, VitalsFrame
from .alarms import AlarmEngine, AlarmLimits
from .diagnostics import DiagnosticAnalyzer, DiagnosticResult, FeatureBasedRhythmAnalyzer, SignalWindow
from .ecg import estimate_heart_rate
from .filters import ecg_clean
from .spo2 import estimate_pulse_rate, estimate_spo2
from .sqi import ecg_sqi, ppg_sqi

logger = logging.getLogger(__name__)


@dataclass
class PipelineConfig:
    window_s: float = 8.0  # analysis window length
    min_window_s: float = 5.0  # warm-up before metrics are trusted
    powerline_hz: float = 50.0
    flatline_std_mv: float = 0.02  # ECG std below this over the last second => lead-off
    probe_min_dc: float = 0.3  # IR DC below this => probe off
    probe_min_pi_pct: float = 0.25  # perfusion index below this => no pulse


@dataclass
class PipelineResult:
    metrics: PhysioMetrics
    events: list[AlarmEvent] = field(default_factory=list)
    active_alarms: list[Alarm] = field(default_factory=list)
    diagnostics: list[DiagnosticResult] = field(default_factory=list)


class AnalyticsPipeline:
    """Stateful processor. One instance per monitored device."""

    def __init__(
        self,
        config: PipelineConfig | None = None,
        limits: AlarmLimits | None = None,
        analyzers: list[DiagnosticAnalyzer] | None = None,
    ) -> None:
        self.config = config or PipelineConfig()
        self.alarms = AlarmEngine(limits)
        self.analyzers = analyzers if analyzers is not None else [FeatureBasedRhythmAnalyzer()]
        self.reset()

    def reset(self) -> None:
        self._ecg = np.empty(0)
        self._ir = np.empty(0)
        self._red = np.empty(0)
        self._nibp: dict[str, float] | None = None
        self._ecg_fs = 0
        self._ppg_fs = 0
        self.alarms.reset()

    # ----------------------------------------------------------------- public
    def process_frame(self, frame: VitalsFrame) -> PipelineResult:
        cfg = self.config
        self._ecg_fs, self._ppg_fs = frame.ecg_fs, frame.ppg_fs
        t = frame.t_end
        flags = frame.flags or {}

        lead_off_dev = bool(flags.get("lead_off"))
        probe_off_dev = bool(flags.get("probe_off"))
        ecg_new = np.asarray(frame.ecg, float)
        ir_new, red_new = np.asarray(frame.ppg_ir, float), np.asarray(frame.ppg_red, float)

        # Sensor-off detection: device flag OR signal-based (RC-03 input).
        lead_off = lead_off_dev or (ecg_new.size > 0 and float(np.std(ecg_new)) < cfg.flatline_std_mv)
        probe_off = probe_off_dev or (ir_new.size > 0 and float(np.mean(ir_new)) < cfg.probe_min_dc)

        # Buffers: a disconnected sensor invalidates history so stale beats cannot leak through.
        self._ecg = np.empty(0) if lead_off else self._append(self._ecg, ecg_new, cfg.window_s * frame.ecg_fs)
        if probe_off:
            self._ir, self._red = np.empty(0), np.empty(0)
        else:
            self._ir = self._append(self._ir, ir_new, cfg.window_s * frame.ppg_fs)
            self._red = self._append(self._red, red_new, cfg.window_s * frame.ppg_fs)

        if frame.nibp:
            self._nibp = frame.nibp

        m = PhysioMetrics(
            t=t,
            lead_off=lead_off,
            probe_off=probe_off,
            temp_core_c=frame.temp_core_c,
            temp_skin_c=frame.temp_skin_c,
            device_hr_bpm=frame.hr_bpm,
            device_spo2_pct=frame.spo2_pct,
        )
        if self._nibp:
            m.nibp_sys, m.nibp_dia, m.nibp_map = (self._nibp.get(k) for k in ("sys", "dia", "map"))

        have_ecg = self._ecg.size >= cfg.min_window_s * frame.ecg_fs
        have_ppg = self._ir.size >= cfg.min_window_s * frame.ppg_fs
        m.ecg_ready, m.ppg_ready = have_ecg, have_ppg
        m.warming_up = not (have_ecg or have_ppg or lead_off or probe_off)

        peaks = np.empty(0, dtype=int)
        clean = np.empty(0)
        if have_ecg:
            est = estimate_heart_rate(self._ecg, frame.ecg_fs, cfg.powerline_hz)
            clean = ecg_clean(self._ecg, frame.ecg_fs, cfg.powerline_hz)
            peaks = est.peaks
            m.hr_bpm, m.rr_cv = est.hr_bpm, est.rr_cv
            m.ecg_sqi = ecg_sqi(clean, peaks, frame.ecg_fs)
        if have_ppg:
            sp = estimate_spo2(self._red, self._ir, frame.ppg_fs)
            m.spo2_pct, m.perfusion_index_pct = sp.spo2_pct, sp.perfusion_index_pct
            m.pulse_rate_bpm = estimate_pulse_rate(self._ir, frame.ppg_fs)
            m.ppg_sqi = ppg_sqi(self._ir, frame.ppg_fs)
            if sp.perfusion_index_pct is not None and sp.perfusion_index_pct < cfg.probe_min_pi_pct:
                m.probe_off = True

        events = self.alarms.update(t, m)
        diagnostics: list[DiagnosticResult] = []
        if have_ecg and not lead_off:
            window = SignalWindow(t, clean, frame.ecg_fs, self._ir, self._red, frame.ppg_fs, peaks, m, frame.image)
            for analyzer in self.analyzers:
                try:
                    res = analyzer.analyze(window)
                except Exception:  # a faulty plug-in must not stop monitoring
                    logger.exception("Analyzer %s failed", getattr(analyzer, "name", analyzer))
                    continue
                if res is not None:
                    diagnostics.append(res)
        return PipelineResult(m, events, self.alarms.active_alarms(), diagnostics)

    @staticmethod
    def _append(buf: np.ndarray, new: np.ndarray, max_len: float) -> np.ndarray:
        out = np.concatenate([buf, new])
        n = int(max_len)
        return out[-n:] if out.size > n else out
