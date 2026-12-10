"""End-to-end headless demo: simulator -> transport -> analytics -> alarms -> reports.

Runs entirely in-process on the loopback transport by default (no broker needed)::

    python -m multipara.demo --duration 90 --seed 7 \\
        --event tachycardia@25:35 --event lead_off@70:12 --out-dir reports
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import replace
from pathlib import Path

from .comms import create_transport
from .config import load_settings
from .edge_simulator import SimulatorConfig
from .edge_simulator.cli import parse_event
from .logging_config import configure_logging
from .models import WATERMARK
from .ui_dashboard import reporting
from .ui_dashboard.state import MonitorSession

logger = logging.getLogger("multipara.demo")


def run_demo(duration_s: int, seed: int, events: list, out_dir: Path | None, transport_kind: str | None) -> MonitorSession:
    settings = load_settings()
    if transport_kind:
        settings = replace(settings, transport=transport_kind)
    transport = create_transport(settings)
    cfg = SimulatorConfig(device_id=settings.device_id, seed=seed, ecg_fs=settings.ecg_fs, ppg_fs=settings.ppg_fs,
                          powerline_hz=settings.powerline_hz)
    session = MonitorSession.live(settings, transport, cfg)
    for ev, start, dur in events:
        session.sim.schedule(ev, start, dur)  # type: ignore[union-attr]
    logger.info("Demo start: %d s, seed=%d, transport=%s (%s)", duration_s, seed, transport.backend, transport.detail)

    for _ in range(duration_s):
        res = session.step()
        if res is None:
            break
        for e in res.events:
            logger.info("t=%3.0fs  %-12s %-16s %s", e.t, e.kind.upper(), e.alarm["code"], e.alarm["message"])

    data = session.report_data({"scenario": ", ".join(f"{e[0].value}@{e[1]:g}:{e[2]:g}" for e in events) or "baseline"})
    summary = reporting.summarize(data)
    logger.info("Done. alarms=%d  HR mean=%s  SpO2 mean=%s  bus alerts=%d", summary["alarm_total"],
                summary["stats"]["hr_bpm"]["mean"], summary["stats"]["spo2_pct"]["mean"], len(session.bus_alerts))

    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "summary.json").write_text(reporting.to_json(data), encoding="utf-8")
        (out_dir / "trends.csv").write_text(reporting.to_csv(data), encoding="utf-8")
        (out_dir / "summary.md").write_text(reporting.to_markdown(data), encoding="utf-8")
        (out_dir / "summary.html").write_text(reporting.to_html(data), encoding="utf-8")
        try:
            (out_dir / "summary.pdf").write_bytes(reporting.to_pdf(data))
        except ImportError:
            logger.warning("reportlab not installed; skipping PDF")
        logger.info("Reports written to %s (%s)", out_dir, WATERMARK)
    session.close()
    return session


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="SIMULATED end-to-end monitoring demo (not a medical device).")
    p.add_argument("--duration", type=int, default=90)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--event", action="append", type=parse_event, default=[], metavar="NAME@START:DUR")
    p.add_argument("--out-dir", type=Path, default=None)
    p.add_argument("--transport", choices=["auto", "mqtt", "loopback"], default="loopback")
    args = p.parse_args(argv)
    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)
    run_demo(args.duration, args.seed, args.event, args.out_dir, args.transport)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
