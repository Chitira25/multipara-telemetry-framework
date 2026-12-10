"""Edge simulator verification.  Verifies: SRS-EDG-001..005."""

from __future__ import annotations

import numpy as np
import pytest

from multipara.edge_simulator import EventType, PatientSimulator, SimulatorConfig, SyntheticImageSource
from multipara.edge_simulator.cli import parse_event
from multipara.edge_simulator.imaging import estimate_noise_sigma, image_quality
from multipara.models import VitalsFrame


def test_seed_determinism(make_frames):
    """SRS-EDG-001: same seed -> bit-identical frames; different seed -> different noise."""
    a = [f.to_json() for f in make_frames(5, seed=11)]
    b = [f.to_json() for f in make_frames(5, seed=11)]
    c = [f.to_json() for f in make_frames(5, seed=12)]
    assert a == b
    assert a != c


def test_frame_shape_and_roundtrip(make_frames):
    """SRS-EDG-001: sample counts follow the configured rates; JSON round-trips exactly."""
    frames = make_frames(3, ecg_fs=500, ppg_fs=125)
    for i, f in enumerate(frames):
        assert len(f.ecg) == 500 and len(f.ppg_ir) == 125 and len(f.ppg_red) == 125
        assert f.seq == i and f.t_start == pytest.approx(float(i)) and f.simulated is True
        assert VitalsFrame.from_json(f.to_json()) == f


def test_invalid_config_rejected():
    """SRS-EDG-001: nonsensical rates fail fast."""
    with pytest.raises(ValueError):
        SimulatorConfig(ecg_fs=50)
    with pytest.raises(ValueError):
        SimulatorConfig(ecg_fs=250, frame_s=0.3333)


def test_ecg_interference_toggles(make_frames):
    """SRS-EDG-002: powerline / baseline-wander toggles change the spectrum as expected."""

    def amp_at(frames, hz, fs=250):
        x = np.concatenate([f.ecg for f in frames])
        spec = np.abs(np.fft.rfft(x * np.hanning(x.size))) / x.size
        freqs = np.fft.rfftfreq(x.size, 1 / fs)
        return spec[np.argmin(np.abs(freqs - hz))]

    on = make_frames(10, powerline=True, baseline_wander=True)
    off = make_frames(10, powerline=False, baseline_wander=False)
    assert amp_at(on, 50.0) > 5 * amp_at(off, 50.0)
    assert amp_at(on, 0.3) > 3 * amp_at(off, 0.3)


def test_pvc_toggle(make_frames):
    """SRS-EDG-002: PVC probability controls ectopic beats."""
    assert not any(f.flags["pvc"] for f in make_frames(30, pvc_rate=0.0))
    assert any(f.flags["pvc"] for f in make_frames(30, pvc_rate=0.3))


def test_ecg_amplitude_realistic(make_frames):
    """SRS-EDG-002: R-wave ~1 mV, no NaNs."""
    x = np.concatenate([f.ecg for f in make_frames(10)])
    assert np.isfinite(x).all()
    assert 0.8 < x.max() < 1.6 and x.min() > -1.0


@pytest.mark.parametrize(
    "event, check",
    [
        ("tachycardia", lambda f: f.hr_bpm > 140),
        ("bradycardia", lambda f: f.hr_bpm < 45),
        ("spo2_drop", lambda f: f.spo2_pct < 88),
        ("fever", lambda f: f.temp_core_c > 37.8),
    ],
)
def test_injected_events_move_vitals(make_frames, event, check):
    """SRS-EDG-003/004: injected events drive the corresponding device-reported vitals."""
    frames = make_frames(60, events=[(event, 5, 55)])
    assert check(frames[-1])
    assert frames[2].hr_bpm and 60 < frames[2].hr_bpm < 85  # baseline before the event


def test_sensor_off_flags(make_frames):
    """SRS-EDG-002/003: lead-off / probe-off blank the device values and raise flags."""
    frames = make_frames(20, events=[("lead_off", 5, 5), ("probe_off", 12, 4)])
    assert frames[6].flags["lead_off"] and frames[6].hr_bpm is None
    assert frames[13].flags["probe_off"] and frames[13].spo2_pct is None
    assert float(np.std(frames[6].ecg)) < 0.02
    assert not frames[10].flags["lead_off"]


def test_nibp_and_temperature(make_frames):
    """SRS-EDG-004: NIBP events are periodic and internally consistent; temps plausible."""
    frames = make_frames(130, nibp_interval_s=60)
    nibp = [f.nibp for f in frames if f.nibp]
    assert len(nibp) >= 2
    for n in nibp:
        assert n["sys"] > n["dia"] and abs(n["map"] - (n["dia"] + (n["sys"] - n["dia"]) / 3)) <= 1.01
    assert all(36.0 < f.temp_core_c < 37.5 and 33.0 < f.temp_skin_c < 35.5 for f in frames)


def test_manual_nibp_trigger():
    """SRS-EDG-004: a manual cuff cycle appears in the next frame."""
    sim = PatientSimulator(SimulatorConfig(seed=2, nibp_interval_s=1000))
    [sim.next_frame() for _ in range(8)]
    sim.trigger_nibp()
    assert sim.next_frame().nibp is not None


def test_image_payload_hook():
    """SRS-EDG-005: optional image metadata with a bounded quality score."""
    sim = PatientSimulator(SimulatorConfig(seed=3, include_images=True, image_interval_s=10))
    imgs = [f.image for f in (sim.next_frame() for _ in range(35)) if f.image]
    assert len(imgs) >= 3
    for im in imgs:
        assert 0.0 <= im["quality_score"] <= 1.0 and im["width"] == im["height"] == 64
        assert "pixels_b64" not in im and len(im["sha256"]) == 64
    px = PatientSimulator(SimulatorConfig(seed=3, include_images=True, image_pixels=True, image_interval_s=2))
    assert any("pixels_b64" in f.image for f in (px.next_frame() for _ in range(14)) if f.image)


def test_image_quality_decreases_with_noise():
    """SRS-EDG-005: the quality heuristic is monotone in noise level."""
    rng = np.random.default_rng(0)
    base = SyntheticImageSource(seed=1).next_image() * 0 + 0.3
    yy, xx = np.mgrid[0:64, 0:64] / 63
    clean = 0.2 + 0.5 * np.exp(-(((xx - 0.5) / 0.25) ** 2 + ((yy - 0.5) / 0.3) ** 2))
    scores = []
    for sigma in (0.005, 0.03, 0.12):
        noisy = np.clip(clean + rng.normal(0, sigma, clean.shape), 0, 1)
        scores.append(image_quality(noisy)["quality_score"])
        assert estimate_noise_sigma(noisy) == pytest.approx(sigma, rel=0.35)
    assert scores[0] > scores[1] > scores[2]
    del base


def test_event_parsing():
    """SRS-EDG-001: CLI/event names are validated."""
    assert parse_event("tachycardia@30:45") == (EventType.TACHYCARDIA, 30.0, 45.0)
    with pytest.raises(Exception):
        parse_event("tachycardia-30-45")
    with pytest.raises(ValueError):
        EventType.parse("not_an_event")
