"""Framework-independent monitor session used by the Streamlit app (and tests).

A :class:`MonitorSession` pulls frames from a *source* (live simulator via the
transport layer, or a recorded replay), runs the analytics pipeline, keeps
bounded histories and publishes alarm events. Keeping this logic out of
``app.py`` makes the dashboard thin and the behaviour unit-testable.
"""

from __future__ import annotations

import json
import logging
import queue
from collections import deque
from typing import Any, Iterable, Protocol

import numpy as np

from ..analytics import AnalyticsPipeline, PipelineResult
from ..comms import Transport, alerts_topic, vitals_topic
from ..config import Settings
from ..edge_simulator import EventType, PatientSimulator, SimulatorConfig
from ..models import Alarm, VitalsFrame
from .reporting import ReportData

logger = logging.getLogger(__name__)

DISPLAY_SECONDS = 10.0


class FrameSource(Protocol):
    kind: str

    def next_frame(self) -> VitalsFrame | None: ...

    def close(self) -> None: ...


class LiveSource:
    """Simulator -> transport (publish) -> transport (subscribe) -> session.

    Frames travel through the real transport (MQTT or loopback), so JSON
    serialisation and topic routing are exercised on every step.
    """

    kind = "live"

    def __init__(self, sim: PatientSimulator, transport: Transport, topic_prefix: str = "devices",
                 rx_timeout_s: float = 2.0) -> None:
        self.sim = sim
        self.transport = transport
        self.device_id = sim.config.device_id
        self._topic = vitals_topic(self.device_id, topic_prefix)
        self._rx: queue.Queue[VitalsFrame] = queue.Queue()
        self._timeout = rx_timeout_s
        transport.subscriber.subscribe(self._topic, self._on_message)

    def _on_message(self, msg: Any) -> None:
        try:
            self._rx.put(VitalsFrame.from_dict(msg.json()))
        except Exception:
            logger.exception("Dropping malformed vitals message on %s", msg.topic)

    def next_frame(self) -> VitalsFrame | None:
        frame = self.sim.next_frame()
        self.transport.publisher.publish(self._topic, frame.to_dict())
        try:
            while True:
                rx = self._rx.get(timeout=self._timeout)
                if rx.seq == frame.seq:
                    return rx
        except queue.Empty:
            logger.warning("Frame %d not received via transport within %.1fs; using local copy",
                           frame.seq, self._timeout)
            return frame

    def close(self) -> None:
        self.transport.close()


class ReplaySource:
    """Iterates a recorded list of frames (for example a ``--out`` JSONL file)."""

    kind = "replay"

    def __init__(self, frames: Iterable[VitalsFrame]) -> None:
        self.frames = list(frames)
        self.index = 0

    @property
    def total(self) -> int:
        return len(self.frames)

    @property
    def finished(self) -> bool:
        return self.index >= len(self.frames)

    def next_frame(self) -> VitalsFrame | None:
        if self.finished:
            return None
        f = self.frames[self.index]
        self.index += 1
        return f

    def close(self) -> None:
        return None


def load_recording(text: str | bytes) -> list[VitalsFrame]:
    """Parse a JSONL recording produced by ``multipara-sim --out``."""
    if isinstance(text, bytes):
        text = text.decode("utf-8")
    frames = [VitalsFrame.from_dict(json.loads(line)) for line in text.splitlines() if line.strip()]
    if not frames:
        raise ValueError("Recording contains no frames")
    return frames


class MonitorSession:
    """Owns the analytics pipeline and all display / report state."""

    def __init__(self, source: FrameSource, device_id: str, settings: Settings | None = None,
                 pipeline: AnalyticsPipeline | None = None, alert_transport: Transport | None = None,
                 max_records: int = 900) -> None:
        self.source = source
        self.device_id = device_id
        self.settings = settings
        self.pipeline = pipeline or AnalyticsPipeline()
        self._alert_transport = alert_transport
        self._alert_topic = alerts_topic(device_id, settings.mqtt_topic_prefix if settings else "devices")
        self.paused = False
        self.frames: deque[VitalsFrame] = deque(maxlen=max_records)
        self.metrics: list[dict[str, Any]] = []
        self.alarm_events: list[dict[str, Any]] = []
        self.nibp_log: list[dict[str, Any]] = []
        self.latest: PipelineResult | None = None
        self.latest_diagnostic: dict[str, Any] | None = None
        self.time_s = 0.0
        self._ecg = np.empty(0)
        self._ppg = np.empty(0)
        self._ecg_fs = 250
        self._ppg_fs = 100
        self.bus_alerts: deque[dict[str, Any]] = deque(maxlen=200)
        if alert_transport is not None:
            alert_transport.subscriber.subscribe(self._alert_topic, lambda m: self.bus_alerts.append(m.json()))

    # --------------------------------------------------------------- factory
    @classmethod
    def live(cls, settings: Settings, transport: Transport, sim_config: SimulatorConfig | None = None) -> "MonitorSession":
        cfg = sim_config or SimulatorConfig(
            device_id=settings.device_id, seed=settings.seed, ecg_fs=settings.ecg_fs,
            ppg_fs=settings.ppg_fs, powerline_hz=settings.powerline_hz,
        )
        sim = PatientSimulator(cfg)
        src = LiveSource(sim, transport, settings.mqtt_topic_prefix)
        return cls(src, cfg.device_id, settings, alert_transport=transport)

    @classmethod
    def replay(cls, frames: Iterable[VitalsFrame], settings: Settings | None = None) -> "MonitorSession":
        frames = list(frames)
        return cls(ReplaySource(frames), frames[0].device_id, settings)

    # ------------------------------------------------------------------ props
    @property
    def sim(self) -> PatientSimulator | None:
        return self.source.sim if isinstance(self.source, LiveSource) else None

    @property
    def backend(self) -> str:
        return self.source.transport.backend if isinstance(self.source, LiveSource) else "replay"

    @property
    def finished(self) -> bool:
        return isinstance(self.source, ReplaySource) and self.source.finished

    # ---------------------------------------------------------------- control
    def step(self, n: int = 1) -> PipelineResult | None:
        """Advance ``n`` frames (no-op while paused or when a replay has ended)."""
        result = None
        for _ in range(n):
            if self.paused:
                break
            frame = self.source.next_frame()
            if frame is None:
                break
            result = self._ingest(frame)
        return result

    def inject(self, event: EventType | str, duration_s: float = 30.0) -> bool:
        """Inject a simulated event (live mode only)."""
        if self.sim is None:
            logger.warning("Cannot inject events during replay")
            return False
        self.sim.inject(event, duration_s)
        return True

    def trigger_nibp(self) -> None:
        if self.sim is not None:
            self.sim.trigger_nibp()

    def acknowledge(self, alarm_id: int) -> bool:
        ev = self.pipeline.alarms.acknowledge(alarm_id, self.time_s)
        if ev:
            self._record_events([ev])
        return ev is not None

    def acknowledge_all(self) -> int:
        evs = self.pipeline.alarms.acknowledge_all(self.time_s)
        self._record_events(evs)
        return len(evs)

    def active_alarms(self) -> list[Alarm]:
        return self.pipeline.alarms.active_alarms()

    def close(self) -> None:
        self.source.close()

    # ---------------------------------------------------------------- display
    def waveforms(self, seconds: float = 8.0) -> dict[str, np.ndarray]:
        """Most recent waveform window with time axes in seconds relative to 'now' (<= 0)."""
        ne, npp = int(seconds * self._ecg_fs), int(seconds * self._ppg_fs)
        ecg, ppg = self._ecg[-ne:], self._ppg[-npp:]
        return {
            "t_ecg": -(np.arange(ecg.size)[::-1]) / self._ecg_fs,
            "ecg": ecg,
            "t_ppg": -(np.arange(ppg.size)[::-1]) / self._ppg_fs,
            "ppg": ppg,
        }

    def report_data(self, extra_info: dict[str, Any] | None = None) -> ReportData:
        info = {"mode": self.source.kind, "transport": self.backend}
        if self.sim is not None:
            info["seed"] = self.sim.config.seed
        info.update(extra_info or {})
        return ReportData(
            device_id=self.device_id,
            metrics=list(self.metrics),
            alarms=[a.to_dict() for a in self.pipeline.alarms.history],
            nibp_log=list(self.nibp_log),
            diagnostics=self.latest_diagnostic,
            ecg_strip=self._ecg.tolist(),
            ecg_fs=self._ecg_fs,
            ppg_strip=self._ppg.tolist(),
            ppg_fs=self._ppg_fs,
            run_info=info,
        )

    # -------------------------------------------------------------- internals
    def _ingest(self, frame: VitalsFrame) -> PipelineResult:
        result = self.pipeline.process_frame(frame)
        self.time_s = frame.t_end
        self.frames.append(frame)
        self.metrics.append(result.metrics.to_dict())
        self.latest = result
        if result.diagnostics:
            self.latest_diagnostic = result.diagnostics[0].to_dict()
        if frame.nibp and (not self.nibp_log or self.nibp_log[-1]["t"] != frame.nibp["t"]):
            self.nibp_log.append(dict(frame.nibp))
        self._ecg_fs, self._ppg_fs = frame.ecg_fs, frame.ppg_fs
        self._ecg = self._tail(self._ecg, frame.ecg, frame.ecg_fs)
        self._ppg = self._tail(self._ppg, frame.ppg_ir, frame.ppg_fs)
        self._record_events(result.events)
        return result

    @staticmethod
    def _tail(buf: np.ndarray, new: list[float], fs: int) -> np.ndarray:
        out = np.concatenate([buf, np.asarray(new, float)])
        return out[-int(DISPLAY_SECONDS * fs):]

    def _record_events(self, events: list[Any]) -> None:
        for ev in events:
            d = ev.to_dict()
            self.alarm_events.append(d)
            if self._alert_transport is not None:
                try:
                    self._alert_transport.publisher.publish_alert(self.device_id, d)
                except Exception:
                    logger.exception("Failed to publish alert event")
