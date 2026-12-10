"""Alarm thresholds, debounce, gating, acknowledgement.  Verifies: SRS-ALM-001..006, RC-01..RC-04."""

from __future__ import annotations

import pytest

from conftest import alarm_codes
from multipara.analytics import AlarmEngine, AlarmLimits, Ladder
from multipara.models import Severity


def feed(engine, metrics, values, t0=10.0, step=1.0, **kw):
    """Feed one metrics sample per second; returns all events."""
    events = []
    for i, _ in enumerate(values):
        t = t0 + i * step
        events += engine.update(t, metrics(t, **{**kw, **values[i]}))
    return events


@pytest.mark.parametrize(
    "ladder,value,expected",
    [
        (Ladder("high", None, 120, 150), 100, Severity.NONE),
        (Ladder("high", None, 120, 150), 121, Severity.WARNING),
        (Ladder("high", None, 120, 150), 151, Severity.CRITICAL),
        (Ladder("low", 92, 90, 85), 93, Severity.NONE),
        (Ladder("low", 92, 90, 85), 91, Severity.ADVISORY),
        (Ladder("low", 92, 90, 85), 89, Severity.WARNING),
        (Ladder("low", 92, 90, 85), 80, Severity.CRITICAL),
    ],
)
def test_ladder_severity(ladder, value, expected):
    """SRS-ALM-001: threshold ladders map values to severities."""
    assert ladder.severity(value) == expected


def test_threshold_boundaries_are_strict():
    """SRS-ALM-001: exactly-at-limit values do not alarm."""
    assert Ladder("high", None, 120, 150).severity(120) == Severity.NONE
    assert Ladder("low", None, 50, 40).severity(50) == Severity.NONE


def test_transient_does_not_alarm(metrics):
    """RC-01: a 2 s tachycardia blip (< onset persistence) raises nothing."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 72}] * 5 + [{"hr_bpm": 170}] * 2 + [{"hr_bpm": 72}] * 10)
    assert ev == [] and eng.history == []


def test_sustained_condition_raises_after_persistence(metrics):
    """RC-01: critical tachycardia raises after >= 3 s and reports onset latency."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 170}] * 10)
    assert alarm_codes(ev) == [("raised", "HR_HIGH")]
    a = eng.history[0]
    assert a.severity == Severity.CRITICAL
    assert 3.0 <= a.onset_latency_s <= 4.0  # persistence requirement + sampling


def test_warning_level_needs_longer_persistence(metrics):
    """RC-01: medium severity uses a 5 s persistence."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 130}] * 10)
    assert eng.history[0].severity == Severity.WARNING
    assert 5.0 <= eng.history[0].onset_latency_s <= 6.0
    assert alarm_codes(ev) == [("raised", "HR_HIGH")]


def test_clear_delay_prevents_chatter(metrics):
    """RC-02: a value oscillating around the limit yields one alarm, not many."""
    eng = AlarmEngine()
    seq = [{"hr_bpm": 170}] * 6 + [{"hr_bpm": 100 if i % 2 else 170} for i in range(20)] + [{"hr_bpm": 72}] * 8
    ev = feed(eng, metrics, seq)
    assert [k for k, _ in alarm_codes(ev)].count("raised") == 1
    assert [k for k, _ in alarm_codes(ev)].count("cleared") == 1
    assert eng.active_alarms() == []


def test_escalation_unacknowledges(metrics):
    """RC-04: escalating an acknowledged alarm re-alerts the operator."""
    eng = AlarmEngine()
    feed(eng, metrics, [{"hr_bpm": 130}] * 8)
    alarm = eng.active_alarms()[0]
    assert eng.acknowledge(alarm.alarm_id, 20.0) is not None and alarm.acknowledged
    ev = feed(eng, metrics, [{"hr_bpm": 170}] * 6, t0=20.0)
    assert ("escalated", "HR_HIGH") in alarm_codes(ev)
    assert alarm.severity == Severity.CRITICAL and alarm.peak_severity == Severity.CRITICAL
    assert not alarm.acknowledged


def test_acknowledge_semantics(metrics):
    """RC-04: ack is idempotent, unknown ids are ignored, alarm stays active until cleared."""
    eng = AlarmEngine()
    feed(eng, metrics, [{"hr_bpm": 170}] * 6)
    a = eng.active_alarms()[0]
    assert eng.acknowledge(999, 20.0) is None
    assert eng.acknowledge(a.alarm_id, 20.0).kind == "acknowledged"
    assert eng.acknowledge(a.alarm_id, 21.0) is None
    assert a.active and a.acknowledged
    ev = feed(eng, metrics, [{"hr_bpm": 72}] * 8, t0=22.0)
    assert alarm_codes(ev) == [("cleared", "HR_HIGH")] and not a.active
    assert eng.history[0].acknowledged_at == 20.0


def test_acknowledge_all(metrics):
    """RC-04: bulk acknowledge covers all unacknowledged active alarms."""
    eng = AlarmEngine()
    feed(eng, metrics, [{"hr_bpm": 170, "spo2_pct": 80}] * 8)
    assert len(eng.active_alarms()) == 2
    assert len(eng.acknowledge_all(30.0)) == 2
    assert all(a.acknowledged for a in eng.active_alarms())


@pytest.mark.parametrize(
    "kw,code,sev",
    [
        ({"hr_bpm": 35}, "HR_LOW", Severity.CRITICAL),
        ({"hr_bpm": 45}, "HR_LOW", Severity.WARNING),
        ({"hr_bpm": 160}, "HR_HIGH", Severity.CRITICAL),
        ({"spo2_pct": 80}, "SPO2_LOW", Severity.CRITICAL),
        ({"spo2_pct": 91}, "SPO2_LOW", Severity.ADVISORY),
        ({"temp_core_c": 39.5}, "TEMP_HIGH", Severity.WARNING),
        ({"temp_core_c": 32.0}, "TEMP_LOW", Severity.CRITICAL),
        ({"nibp_sys": 205.0}, "NIBP_SYS_HIGH", Severity.CRITICAL),
        ({"nibp_sys": 85.0}, "NIBP_SYS_LOW", Severity.WARNING),
    ],
)
def test_parameter_alarms(metrics, kw, code, sev):
    """SRS-ALM-002: brady/tachy/hypoxia/temperature/NIBP alarms with correct severity."""
    eng = AlarmEngine()
    feed(eng, metrics, [kw] * 12)
    assert [(a.code, a.severity) for a in eng.active_alarms()] == [(code, sev)]


def test_lead_off_gates_heart_rate_alarms(metrics):
    """RC-03: a disconnected lead gives a technical alarm and no bradycardia/asystole alarm."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"lead_off": True, "hr_bpm": None, "ecg_sqi": 0.0}] * 12)
    assert alarm_codes(ev) == [("raised", "LEAD_OFF")]
    assert eng.active_alarms()[0].technical
    # Even a stale, alarm-worthy HR value must not alarm while the signal is invalid.
    eng2 = AlarmEngine()
    ev2 = feed(eng2, metrics, [{"lead_off": True, "hr_bpm": 20.0, "ecg_sqi": 0.0}] * 12)
    assert ("raised", "HR_LOW") not in alarm_codes(ev2)


def test_low_sqi_suppresses_physiological_alarm(metrics):
    """RC-03: noisy signal -> LOW_SQI advisory, not a tachycardia alarm."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 190, "ecg_sqi": 0.2}] * 12)
    assert alarm_codes(ev) == [("raised", "ECG_LOW_SQI")]
    assert eng.active_alarms()[0].severity == Severity.ADVISORY


def test_probe_off_gates_spo2_alarm(metrics):
    """RC-03: SpO2 alarms are not evaluated with the probe off."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"probe_off": True, "spo2_pct": 60.0, "ppg_sqi": 0.0}] * 12)
    assert alarm_codes(ev) == [("raised", "SPO2_PROBE_OFF")]


def test_active_alarm_held_through_short_dropout_then_dropped(metrics):
    """RC-03: brief invalid signal keeps a standing alarm; prolonged invalidity retires it."""
    eng = AlarmEngine()
    feed(eng, metrics, [{"hr_bpm": 170}] * 8)
    feed(eng, metrics, [{"hr_bpm": None, "ecg_sqi": 0.0}] * 10, t0=18.0)
    assert any(a.code == "HR_HIGH" for a in eng.active_alarms())
    feed(eng, metrics, [{"hr_bpm": None, "ecg_sqi": 0.0}] * 30, t0=28.0)
    assert not any(a.code == "HR_HIGH" for a in eng.active_alarms())


def test_warmup_is_silent(metrics):
    """SRS-ALM-005: no alarms while the pipeline is still warming up."""
    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 190, "warming_up": True}] * 20)
    assert ev == []


def test_active_alarms_sorted_by_severity(metrics):
    """SRS-ALM-006: highest severity listed first."""
    eng = AlarmEngine()
    feed(eng, metrics, [{"hr_bpm": 130, "spo2_pct": 80}] * 10)
    sevs = [a.severity for a in eng.active_alarms()]
    assert sevs == sorted(sevs, reverse=True) and sevs[0] == Severity.CRITICAL


def test_custom_limits_and_reset(metrics):
    """SRS-ALM-001: limits are configurable; reset clears history."""
    lim = AlarmLimits(hr_high=Ladder("high", None, 100.0, 110.0))
    eng = AlarmEngine(lim)
    feed(eng, metrics, [{"hr_bpm": 115}] * 8)
    assert eng.active_alarms()[0].severity == Severity.CRITICAL
    eng.reset()
    assert eng.history == [] and eng.active_alarms() == []


def test_alarm_serialisation(metrics):
    """SRS-ALM-006: alarm dicts are JSON-friendly."""
    import json

    eng = AlarmEngine()
    ev = feed(eng, metrics, [{"hr_bpm": 170}] * 6)
    d = json.loads(json.dumps(ev[0].to_dict()))
    assert d["kind"] == "raised" and d["alarm"]["severity"] == "CRITICAL" and d["alarm"]["active"] is True


def test_end_to_end_alarm_latency(run_pipeline):
    """RC-01: injected tachycardia produces a critical alarm; total latency bounded (< 25 s incl. HR ramp)."""
    pl, _ = run_pipeline(80, events=[("tachycardia", 20, 40)], seed=7)
    a = next(a for a in pl.alarms.history if a.code == "HR_HIGH")
    assert a.peak_severity == Severity.CRITICAL and 20 < a.raised_at < 45


def test_no_false_alarms_on_clean_baseline(run_pipeline):
    """RC-01/03: five minutes of clean baseline -> zero alarms."""
    pl, _ = run_pipeline(300, seed=21)
    assert pl.alarms.history == []


@pytest.mark.parametrize(
    "event,code",
    [("lead_off", "LEAD_OFF"), ("probe_off", "SPO2_PROBE_OFF"), ("spo2_drop", "SPO2_LOW"), ("bradycardia", "HR_LOW")],
)
def test_end_to_end_events(run_pipeline, event, code):
    """SRS-ALM-002/003: injected events raise the expected alarm via the full pipeline."""
    pl, _ = run_pipeline(75, events=[(event, 20, 30)], seed=7)
    assert code in {a.code for a in pl.alarms.history}


def test_motion_gives_technical_not_physiological_alarms(run_pipeline):
    """RC-03: motion artefact must not produce HR/SpO2 alarms."""
    pl, _ = run_pipeline(70, events=[("motion", 20, 10)], seed=7)
    codes = {a.code for a in pl.alarms.history}
    assert codes <= {"ECG_LOW_SQI", "PPG_LOW_SQI"} and codes
