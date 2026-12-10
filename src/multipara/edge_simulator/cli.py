"""Command-line edge simulator: stream (or record) synthetic multipara frames.

Examples::

    python -m multipara.edge_simulator.cli --duration 60 --seed 7 --out recordings/run.jsonl
    python -m multipara.edge_simulator.cli --duration 120 --transport mqtt --realtime \\
        --event tachycardia@30:40 --event lead_off@90:10
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from ..comms import create_transport, vitals_topic
from ..config import load_settings
from ..logging_config import configure_logging
from .device import EventType, PatientSimulator, SimulatorConfig

logger = logging.getLogger("multipara.edge_simulator")


def parse_event(spec: str) -> tuple[EventType, float, float]:
    """Parse ``name@start:duration`` (seconds), e.g. ``tachycardia@30:45``."""
    try:
        name, rest = spec.split("@", 1)
        start, dur = rest.split(":", 1)
        return EventType.parse(name), float(start), float(dur)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Bad event {spec!r}: expected name@start_s:duration_s ({exc})"
        ) from exc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="SIMULATED multipara edge device (synthetic data, not a medical device)."
    )
    p.add_argument("--seed", type=int, default=None, help="RNG seed (default: SIM_SEED or 42)")
    p.add_argument("--duration", type=float, default=60.0, help="seconds of data to generate")
    p.add_argument("--device-id", default=None)
    p.add_argument("--hr", type=float, default=72.0, help="baseline heart rate (bpm)")
    p.add_argument("--spo2", type=float, default=98.0, help="baseline SpO2 (%%)")
    p.add_argument("--pvc-rate", type=float, default=0.0, help="per-beat PVC probability [0-1]")
    p.add_argument("--no-baseline-wander", action="store_true")
    p.add_argument("--no-powerline", action="store_true")
    p.add_argument("--images", action="store_true", help="emit synthetic image metadata payloads")
    p.add_argument("--event", action="append", type=parse_event, default=[], metavar="NAME@START:DUR")
    p.add_argument("--transport", choices=["auto", "mqtt", "loopback"], default=None)
    p.add_argument("--realtime", action="store_true", help="sleep so frames are emitted at wall-clock rate")
    p.add_argument("--out", type=Path, default=None, help="also write frames to this JSONL file")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = load_settings()
    configure_logging(settings.log_level, settings.log_json)

    cfg = SimulatorConfig(
        device_id=args.device_id or settings.device_id,
        seed=settings.seed if args.seed is None else args.seed,
        ecg_fs=settings.ecg_fs,
        ppg_fs=settings.ppg_fs,
        base_hr=args.hr,
        base_spo2=args.spo2,
        pvc_rate=args.pvc_rate,
        baseline_wander=not args.no_baseline_wander,
        powerline=not args.no_powerline,
        powerline_hz=settings.powerline_hz,
        include_images=args.images,
    )
    sim = PatientSimulator(cfg)
    for ev, start, dur in args.event:
        sim.schedule(ev, start, dur)

    if args.transport:
        from dataclasses import replace

        settings = replace(settings, transport=args.transport)
    transport = create_transport(settings)
    topic = vitals_topic(cfg.device_id, settings.mqtt_topic_prefix)
    logger.info("Simulator %s seed=%d -> %s via %s", cfg.device_id, cfg.seed, topic, transport.backend)

    out = None
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        out = args.out.open("w", encoding="utf-8")
    n_frames = int(round(args.duration / cfg.frame_s))
    started = time.monotonic()
    try:
        for i in range(n_frames):
            frame = sim.next_frame()
            transport.publisher.publish(topic, frame.to_dict())
            if out:
                out.write(frame.to_json() + "\n")
            if args.realtime:
                delay = started + (i + 1) * cfg.frame_s - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
        logger.info("Emitted %d frames (%.0f s of signal)", n_frames, args.duration)
    except KeyboardInterrupt:
        logger.info("Interrupted")
    finally:
        if out:
            out.close()
            logger.info("Recording written to %s", args.out)
        transport.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
