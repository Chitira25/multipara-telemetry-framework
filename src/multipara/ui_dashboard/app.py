"""Streamlit bedside monitor + clinician review dashboard.

Run::

    streamlit run src/multipara/ui_dashboard/app.py        # or: make dashboard

SIMULATED / NON-CLINICAL PROTOTYPE - synthetic data only.
"""

from __future__ import annotations

import sys
from pathlib import Path

try:  # allow `streamlit run` from a plain checkout without installing the package
    import multipara  # noqa: F401
except ImportError:  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import logging
import secrets

import numpy as np
import streamlit as st

from multipara import __version__
from multipara.comms import create_transport
from multipara.config import load_settings
from multipara.edge_simulator import EventType, SimulatorConfig
from multipara.logging_config import configure_logging
from multipara.models import DISCLAIMER, WATERMARK, Severity
from multipara.ui_dashboard import reporting
from multipara.ui_dashboard.state import MonitorSession, load_recording

logger = logging.getLogger("multipara.dashboard")

SEV_COLORS = {Severity.NONE: "#2a3340", Severity.ADVISORY: "#2f7fd0", Severity.WARNING: "#e0a800", Severity.CRITICAL: "#d62839"}
PARAM_CODES = {
    "hr": ("HR_LOW", "HR_HIGH"),
    "spo2": ("SPO2_LOW",),
    "nibp": ("NIBP_SYS_HIGH", "NIBP_SYS_LOW"),
    "temp": ("TEMP_HIGH", "TEMP_LOW"),
}
EVENT_BUTTONS = [
    ("Tachycardia", EventType.TACHYCARDIA), ("Bradycardia", EventType.BRADYCARDIA),
    ("SpO2 drop", EventType.SPO2_DROP), ("Motion artifact", EventType.MOTION),
    ("ECG lead-off", EventType.LEAD_OFF), ("SpO2 probe-off", EventType.PROBE_OFF),
    ("PVC burst", EventType.PVC_BURST), ("Fever", EventType.FEVER),
]

CSS = """
<style>
.wm-banner{background:#b00020;color:#fff;text-align:center;padding:.35rem;font-weight:800;letter-spacing:.08em;border-radius:4px}
.vcard{background:#0b0f14;border:3px solid #2a3340;border-radius:10px;padding:.5rem .9rem;min-height:128px}
.vcard .lbl{color:#9fb0c3;font-size:.85rem;letter-spacing:.08em;text-transform:uppercase}
.vcard .val{font-size:3.2rem;font-weight:800;line-height:1.1;font-variant-numeric:tabular-nums}
.vcard .unit{font-size:1rem;color:#9fb0c3;margin-left:.3rem}
.vcard .sub{color:#7f8fa3;font-size:.8rem}
.alarm{padding:.55rem .9rem;border-radius:6px;color:#fff;font-weight:700;margin-bottom:.3rem}
.alarm.ack{opacity:.55;text-decoration:line-through}
.alarm.critical{animation:blink 1s steps(2,start) infinite}
@keyframes blink{50%{filter:brightness(1.5)}}
.noalarm{padding:.5rem .9rem;border-radius:6px;background:#12301c;color:#a8e6b8}
</style>
"""


# ------------------------------------------------------------------ helpers
def _sev_for(session: MonitorSession, codes: tuple[str, ...]) -> Severity:
    sevs = [a.severity for a in session.active_alarms() if a.code in codes]
    return max(sevs, default=Severity.NONE)


def _card(label: str, value: str, unit: str, color: str, sev: Severity, sub: str = "") -> str:
    return (
        f"<div class='vcard' style='border-color:{SEV_COLORS[sev]}'><div class='lbl'>{label}</div>"
        f"<div class='val' style='color:{color}'>{value}<span class='unit'>{unit}</span></div>"
        f"<div class='sub'>{sub}</div></div>"
    )


def _fmt(v: float | None, nd: int = 0) -> str:
    return "--" if v is None else f"{v:.{nd}f}"


def _wave_chart(t: np.ndarray, y: np.ndarray, color: str, title: str, domain: tuple[float, float] | None):
    import altair as alt

    if t.size == 0:
        return None
    df = {"t": t.tolist(), "v": y.tolist()}
    scale = alt.Scale(domain=list(domain)) if domain else alt.Scale(zero=False)
    return (
        alt.Chart(alt.Data(values=[{"t": a, "v": b} for a, b in zip(df["t"], df["v"])]))
        .mark_line(color=color, strokeWidth=1.4)
        .encode(x=alt.X("t:Q", title="seconds", scale=alt.Scale(domain=[-8, 0])),
                y=alt.Y("v:Q", title=title, scale=scale))
        .properties(height=170, width="container")
    )


def render_monitor(session: MonitorSession, speed: int) -> None:
    if not session.paused and not session.finished:
        session.step(speed)
    res = session.latest
    if res is None:
        st.info("Waiting for data...")
        return
    m = res.metrics

    # ---- alarm banners
    alarms = session.active_alarms()
    if alarms:
        for a in alarms:
            c1, c2 = st.columns([6, 1])
            cls = f"alarm {a.severity.name.lower()}" + (" ack" if a.acknowledged else "")
            tag = "TECHNICAL" if a.technical else "PHYSIOLOGICAL"
            c1.markdown(
                f"<div class='{cls}' style='background:{SEV_COLORS[a.severity]}'>"
                f"{a.severity.label.upper()} &middot; {a.message} <small>({tag}, since {a.raised_at:.0f}s"
                f"{', acknowledged' if a.acknowledged else ''})</small></div>",
                unsafe_allow_html=True,
            )
            if not a.acknowledged:
                c2.button("Acknowledge", key=f"ack_{a.alarm_id}_{a.severity.name}", on_click=session.acknowledge, args=(a.alarm_id,))
        if len([a for a in alarms if not a.acknowledged]) > 1:
            st.button("Acknowledge all", on_click=session.acknowledge_all)
    else:
        st.markdown("<div class='noalarm'>No active alarms</div>", unsafe_allow_html=True)

    # ---- vital cards
    c = st.columns(4)
    hr_sev, sp_sev = _sev_for(session, PARAM_CODES["hr"]), _sev_for(session, PARAM_CODES["spo2"])
    nibp_sev, t_sev = _sev_for(session, PARAM_CODES["nibp"]), _sev_for(session, PARAM_CODES["temp"])
    hr_txt = "--" if (m.warming_up or m.lead_off or m.ecg_sqi < session.pipeline.alarms.limits.sqi_min) else _fmt(m.hr_bpm)
    sp_txt = "--" if (m.warming_up or m.probe_off or m.ppg_sqi < session.pipeline.alarms.limits.sqi_min) else _fmt(m.spo2_pct)
    nibp = f"{_fmt(m.nibp_sys)}/{_fmt(m.nibp_dia)}" if m.nibp_sys is not None else "--/--"
    c[0].markdown(_card("Heart rate", hr_txt, "bpm", "#39d353", hr_sev, f"ECG SQI {m.ecg_sqi:.2f}"), unsafe_allow_html=True)
    c[1].markdown(_card("SpO2", sp_txt, "%", "#4cc9f0", sp_sev, f"PR {_fmt(m.pulse_rate_bpm)} bpm &middot; PPG SQI {m.ppg_sqi:.2f}"), unsafe_allow_html=True)
    c[2].markdown(_card("NIBP", nibp, "mmHg", "#f4f4f4", nibp_sev, f"MAP {_fmt(m.nibp_map)}"), unsafe_allow_html=True)
    c[3].markdown(_card("Temp (core)", _fmt(m.temp_core_c, 1), "&deg;C", "#ffd166", t_sev, f"Skin {_fmt(m.temp_skin_c, 1)} &deg;C"), unsafe_allow_html=True)

    # ---- waveforms
    w = session.waveforms(8.0)
    ecg_chart = _wave_chart(w["t_ecg"], w["ecg"], "#39d353", "ECG II (mV)", (-1.0, 1.8))
    ppg_chart = _wave_chart(w["t_ppg"], w["ppg"], "#4cc9f0", "PPG IR (a.u.)", None)
    if ecg_chart is not None:
        st.altair_chart(ecg_chart)
        st.altair_chart(ppg_chart)

    if res.diagnostics:
        d = res.diagnostics[0]
        st.caption(f"Automated pattern (placeholder, not diagnostic): **{d.label}** - confidence {d.confidence:.2f}")
    st.caption(f"t = {session.time_s:.0f} s &middot; source: {session.source.kind} &middot; transport: {session.backend}")


# --------------------------------------------------------------------- main
def _new_live(settings, seed: int, hr: float, spo2: float, wander: bool, powerline: bool, pvc: float) -> MonitorSession:
    old = st.session_state.get("live")
    if old is not None:
        old.close()
    transport = create_transport(settings)
    device_id = settings.device_id + (f"-{secrets.token_hex(2)}" if transport.backend == "mqtt" else "")
    cfg = SimulatorConfig(
        device_id=device_id, seed=seed, ecg_fs=settings.ecg_fs, ppg_fs=settings.ppg_fs,
        powerline_hz=settings.powerline_hz, base_hr=hr, base_spo2=spo2,
        baseline_wander=wander, powerline=powerline, pvc_rate=pvc,
    )
    return MonitorSession.live(settings, transport, cfg)


def main() -> None:
    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)
    st.set_page_config(page_title="Multipara Monitor (SIMULATED)", page_icon=None, layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    st.markdown(f"<div class='wm-banner'>{WATERMARK} &mdash; synthetic data, not a medical device</div>", unsafe_allow_html=True)
    st.title("Bedside Monitor & Clinician Review")

    ss = st.session_state
    if "live" not in ss:
        ss.live = _new_live(settings, settings.seed, 72.0, 98.0, True, True, 0.0)
        ss.replay = None
        ss.report = None

    # ------------------------------------------------------------ sidebar
    with st.sidebar:
        st.header("Mode")
        mode = st.radio("Data source", ["Live simulated stream", "Replay"], label_visibility="collapsed")
        live: MonitorSession = ss.live

        if mode == "Live simulated stream":
            st.subheader("Simulation")
            seed = st.number_input("Seed", 0, 10_000_000, settings.seed, step=1)
            hr0 = st.slider("Baseline HR (bpm)", 40, 140, 72)
            spo20 = st.slider("Baseline SpO2 (%)", 90, 100, 98)
            wander = st.checkbox("Baseline wander", True)
            mains = st.checkbox(f"{settings.powerline_hz:.0f} Hz powerline noise", True)
            pvc = st.slider("PVC rate (per beat)", 0.0, 0.5, 0.0, 0.05)
            if st.button("Restart simulation"):
                ss.live = _new_live(settings, int(seed), float(hr0), float(spo20), wander, mains, float(pvc))
                live = ss.live
            st.subheader("Inject event")
            dur = st.slider("Duration (s)", 10, 90, 40, 5)
            cols = st.columns(2)
            for i, (label, ev) in enumerate(EVENT_BUTTONS):
                if cols[i % 2].button(label, key=f"ev_{ev.value}"):
                    live.inject(ev, dur)
            if st.button("Start NIBP cycle"):
                live.trigger_nibp()
            live.paused = st.toggle("Pause", live.paused)
            speed = 1
            session = live
        else:
            st.subheader("Replay")
            up = st.file_uploader("Recording (.jsonl from multipara-sim --out)", type=["jsonl", "txt"])
            c1, c2 = st.columns(2)
            if c1.button("Load upload", disabled=up is None):
                try:
                    ss.replay = MonitorSession.replay(load_recording(up.getvalue()), settings)
                except Exception as exc:
                    st.error(f"Could not load recording: {exc}")
            if c2.button("Replay live run", disabled=len(live.frames) < 10):
                ss.replay = MonitorSession.replay(list(live.frames), settings)
            session = ss.replay
            speed = int(st.select_slider("Speed (frames/tick)", [1, 2, 5, 10], 1))
            if session is not None:
                session.paused = st.toggle("Pause", session.paused)
                if st.button("Restart replay"):
                    ss.replay = MonitorSession.replay(session.source.frames, settings)
                    session = ss.replay
                st.progress(min(1.0, session.source.index / max(1, session.source.total)))

        st.divider()
        st.caption(f"v{__version__} - {DISCLAIMER}")

    # --------------------------------------------------------------- tabs
    tab_mon, tab_review = st.tabs(["Bedside monitor", "Clinician review & report"])

    with tab_mon:
        if session is None:
            st.info("Load a recording or replay the current live run from the sidebar.")
        else:
            run_every = None if (session.paused or session.finished) else 1.0
            st.fragment(run_every=run_every)(render_monitor)(session, speed)
            if session.finished:
                st.success("Replay finished.")

    with tab_review:
        review = session or live
        st.subheader("Trends")
        if review.metrics:
            import pandas as pd

            df = pd.DataFrame(review.metrics).set_index("t")
            st.line_chart(df[["hr_bpm", "pulse_rate_bpm", "spo2_pct"]])
            st.line_chart(df[["temp_core_c", "temp_skin_c"]])
        else:
            st.info("No data yet - open the monitor tab to start streaming.")
        st.subheader("Alarm event log")
        if review.alarm_events:
            import pandas as pd

            rows = [{"t (s)": e["t"], "event": e["kind"], "code": e["alarm"]["code"],
                     "severity": e["alarm"]["severity"], "message": e["alarm"]["message"]} for e in review.alarm_events]
            st.dataframe(pd.DataFrame(rows), hide_index=True)
        else:
            st.caption("No alarm events yet.")

        st.subheader("Summary report")
        if st.button("Generate report snapshot", disabled=not review.metrics):
            data = review.report_data()
            bundle = {
                "json": reporting.to_json(data), "csv": reporting.to_csv(data),
                "md": reporting.to_markdown(data), "html": reporting.to_html(data),
            }
            try:
                bundle["pdf"] = reporting.to_pdf(data)
            except ImportError:
                bundle["pdf"] = None
            ss.report = bundle
        rep = ss.report
        if rep:
            d = st.columns(5)
            d[0].download_button("JSON", rep["json"], "monitoring_summary.json", "application/json")
            d[1].download_button("CSV", rep["csv"], "monitoring_trends.csv", "text/csv")
            d[2].download_button("Markdown", rep["md"], "monitoring_summary.md", "text/markdown")
            d[3].download_button("HTML", rep["html"], "monitoring_summary.html", "text/html")
            if rep["pdf"]:
                d[4].download_button("PDF", rep["pdf"], "monitoring_summary.pdf", "application/pdf")
            else:
                d[4].caption("PDF needs `pip install reportlab`")
            with st.expander("Preview (Markdown)"):
                st.markdown(rep["md"])


main()
