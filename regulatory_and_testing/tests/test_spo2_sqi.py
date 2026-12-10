"""SpO2, pulse rate and signal-quality verification.  Verifies: SRS-ANL-003, SRS-ANL-004."""

from __future__ import annotations

import numpy as np
import pytest

from multipara.analytics import ecg_clean, ecg_sqi, estimate_heart_rate, estimate_pulse_rate, estimate_spo2, ppg_sqi
from multipara.edge_simulator.ecg import BeatScheduler
from multipara.edge_simulator.ppg import render_ppg


def _ppg(spo2, hr=72.0, secs=8, fs=100, seed=0, noise=0.0005):
    rng = np.random.default_rng(seed)
    sched = BeatScheduler(rng)
    sched.extend_to(secs + 2, hr)
    t = np.arange(secs * fs) / fs
    ir, red = render_ppg(t, sched.window(0, secs, 2.0), spo2)
    return ir + rng.normal(0, noise, t.size), red + rng.normal(0, noise, t.size), fs


@pytest.mark.parametrize("spo2", [100, 97, 93, 88, 82, 75])
def test_spo2_accuracy(spo2):
    """SRS-ANL-003: |SpO2 error| <= 1.5 % points across 75-100 %."""
    ir, red, fs = _ppg(spo2)
    est = estimate_spo2(red, ir, fs)
    assert est.valid and est.spo2_pct == pytest.approx(spo2, abs=1.5)
    assert 1.0 < est.perfusion_index_pct < 4.0


@pytest.mark.parametrize("hr", [40, 72, 130])
def test_pulse_rate_estimation(hr):
    """SRS-ANL-003: pulse rate within 3 bpm."""
    ir, _, fs = _ppg(98, hr=hr, secs=10)
    assert estimate_pulse_rate(ir, fs) == pytest.approx(hr, abs=3.0)


def test_spo2_invalid_inputs():
    """SRS-ANL-003: short / mismatched / dead-channel inputs are reported invalid, not guessed."""
    ir, red, fs = _ppg(97)
    assert not estimate_spo2(red[:50], ir[:50], fs).valid
    assert not estimate_spo2(red[:-1], ir, fs).valid
    flat = np.full_like(ir, 1.0)
    assert not estimate_spo2(flat, flat, fs).valid
    assert estimate_pulse_rate(flat, fs) is None


def test_ecg_sqi_orders_signal_conditions(make_frames):
    """SRS-ANL-004: clean ECG >> motion-corrupted ECG; flat line -> 0."""

    def sqi_of(frames):
        ecg = np.concatenate([f.ecg for f in frames[-8:]])
        clean = ecg_clean(ecg, 250)
        return ecg_sqi(clean, estimate_heart_rate(ecg, 250).peaks, 250)

    good = sqi_of(make_frames(14, seed=2))
    noisy = sqi_of(make_frames(14, seed=2, events=[("motion", 0, 20)]))
    flat = sqi_of(make_frames(14, seed=2, events=[("lead_off", 0, 20)]))
    assert good > 0.85
    assert noisy < 0.5
    assert flat == 0.0


def test_ppg_sqi_orders_signal_conditions(make_frames):
    """SRS-ANL-004: PPG SQI separates clean / motion / probe-off signals; handles slow pulse."""

    def sqi_of(frames):
        return ppg_sqi(np.concatenate([f.ppg_ir for f in frames[-8:]]), 100)

    assert sqi_of(make_frames(14, seed=2)) > 0.85
    assert sqi_of(make_frames(14, seed=2, events=[("motion", 0, 20)])) < 0.5
    assert sqi_of(make_frames(14, seed=2, events=[("probe_off", 0, 20)])) < 0.5
    assert ppg_sqi(_ppg(97, hr=36, secs=10)[0], 100) > 0.7  # bradycardic pulse must not look "bad"
    assert ppg_sqi(np.ones(10), 100) == 0.0


def test_sqi_bounds_on_random_noise():
    """SRS-ANL-004: SQI always lies in [0, 1], even for garbage input."""
    rng = np.random.default_rng(1)
    for _ in range(5):
        x = rng.normal(size=2000)
        clean = ecg_clean(x, 250)
        assert 0.0 <= ecg_sqi(clean, estimate_heart_rate(x, 250).peaks, 250) <= 1.0
        assert 0.0 <= ppg_sqi(x[:800], 100) <= 1.0
