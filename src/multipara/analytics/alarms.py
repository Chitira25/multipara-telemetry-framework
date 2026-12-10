"""Threshold alarm engine with persistence (debounce), hysteresis-by-delay and acknowledgement.

Design (risk controls referenced in docs/IEC_62304_TRACEABILITY.md):

* **RC-01 persistence** - a condition must hold for ``onset_s[severity]`` before an alarm
  is raised, so a transient (<2-3 s) artefact never alarms.
* **RC-02 clear delay** - a condition must be absent for ``clear_s`` before an alarm
  clears or de-escalates, preventing chatter around a threshold.
* **RC-03 validity gating** - physiological alarms are *not evaluated* while their
  signal is invalid (lead-off, probe-off, low SQI); a technical alarm is raised
  instead. This avoids false asystole/brady alarms from a disconnected lead.
* **RC-04 acknowledgement** - acknowledging silences presentation but the alarm stays
  active until the condition clears; an escalation un-acknowledges it.

Time is supplied by the caller (``t`` in seconds), which keeps the engine
deterministic and replay-friendly.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..models import Alarm, AlarmEvent, PhysioMetrics, Severity

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Ladder:
    """Threshold ladder for one parameter. ``direction`` is 'low' (value < thr) or 'high'."""

    direction: str
    advisory: Optional[float] = None
    warning: Optional[float] = None
    critical: Optional[float] = None

    def severity(self, value: float) -> Severity:
        for sev, thr in (
            (Severity.CRITICAL, self.critical),
            (Severity.WARNING, self.warning),
            (Severity.ADVISORY, self.advisory),
        ):
            if thr is None:
                continue
            if (self.direction == "low" and value < thr) or (self.direction == "high" and value > thr):
                return sev
        return Severity.NONE


@dataclass
class AlarmLimits:
    """Default limits (editable; adult-like generic values for DEMONSTRATION only)."""

    hr_low: Ladder = Ladder("low", None, 50.0, 40.0)
    hr_high: Ladder = Ladder("high", None, 120.0, 150.0)
    spo2_low: Ladder = Ladder("low", 92.0, 90.0, 85.0)
    temp_high: Ladder = Ladder("high", 38.0, 39.0, 40.5)
    temp_low: Ladder = Ladder("low", None, 35.0, 33.0)
    nibp_sys_high: Ladder = Ladder("high", None, 180.0, 200.0)
    nibp_sys_low: Ladder = Ladder("low", None, 90.0, 70.0)
    sqi_min: float = 0.5
    # persistence before raising, by target severity (seconds of signal time)
    onset_s: dict[Severity, float] = field(
        default_factory=lambda: {Severity.ADVISORY: 5.0, Severity.WARNING: 5.0, Severity.CRITICAL: 3.0}
    )
    clear_s: float = 5.0
    technical_onset_s: float = 2.0
    technical_clear_s: float = 3.0
    stale_invalid_s: float = 30.0  # signal invalid this long -> physiological alarm is cleared


class _Channel:
    """Debounce state machine for one alarm code."""

    def __init__(self, code: str, technical: bool = False) -> None:
        self.code = code
        self.technical = technical
        self.active: Alarm | None = None
        self.cand_sev: Severity | None = None  # None = no pending transition
        self.cand_since = 0.0
        self.invalid_since: float | None = None


class AlarmEngine:
    """Evaluate :class:`PhysioMetrics` and manage the alarm lifecycle."""

    def __init__(self, limits: AlarmLimits | None = None) -> None:
        self.limits = limits or AlarmLimits()
        self.history: list[Alarm] = []
        self._channels: dict[str, _Channel] = {}
        self._next_id = 1

    # ----------------------------------------------------------------- public
    def update(self, t: float, m: PhysioMetrics) -> list[AlarmEvent]:
        """Advance the engine to time ``t`` with the latest metrics; return state changes."""
        L, events = self.limits, []
        if m.warming_up:
            return events

        ecg_ok = not m.lead_off and m.ecg_sqi >= L.sqi_min and m.hr_bpm is not None
        ppg_ok = not m.probe_off and m.ppg_sqi >= L.sqi_min and m.spo2_pct is not None

        # Technical alarms ---------------------------------------------------
        events += self._eval_technical(t, "LEAD_OFF", m.lead_off, Severity.WARNING, "ECG lead off / sensor disconnected")
        events += self._eval_technical(t, "SPO2_PROBE_OFF", m.probe_off, Severity.ADVISORY, "SpO2 probe off / no pulse signal")
        events += self._eval_technical(
            t, "ECG_LOW_SQI", m.ecg_ready and (not m.lead_off) and m.ecg_sqi < L.sqi_min, Severity.ADVISORY,
            f"ECG signal quality low ({m.ecg_sqi:.2f})", value=m.ecg_sqi,
        )
        events += self._eval_technical(
            t, "PPG_LOW_SQI", m.ppg_ready and (not m.probe_off) and m.ppg_sqi < L.sqi_min, Severity.ADVISORY,
            f"PPG signal quality low ({m.ppg_sqi:.2f})", value=m.ppg_sqi,
        )

        # Physiological alarms (gated on validity: RC-03) ---------------------
        hr, spo2 = m.hr_bpm, m.spo2_pct
        events += self._eval_phys(t, "HR_LOW", ecg_ok, hr, L.hr_low, lambda s, v: f"Bradycardia: HR {v:.0f} bpm")
        events += self._eval_phys(t, "HR_HIGH", ecg_ok, hr, L.hr_high, lambda s, v: f"Tachycardia: HR {v:.0f} bpm")
        events += self._eval_phys(t, "SPO2_LOW", ppg_ok, spo2, L.spo2_low, lambda s, v: f"Hypoxia: SpO2 {v:.0f} %")
        temp = m.temp_core_c
        events += self._eval_phys(t, "TEMP_HIGH", temp is not None, temp, L.temp_high, lambda s, v: f"High temperature {v:.1f} °C")
        events += self._eval_phys(t, "TEMP_LOW", temp is not None, temp, L.temp_low, lambda s, v: f"Low temperature {v:.1f} °C")
        sys_ = m.nibp_sys
        events += self._eval_phys(t, "NIBP_SYS_HIGH", sys_ is not None, sys_, L.nibp_sys_high, lambda s, v: f"High systolic BP {v:.0f} mmHg")
        events += self._eval_phys(t, "NIBP_SYS_LOW", sys_ is not None, sys_, L.nibp_sys_low, lambda s, v: f"Low systolic BP {v:.0f} mmHg")
        return events

    def active_alarms(self) -> list[Alarm]:
        """Active alarms, highest severity (then newest) first."""
        act = [c.active for c in self._channels.values() if c.active is not None]
        return sorted(act, key=lambda a: (-int(a.severity), -a.raised_at))

    def acknowledge(self, alarm_id: int, t: float) -> AlarmEvent | None:
        for a in self.active_alarms():
            if a.alarm_id == alarm_id and not a.acknowledged:
                a.acknowledged, a.acknowledged_at = True, t
                logger.info("Alarm %s acknowledged at t=%.1fs", a.code, t)
                return AlarmEvent("acknowledged", t, a.to_dict())
        return None

    def acknowledge_all(self, t: float) -> list[AlarmEvent]:
        out = [self.acknowledge(a.alarm_id, t) for a in self.active_alarms()]
        return [e for e in out if e]

    def reset(self) -> None:
        self.history.clear()
        self._channels.clear()
        self._next_id = 1

    # --------------------------------------------------------------- internals
    def _channel(self, code: str, technical: bool) -> _Channel:
        ch = self._channels.get(code)
        if ch is None:
            ch = self._channels[code] = _Channel(code, technical)
        return ch

    def _eval_technical(
        self, t: float, code: str, condition: bool, sev: Severity, message: str, value: float | None = None
    ) -> list[AlarmEvent]:
        ch = self._channel(code, True)
        desired = sev if condition else Severity.NONE
        return self._advance(
            ch, t, desired, message, value, self.limits.technical_onset_s, self.limits.technical_clear_s
        )

    def _eval_phys(
        self,
        t: float,
        code: str,
        valid: bool,
        value: float | None,
        ladder: Ladder,
        msg: Callable[[Severity, float], str],
    ) -> list[AlarmEvent]:
        ch = self._channel(code, False)
        if not valid or value is None:
            # RC-03: hold state while invalid; drop stale alarms after stale_invalid_s
            if ch.invalid_since is None:
                ch.invalid_since = t
            if ch.active is not None and t - ch.invalid_since >= self.limits.stale_invalid_s:
                return self._advance(ch, t, Severity.NONE, "", None, 0.0, 0.0)
            return []
        ch.invalid_since = None
        desired = ladder.severity(value)
        text = msg(desired, value) if desired != Severity.NONE else ""
        return self._advance(ch, t, desired, text, value, None, self.limits.clear_s)

    def _advance(
        self,
        ch: _Channel,
        t: float,
        desired: Severity,
        message: str,
        value: float | None,
        onset_override: float | None,
        clear_s: float,
    ) -> list[AlarmEvent]:
        cur = ch.active.severity if ch.active else Severity.NONE
        if desired == cur:
            ch.cand_sev = None
            if ch.active is not None and message:
                ch.active.value, ch.active.message = value, message  # keep text current
            return []
        if desired != ch.cand_sev:
            ch.cand_sev, ch.cand_since = desired, t
        rising = desired > cur
        if rising:
            delay = onset_override if onset_override is not None else self.limits.onset_s[desired]
        else:
            delay = clear_s
        if t - ch.cand_since < delay:
            return []
        ch.cand_sev = None
        return self._apply(ch, t, cur, desired, message, value, ch.cand_since if rising else None)

    def _apply(
        self, ch: _Channel, t: float, cur: Severity, new: Severity, message: str, value: float | None, since: float | None
    ) -> list[AlarmEvent]:
        if new == Severity.NONE:
            alarm = ch.active
            assert alarm is not None
            alarm.cleared_at = t
            ch.active = None
            logger.info("Alarm %s cleared at t=%.1fs", ch.code, t)
            return [AlarmEvent("cleared", t, alarm.to_dict())]
        if ch.active is None:
            alarm = Alarm(
                alarm_id=self._next_id,
                code=ch.code,
                severity=new,
                message=message,
                raised_at=t,
                condition_since=since if since is not None else t,
                technical=ch.technical,
                value=value,
                peak_severity=new,
            )
            self._next_id += 1
            ch.active = alarm
            self.history.append(alarm)
            logger.warning("ALARM %s [%s] raised at t=%.1fs: %s", ch.code, new.label, t, message)
            return [AlarmEvent("raised", t, alarm.to_dict())]
        alarm = ch.active
        alarm.severity, alarm.message, alarm.value = new, message or alarm.message, value
        alarm.peak_severity = max(alarm.peak_severity, new)
        if new > cur:
            alarm.acknowledged, alarm.acknowledged_at = False, None  # RC-04
            logger.warning("ALARM %s escalated to %s at t=%.1fs", ch.code, new.label, t)
            return [AlarmEvent("escalated", t, alarm.to_dict())]
        logger.info("Alarm %s de-escalated to %s at t=%.1fs", ch.code, new.label, t)
        return [AlarmEvent("deescalated", t, alarm.to_dict())]
