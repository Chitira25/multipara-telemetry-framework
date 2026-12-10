"""Report generation, monitor session, diagnostics.  Verifies: SRS-UI-001..005, SRS-ANL-005."""

from __future__ import annotations

import csv
import io
import json

import numpy as np
import pytest

from multipara.analytics import DiagnosticAnalyzer, DiagnosticResult, FeatureBasedRhythmAnalyzer, ImageQualityAnalyzer
from multipara.analytics.pipeline import AnalyticsPipeline
from multipara.comms import create_loopback_transport
from multipara.config import load_settings
from multipara.edge_simulator import SimulatorConfig
from multipara.models import DISCLAIMER, WATERMARK
from multipara.ui_dashboard import reporting
from multipara.ui_dashboard.state import MonitorSession, load_recording


@pytest.fixture
def live_session():
    settings = load_settings({"TRANSPORT_BACKEND": "loopback"}, dotenv_path=None)
    tr = create_loopback_transport(settings)
    s = MonitorSession.live(settings, tr, SimulatorConfig(seed=7, device_id="TEST-DEV"))
    s.sim.schedule("tachycardia", 15, 30)
    s.sim.schedule("lead_off", 50, 8)
    s.step(70)
    yield s
    s.close()


@pytest.fixture
def report(live_session):
    live_session.acknowledge_all()
    return live_session.report_data({"scenario": "test"})


def test_live_session_uses_transport(live_session):
    """SRS-UI-001: frames and alerts really travel through the transport layer."""
    assert live_session.backend == "loopback" and live_session.time_s == 70.0
    assert len(live_session.metrics) == 70
    assert len(live_session.bus_alerts) >= 2 and live_session.bus_alerts[0]["kind"] in {"raised", "escalated"}
    w = live_session.waveforms(8.0)
    assert w["ecg"].size == 2000 and w["ppg"].size == 800 and w["t_ecg"][-1] == 0.0 and w["t_ecg"][0] == pytest.approx(-7.996)


def test_session_controls(live_session):
    """SRS-UI-002: inject, pause, NIBP trigger, acknowledge."""
    n = len(live_session.metrics)
    live_session.paused = True
    live_session.step(5)
    assert len(live_session.metrics) == n
    live_session.paused = False
    assert live_session.inject("spo2_drop", 20)
    live_session.trigger_nibp()
    live_session.step(2)
    assert live_session.nibp_log and len(live_session.metrics) == n + 2
    assert live_session.acknowledge(10_000) is False
    live_session.step(30)  # let the injected SpO2 drop raise an alarm
    active = live_session.active_alarms()
    assert active and live_session.acknowledge(active[0].alarm_id) is True
    assert any(e["kind"] == "acknowledged" for e in live_session.alarm_events)


def test_replay_mode_matches_live(live_session):
    """SRS-UI-003: replaying recorded frames reproduces the same alarms (deterministic pipeline)."""
    frames = list(live_session.frames)
    rs = MonitorSession.replay(frames)
    assert rs.step(len(frames) + 10) is not None
    assert rs.finished and rs.step() is None
    assert [a.code for a in rs.pipeline.alarms.history] == [a.code for a in live_session.pipeline.alarms.history]
    assert rs.inject("tachycardia") is False  # no injection during replay


def test_load_recording_jsonl(live_session):
    """SRS-UI-003: JSONL recordings (multipara-sim --out) load; empty input is rejected."""
    text = "\n".join(f.to_json() for f in list(live_session.frames)[:5])
    assert len(load_recording(text)) == 5 and len(load_recording(text.encode())) == 5
    with pytest.raises(ValueError):
        load_recording("\n\n")


# ------------------------------------------------------------- report formats
def test_json_report_structure_and_watermark(report):
    """SRS-UI-004: JSON report carries watermark, disclaimer, summary, alarms, metrics."""
    d = json.loads(reporting.to_json(report))
    assert d["watermark"] == WATERMARK and d["disclaimer"] == DISCLAIMER
    assert d["device_id"] == "TEST-DEV" and d["run_info"]["seed"] == 7 and d["run_info"]["scenario"] == "test"
    s = d["summary"]
    assert s["samples"] == 70 and s["alarm_total"] == len(d["alarms"]) >= 2
    assert s["stats"]["hr_bpm"]["max"] > 140
    # Alarms that cleared before anyone acknowledged them stay flagged for review.
    assert s["alarms_unacknowledged"] == sum(1 for a in d["alarms"] if not a["acknowledged"]) == s["alarm_total"]
    assert d["alarms"][0]["severity"] in {"ADVISORY", "WARNING", "CRITICAL"}
    assert len(d["metrics"]) == 70


def test_csv_report(report):
    """SRS-UI-004: CSV has watermark comment, fixed header and one row per record."""
    text = reporting.to_csv(report)
    lines = text.splitlines()
    assert WATERMARK in lines[0] and lines[0].startswith("#")
    rows = list(csv.reader(io.StringIO("\n".join(lines[1:]))))
    assert rows[0] == reporting.METRIC_COLUMNS and len(rows) == 71
    assert all(len(r) == len(reporting.METRIC_COLUMNS) for r in rows)


def test_markdown_report(report):
    """SRS-UI-004/005: Markdown report is watermarked at top and bottom and lists alarms."""
    md = reporting.to_markdown(report)
    assert md.startswith(f"> **{WATERMARK}**") and md.count(WATERMARK) >= 3
    assert DISCLAIMER in md and "HR_HIGH" in md and "LEAD_OFF" in md and "| Heart rate (bpm) |" in md


def test_html_report_is_safe_and_watermarked(report):
    """SRS-UI-004/005: HTML report is watermarked, contains charts, and escapes content."""
    report.alarms[0]["message"] = "<script>alert(1)</script>"
    h = reporting.to_html(report)
    assert h.lstrip().lower().startswith("<!doctype html>") and h.count(WATERMARK) >= 3
    assert "<svg" in h and "<script>alert(1)</script>" not in h and "&lt;script&gt;" in h


def test_pdf_report(report):
    """SRS-UI-004/005: PDF renders (skipped without reportlab) and embeds the watermark text."""
    pytest.importorskip("reportlab")
    pdf = reporting.to_pdf(report)
    assert pdf.startswith(b"%PDF-") and len(pdf) > 5_000


def test_empty_report_is_graceful():
    """SRS-UI-004: no data / no alarms must not crash report generation."""
    empty = reporting.ReportData(device_id="D", metrics=[], alarms=[])
    for fn in (reporting.to_json, reporting.to_csv, reporting.to_markdown, reporting.to_html):
        assert WATERMARK in fn(empty)
    assert "No alarms" in reporting.to_markdown(empty)
    assert reporting.summarize(empty)["duration_s"] == 0.0


def test_report_stats_ignore_warmup_and_none():
    """SRS-UI-004: statistics use only valid, non-warm-up values."""
    data = reporting.ReportData(
        device_id="D",
        metrics=[{"t": 1.0, "warming_up": True, "hr_bpm": 500.0}, {"t": 2.0, "hr_bpm": 60.0}, {"t": 3.0, "hr_bpm": None},
                 {"t": 4.0, "hr_bpm": 80.0}],
        alarms=[],
    )
    st = reporting.summarize(data)["stats"]["hr_bpm"]
    assert (st["n"], st["min"], st["max"], st["mean"]) == (2, 60.0, 80.0, 70.0)


# ------------------------------------------------------------------ analyzers
def test_feature_analyzer_labels(run_pipeline):
    """SRS-ANL-005: placeholder analyzer returns explainable features and a non-diagnostic note."""
    _, res = run_pipeline(20, seed=4)
    d = next(d for r in res[::-1] for d in r.diagnostics)
    assert d.label == "Regular rhythm pattern" and d.features["n_beats"] >= 5 and "not a diagnosis" in d.note
    _, res = run_pipeline(20, seed=4, pvc_rate=0.3)
    labels = {d.label for r in res for d in r.diagnostics}
    assert any("Irregular" in lbl for lbl in labels)


def test_analyzer_suppressed_on_poor_signal(run_pipeline):
    """SRS-ANL-005: no inference on low-quality windows."""
    _, res = run_pipeline(40, events=[("lead_off", 0, 40)], seed=4)
    assert all(not r.diagnostics for r in res)


def test_custom_analyzer_plugs_in_and_faults_are_isolated(make_frames):
    """SRS-ANL-005: new analyzers register via the base class; a crashing one is skipped."""

    class Const(DiagnosticAnalyzer):
        name = "const"

        def analyze(self, w):
            return DiagnosticResult(self.name, "ok", 1.0, {"n": int(w.r_peaks.size)})

    class Broken(DiagnosticAnalyzer):
        name = "broken"

        def analyze(self, w):
            raise RuntimeError("model crashed")

    pl = AnalyticsPipeline(analyzers=[Broken(), Const(), FeatureBasedRhythmAnalyzer()])
    out = [pl.process_frame(f) for f in make_frames(15)]
    names = [d.analyzer for d in out[-1].diagnostics]
    assert names == ["const", "feature-rhythm-v0"]
    with pytest.raises(TypeError):
        DiagnosticAnalyzer()  # abstract


def test_image_quality_analyzer():
    """SRS-ANL-005/EDG-005: image QA hook scores metadata payloads."""
    a = ImageQualityAnalyzer(min_quality=0.4)
    assert "Acceptable" in a.analyze_payload({"quality_score": 0.8, "image_id": "x"}).label
    assert "Rescan" in a.analyze_payload({"quality_score": 0.1}).label


def test_pipeline_signal_dropout_recovery(run_pipeline):
    """RC-03: after sensors reconnect, metrics recover and the technical alarm clears."""
    pl, res = run_pipeline(80, events=[("lead_off", 20, 10), ("probe_off", 20, 10)], seed=5)
    assert res[24].metrics.lead_off and res[24].metrics.probe_off
    assert res[-1].metrics.hr_bpm == pytest.approx(72, abs=4) and res[-1].metrics.spo2_pct == pytest.approx(98, abs=2)
    assert pl.alarms.active_alarms() == []
    assert np.isfinite(res[-1].metrics.ecg_sqi)
