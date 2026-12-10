"""Shared fixtures. Tests never need network access, a broker, or Streamlit."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

import numpy as np
import pytest

from multipara.analytics import AnalyticsPipeline
from multipara.edge_simulator import PatientSimulator, SimulatorConfig
from multipara.models import PhysioMetrics, VitalsFrame


@pytest.fixture(autouse=True)
def _quiet_logs():
    logging.getLogger().setLevel(logging.ERROR)
    yield


@pytest.fixture
def make_frames() -> Callable[..., list[VitalsFrame]]:
    """Factory: ``make_frames(n, events=[(name, start, dur)], seed=1, **SimulatorConfig kwargs)``."""

    def _make(n: int = 20, events: Iterable[tuple[str, float, float]] = (), seed: int = 1, **cfg) -> list[VitalsFrame]:
        sim = PatientSimulator(SimulatorConfig(seed=seed, **cfg))
        for ev in events:
            sim.schedule(*ev)
        return [sim.next_frame() for _ in range(n)]

    return _make


@pytest.fixture
def run_pipeline(make_frames):
    """Run frames through a fresh pipeline; returns ``(pipeline, [PipelineResult])``."""

    def _run(n: int = 90, events=(), seed: int = 1, pipeline: AnalyticsPipeline | None = None, **cfg):
        pl = pipeline or AnalyticsPipeline()
        results = [pl.process_frame(f) for f in make_frames(n, events, seed, **cfg)]
        return pl, results

    return _run


@pytest.fixture
def metrics() -> Callable[..., PhysioMetrics]:
    """Valid, healthy-looking metrics; override fields per test."""

    def _m(t: float, **kw) -> PhysioMetrics:
        base = dict(
            t=t, hr_bpm=72.0, ecg_sqi=0.9, rr_cv=0.03, spo2_pct=98.0, pulse_rate_bpm=72.0, ppg_sqi=0.9,
            perfusion_index_pct=2.0, warming_up=False, ecg_ready=True, ppg_ready=True,
            temp_core_c=36.8, temp_skin_c=34.2,
        )
        base.update(kw)
        return PhysioMetrics(**base)

    return _m


def alarm_codes(events) -> list[tuple[str, str]]:
    return [(e.kind, e.alarm["code"]) for e in events]


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x))))
