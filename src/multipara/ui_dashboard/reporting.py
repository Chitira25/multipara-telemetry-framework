"""Session summary reports: JSON, CSV, Markdown, HTML and (optional) PDF.

Every format carries the **SIMULATED / NON-CLINICAL PROTOTYPE** watermark and the
disclaimer from :mod:`multipara.models`. This module has no Streamlit dependency
so it can be unit-tested and used from the CLI.
"""

from __future__ import annotations

import csv
import html
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np

from .. import __version__
from ..models import DISCLAIMER, WATERMARK

METRIC_COLUMNS = [
    "t", "hr_bpm", "ecg_sqi", "spo2_pct", "pulse_rate_bpm", "ppg_sqi", "perfusion_index_pct",
    "temp_core_c", "temp_skin_c", "nibp_sys", "nibp_dia", "nibp_map", "lead_off", "probe_off",
]
_STAT_FIELDS = [
    ("hr_bpm", "Heart rate", "bpm"),
    ("spo2_pct", "SpO2", "%"),
    ("pulse_rate_bpm", "Pulse rate", "bpm"),
    ("temp_core_c", "Core temperature", "°C"),
    ("temp_skin_c", "Skin temperature", "°C"),
]


@dataclass
class ReportData:
    device_id: str
    metrics: list[dict[str, Any]]
    alarms: list[dict[str, Any]]
    nibp_log: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: dict[str, Any] | None = None
    ecg_strip: list[float] = field(default_factory=list)
    ecg_fs: int = 250
    ppg_strip: list[float] = field(default_factory=list)
    ppg_fs: int = 100
    run_info: dict[str, Any] = field(default_factory=dict)
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))


# ------------------------------------------------------------------ summary
def _stat(values: list[float | None]) -> dict[str, float | int | None]:
    arr = np.array([v for v in values if v is not None], dtype=float)
    if arr.size == 0:
        return {"n": 0, "min": None, "max": None, "mean": None}
    return {"n": int(arr.size), "min": round(float(arr.min()), 2), "max": round(float(arr.max()), 2),
            "mean": round(float(arr.mean()), 2)}


def summarize(data: ReportData) -> dict[str, Any]:
    """Aggregate statistics used by all report formats."""
    valid = [m for m in data.metrics if not m.get("warming_up", False)]
    t = [m["t"] for m in data.metrics]
    by_sev: dict[str, int] = {}
    by_code: dict[str, int] = {}
    for a in data.alarms:
        by_sev[a["peak_severity"]] = by_sev.get(a["peak_severity"], 0) + 1
        by_code[a["code"]] = by_code.get(a["code"], 0) + 1
    return {
        "duration_s": round(max(t) - min(t), 1) if t else 0.0,
        "samples": len(data.metrics),
        "stats": {k: _stat([m.get(k) for m in valid]) for k, _, _ in _STAT_FIELDS},
        "alarm_total": len(data.alarms),
        "alarm_by_severity": by_sev,
        "alarm_by_code": by_code,
        "alarms_unacknowledged": sum(1 for a in data.alarms if not a["acknowledged"]),
        "alarms_still_active": sum(1 for a in data.alarms if a["active"]),
    }


def build_report_dict(data: ReportData) -> dict[str, Any]:
    return {
        "watermark": WATERMARK,
        "disclaimer": DISCLAIMER,
        "software_version": __version__,
        "generated_at": data.generated_at,
        "device_id": data.device_id,
        "run_info": data.run_info,
        "summary": summarize(data),
        "alarms": data.alarms,
        "nibp_log": data.nibp_log,
        "latest_diagnostic": data.diagnostics,
        "metrics": data.metrics,
    }


# ----------------------------------------------------------------- formats
def to_json(data: ReportData, indent: int | None = 2) -> str:
    return json.dumps(build_report_dict(data), indent=indent, default=str)


def to_csv(data: ReportData) -> str:
    buf = io.StringIO()
    buf.write(f"# {WATERMARK} - synthetic data, not for clinical use\n")
    w = csv.writer(buf)
    w.writerow(METRIC_COLUMNS)
    for m in data.metrics:
        w.writerow([_fmt(m.get(c)) for c in METRIC_COLUMNS])
    return buf.getvalue()


def _fmt(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, float):
        return round(v, 3)
    return v


def _mmss(t: float | None) -> str:
    if t is None:
        return "-"
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


def _stat_rows(summary: dict[str, Any]) -> list[tuple[str, str, str, str, str]]:
    rows = []
    for key, label, unit in _STAT_FIELDS:
        s = summary["stats"][key]
        if s["n"]:
            rows.append((f"{label} ({unit})", f"{s['min']:g}", f"{s['mean']:g}", f"{s['max']:g}", str(s["n"])))
        else:
            rows.append((f"{label} ({unit})", "-", "-", "-", "0"))
    return rows


def to_markdown(data: ReportData) -> str:
    s = summarize(data)
    lines = [
        f"> **{WATERMARK}**",
        "",
        "# Simulated Patient Monitoring Summary",
        "",
        f"- **Device:** `{data.device_id}`",
        f"- **Generated:** {data.generated_at}",
        f"- **Software version:** {__version__}",
        f"- **Monitored duration:** {s['duration_s']:.0f} s ({s['samples']} one-second records)",
    ]
    for k, v in data.run_info.items():
        lines.append(f"- **{k.replace('_', ' ').capitalize()}:** {v}")
    lines += ["", "## Vital sign statistics", "", "| Parameter | Min | Mean | Max | N |", "|---|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in _stat_rows(s)]
    lines += ["", "## NIBP measurements", ""]
    if data.nibp_log:
        lines += ["| Time | Systolic | Diastolic | MAP |", "|---|---|---|---|"]
        lines += [f"| {_mmss(n.get('t'))} | {n.get('sys'):g} | {n.get('dia'):g} | {n.get('map'):g} |" for n in data.nibp_log]
    else:
        lines.append("_No NIBP cycles recorded._")
    lines += ["", "## Alarm summary", ""]
    if data.alarms:
        sev = ", ".join(f"{k}: {v}" for k, v in s["alarm_by_severity"].items())
        lines += [f"Total alarms: **{s['alarm_total']}** ({sev}); still active: {s['alarms_still_active']}; "
                  f"unacknowledged: {s['alarms_unacknowledged']}.", "",
                  "| # | Code | Peak severity | Raised | Cleared | Ack | Message |", "|---|---|---|---|---|---|---|"]
        for a in data.alarms:
            lines.append(
                f"| {a['alarm_id']} | {a['code']} | {a['peak_severity'].capitalize()} | {_mmss(a['raised_at'])} | "
                f"{_mmss(a['cleared_at'])} | {'yes' if a['acknowledged'] else 'no'} | {a['message']} |"
            )
    else:
        lines.append("_No alarms during this session._")
    if data.diagnostics:
        d = data.diagnostics
        lines += ["", "## Automated analysis (placeholder)", "",
                  f"- **{d['label']}** (confidence {d['confidence']:.2f}, analyzer `{d['analyzer']}`)",
                  f"- _{d['note']}_"]
    lines += ["", "---", f"**{WATERMARK}**", "", f"_{DISCLAIMER}_", ""]
    return "\n".join(lines)


def _svg_strip(samples: list[float], fs: int, seconds: float, color: str, w: int = 760, h: int = 110) -> str:
    n = int(seconds * fs)
    x = np.asarray(samples[-n:], dtype=float)
    if x.size < 2:
        return ""
    lo, hi = float(np.percentile(x, 0.5)), float(np.percentile(x, 99.5))
    span = (hi - lo) or 1.0
    xs = np.linspace(0, w, x.size)
    ys = h - 8 - (np.clip(x, lo, hi) - lo) / span * (h - 16)
    pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in zip(xs, ys))
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" role="img">'
            f'<rect width="{w}" height="{h}" fill="#fafafa" stroke="#ccc"/>'
            f'<polyline fill="none" stroke="{color}" stroke-width="1.3" points="{pts}"/></svg>')


def to_html(data: ReportData) -> str:
    s = summarize(data)
    e = html.escape
    stat_rows = "".join(
        f"<tr><td>{e(a)}</td><td>{b}</td><td>{c}</td><td>{d}</td><td>{n}</td></tr>" for a, b, c, d, n in _stat_rows(s)
    )
    alarm_rows = "".join(
        f"<tr class='sev-{e(a['peak_severity'].lower())}'><td>{a['alarm_id']}</td><td>{e(a['code'])}</td>"
        f"<td>{e(a['peak_severity'].capitalize())}</td><td>{_mmss(a['raised_at'])}</td><td>{_mmss(a['cleared_at'])}</td>"
        f"<td>{'yes' if a['acknowledged'] else 'no'}</td><td>{e(a['message'])}</td></tr>"
        for a in data.alarms
    ) or "<tr><td colspan='7'><em>No alarms during this session.</em></td></tr>"
    nibp_rows = "".join(
        f"<tr><td>{_mmss(n.get('t'))}</td><td>{n.get('sys'):g}</td><td>{n.get('dia'):g}</td><td>{n.get('map'):g}</td></tr>"
        for n in data.nibp_log
    ) or "<tr><td colspan='4'><em>No NIBP cycles recorded.</em></td></tr>"
    diag = ""
    if data.diagnostics:
        d = data.diagnostics
        diag = (f"<h2>Automated analysis (placeholder)</h2><p><strong>{e(d['label'])}</strong> "
                f"(confidence {d['confidence']:.2f}, analyzer <code>{e(d['analyzer'])}</code>)<br><em>{e(d['note'])}</em></p>")
    ecg = _svg_strip(data.ecg_strip, data.ecg_fs, 8, "#0a7d2c")
    ppg = _svg_strip(data.ppg_strip, data.ppg_fs, 8, "#1c5fd1")
    strips = ""
    if ecg:
        strips = f"<h2>Last 8 s waveforms (synthetic)</h2><p>ECG (lead II style)</p>{ecg}<p>PPG (IR)</p>{ppg}"
    info = "".join(f"<li><strong>{e(k.replace('_', ' ').capitalize())}:</strong> {e(str(v))}</li>" for k, v in data.run_info.items())
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{e(WATERMARK)} - Monitoring Summary</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#1b1b1b;position:relative}}
.banner{{background:#b00020;color:#fff;text-align:center;padding:.6rem;font-weight:700;letter-spacing:.06em}}
body::before{{content:"{e(WATERMARK)}";position:fixed;top:45%;left:50%;transform:translate(-50%,-50%) rotate(-28deg);
 font-size:3.2rem;font-weight:800;color:rgba(176,0,32,.10);white-space:nowrap;pointer-events:none;z-index:0}}
table{{border-collapse:collapse;width:100%;margin:.5rem 0 1.2rem}}th,td{{border:1px solid #ccc;padding:.35rem .5rem;text-align:left;font-size:.92rem}}
th{{background:#f0f0f0}}.sev-critical td{{background:#fde7ea}}.sev-warning td{{background:#fff4d6}}.sev-advisory td{{background:#eef6ff}}
footer{{margin-top:2rem;font-size:.85rem;color:#444}}
</style></head><body>
<div class="banner">{e(WATERMARK)}</div>
<h1>Simulated Patient Monitoring Summary</h1>
<ul><li><strong>Device:</strong> <code>{e(data.device_id)}</code></li><li><strong>Generated:</strong> {e(data.generated_at)}</li>
<li><strong>Software version:</strong> {__version__}</li>
<li><strong>Monitored duration:</strong> {s['duration_s']:.0f} s ({s['samples']} records)</li>{info}</ul>
<h2>Vital sign statistics</h2>
<table><tr><th>Parameter</th><th>Min</th><th>Mean</th><th>Max</th><th>N</th></tr>{stat_rows}</table>
<h2>NIBP measurements</h2><table><tr><th>Time</th><th>Systolic</th><th>Diastolic</th><th>MAP</th></tr>{nibp_rows}</table>
<h2>Alarm summary</h2><p>Total: <strong>{s['alarm_total']}</strong> &middot; still active: {s['alarms_still_active']} &middot; unacknowledged: {s['alarms_unacknowledged']}</p>
<table><tr><th>#</th><th>Code</th><th>Peak severity</th><th>Raised</th><th>Cleared</th><th>Ack</th><th>Message</th></tr>{alarm_rows}</table>
{diag}{strips}
<footer><strong>{e(WATERMARK)}</strong><br>{e(DISCLAIMER)}</footer></body></html>"""


def to_pdf(data: ReportData) -> bytes:
    """Render a watermarked PDF. Requires the optional ``reportlab`` dependency."""
    try:
        from reportlab.graphics.shapes import Drawing, PolyLine, Rect
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError as exc:  # pragma: no cover - exercised only without reportlab
        raise ImportError("PDF export needs reportlab: pip install reportlab") from exc

    s = summarize(data)
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)

    def on_page(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFillColor(colors.Color(0.69, 0, 0.13, alpha=0.10))
        canvas.setFont("Helvetica-Bold", 34)
        canvas.translate(A4[0] / 2, A4[1] / 2)
        canvas.rotate(35)
        canvas.drawCentredString(0, 0, WATERMARK)
        canvas.restoreState()
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8)
        canvas.setFillColor(colors.HexColor("#b00020"))
        canvas.drawCentredString(A4[0] / 2, 10 * mm, f"{WATERMARK}  |  page {doc.page}")
        canvas.restoreState()

    def table(rows: list[list[str]], widths: list[float] | None = None) -> Table:
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return t

    def strip(samples: list[float], fs: int, color: Any) -> Drawing:
        w, h = 175 * mm, 28 * mm
        d = Drawing(w, h)
        d.add(Rect(0, 0, w, h, strokeColor=colors.lightgrey, fillColor=colors.HexColor("#fafafa")))
        x = np.asarray(samples[-8 * fs:], dtype=float)
        if x.size > 2:
            lo, hi = float(np.percentile(x, 0.5)), float(np.percentile(x, 99.5))
            span = (hi - lo) or 1.0
            pts: list[float] = []
            for i, v in enumerate(x):
                pts += [i / (x.size - 1) * w, 2 * mm + (min(max(v, lo), hi) - lo) / span * (h - 4 * mm)]
            d.add(PolyLine(pts, strokeColor=color, strokeWidth=0.8))
        return d

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=18 * mm, title=f"{WATERMARK} - Monitoring Summary")
    story: list[Any] = [
        Paragraph(f"<font color='#b00020'><b>{html.escape(WATERMARK)}</b></font>", styles["Heading3"]),
        Paragraph("Simulated Patient Monitoring Summary", styles["Title"]),
        Paragraph(f"Device: <b>{html.escape(data.device_id)}</b> &nbsp; Generated: {html.escape(data.generated_at)} &nbsp; "
                  f"Version: {__version__} &nbsp; Duration: {s['duration_s']:.0f} s", styles["BodyText"]),
        Spacer(1, 4 * mm),
        Paragraph("Vital sign statistics", styles["Heading2"]),
        table([["Parameter", "Min", "Mean", "Max", "N"]] + [list(r) for r in _stat_rows(s)]),
        Paragraph("NIBP measurements", styles["Heading2"]),
    ]
    story.append(table([["Time", "Systolic", "Diastolic", "MAP"]] + [
        [_mmss(n.get("t")), f"{n.get('sys'):g}", f"{n.get('dia'):g}", f"{n.get('map'):g}"] for n in data.nibp_log
    ]) if data.nibp_log else Paragraph("No NIBP cycles recorded.", styles["BodyText"]))
    story.append(Paragraph("Alarm summary", styles["Heading2"]))
    story.append(Paragraph(f"Total {s['alarm_total']}; still active {s['alarms_still_active']}; "
                           f"unacknowledged {s['alarms_unacknowledged']}.", styles["BodyText"]))
    if data.alarms:
        rows = [["#", "Code", "Peak", "Raised", "Cleared", "Ack", "Message"]]
        for a in data.alarms:
            rows.append([str(a["alarm_id"]), a["code"], a["peak_severity"].capitalize(), _mmss(a["raised_at"]),
                         _mmss(a["cleared_at"]), "yes" if a["acknowledged"] else "no", Paragraph(html.escape(a["message"]), small)])
        story.append(table(rows, [8 * mm, 32 * mm, 20 * mm, 16 * mm, 16 * mm, 10 * mm, 78 * mm]))
    if data.diagnostics:
        d = data.diagnostics
        story += [Paragraph("Automated analysis (placeholder)", styles["Heading2"]),
                  Paragraph(f"<b>{html.escape(d['label'])}</b> (confidence {d['confidence']:.2f}). "
                            f"<i>{html.escape(d['note'])}</i>", styles["BodyText"])]
    if data.ecg_strip:
        story += [Paragraph("Last 8 s waveforms (synthetic)", styles["Heading2"]),
                  strip(data.ecg_strip, data.ecg_fs, colors.HexColor("#0a7d2c")), Spacer(1, 3 * mm),
                  strip(data.ppg_strip, data.ppg_fs, colors.HexColor("#1c5fd1"))]
    story += [Spacer(1, 6 * mm), Paragraph(f"<i>{html.escape(DISCLAIMER)}</i>", small)]
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
