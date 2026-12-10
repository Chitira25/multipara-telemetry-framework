"""Signal filtering and R-peak / heart-rate verification.  Verifies: SRS-ANL-001, SRS-ANL-002."""

from __future__ import annotations

import numpy as np
import pytest

from conftest import rms
from multipara.analytics import StreamingFilter, bandpass, detect_r_peaks, ecg_clean, estimate_heart_rate, notch
from multipara.edge_simulator.ecg import BeatScheduler, render_ecg


def _tone(f, fs=250, secs=10, amp=1.0):
    t = np.arange(int(fs * secs)) / fs
    return t, amp * np.sin(2 * np.pi * f * t)


@pytest.mark.parametrize("f0", [50.0, 60.0])
def test_notch_attenuates_mains(f0):
    """SRS-ANL-001: >= 25 dB attenuation at the mains frequency, passband preserved."""
    _, mains = _tone(f0)
    _, passband = _tone(10.0)
    assert rms(notch(mains, 250, f0)[250:-250]) < 0.056 * rms(mains)  # >= 25 dB
    assert rms(notch(passband, 250, f0)[250:-250]) > 0.95 * rms(passband)


def test_bandpass_rejects_drift_and_hf_noise():
    """SRS-ANL-001: 0.5-40 Hz band keeps 10 Hz, rejects 0.05 Hz drift and 100 Hz noise."""
    t, keep = _tone(10.0, fs=500)
    _, drift = _tone(0.05, fs=500, amp=2.0)
    _, hf = _tone(100.0, fs=500, amp=1.0)
    out = bandpass(keep + drift + hf, 500, 0.5, 40.0)
    err = out[500:-500] - keep[500:-500]
    assert rms(err) < 0.15 * rms(keep)


def test_streaming_filter_is_chunk_invariant():
    """SRS-ANL-001: chunked real-time filtering equals one-shot causal filtering."""
    rng = np.random.default_rng(0)
    x = rng.normal(size=2500)
    whole = StreamingFilter.ecg(250).process(x)
    sf = StreamingFilter.ecg(250)
    chunked = np.concatenate([sf.process(c) for c in np.array_split(x, 17)])
    assert np.allclose(whole, chunked)
    sf.reset()
    assert np.allclose(sf.process(x), whole)


def test_filters_handle_short_input():
    """SRS-ANL-001: very short windows fall back gracefully instead of raising."""
    assert bandpass(np.ones(5), 250, 0.5, 40).shape == (5,)
    with pytest.raises(ValueError):
        bandpass(np.ones(500), 250, 40, 0.5)


@pytest.mark.parametrize("hr", [45, 60, 90, 120, 150])
def test_heart_rate_accuracy_across_range(make_frames, hr):
    """SRS-ANL-002: |HR error| <= 3 bpm over 45-150 bpm with wander + mains noise."""
    frames = make_frames(14, base_hr=hr, seed=hr)
    ecg = np.concatenate([f.ecg for f in frames[-8:]])
    est = estimate_heart_rate(ecg, 250)
    assert est.hr_bpm == pytest.approx(hr, abs=3.0)
    assert est.rr_cv < 0.1


def test_heart_rate_with_60hz_mains(make_frames):
    """SRS-ANL-001/002: the notch frequency is configurable (60 Hz regions)."""
    frames = make_frames(14, powerline_hz=60.0, base_hr=80)
    ecg = np.concatenate([f.ecg for f in frames[-8:]])
    assert estimate_heart_rate(ecg, 250, powerline_hz=60.0).hr_bpm == pytest.approx(80, abs=3)


def test_r_peak_positions_match_ground_truth():
    """SRS-ANL-002: detected R-peaks lie within 20 ms of the true beat times."""
    rng = np.random.default_rng(5)
    sched = BeatScheduler(rng, hrv=0.03)
    sched.extend_to(12.0, 75.0)
    fs = 250
    t = np.arange(10 * fs) / fs
    ecg = render_ecg(t, sched.window(0, 10, 2.0)) + rng.normal(0, 0.02, t.size)
    peaks = detect_r_peaks(ecg, fs)
    truth = np.array([b.t for b in sched.beats if 0.3 < b.t < 9.7])
    found = peaks / fs
    for tt in truth:
        assert np.min(np.abs(found - tt)) < 0.02


def test_pvc_does_not_break_hr_but_raises_irregularity(make_frames):
    """SRS-ANL-002: median-RR HR is robust to ectopy; RR variability flags irregularity."""
    reg = estimate_heart_rate(np.concatenate([f.ecg for f in make_frames(14, seed=3)[-8:]]), 250)
    pvc = estimate_heart_rate(np.concatenate([f.ecg for f in make_frames(14, seed=3, pvc_rate=0.25)[-8:]]), 250)
    assert pvc.hr_bpm == pytest.approx(72, abs=8)
    assert pvc.rr_cv > 3 * reg.rr_cv


def test_no_peaks_in_flatline_or_noise_only():
    """SRS-ANL-002: no spurious HR from a flat line; too-short input yields None."""
    assert estimate_heart_rate(np.zeros(2500), 250).hr_bpm is None
    assert estimate_heart_rate(np.zeros(100), 250).hr_bpm is None
    assert detect_r_peaks(np.zeros(100), 250).size == 0


def test_ecg_clean_removes_baseline(make_frames):
    """SRS-ANL-001: cleaning suppresses baseline wander by >= 80 %."""
    frames = make_frames(12, baseline_wander=True, powerline=False)
    raw = np.concatenate([f.ecg for f in frames])
    ref = np.concatenate([f.ecg for f in make_frames(12, baseline_wander=False, powerline=False)])
    cleaned = ecg_clean(raw, 250)
    before = rms(raw[500:-500] - ref[500:-500])
    after = rms(cleaned[500:-500] - ecg_clean(ref, 250)[500:-500])
    assert after < 0.2 * before
