# Architecture

> SIMULATED / NON-CLINICAL PROTOTYPE - synthetic data only.

## Layers and contracts

```mermaid
flowchart LR
  subgraph Edge["edge_simulator"]
    SIM[PatientSimulator<br/>ECG/PPG/NIBP/Temp/Image]
  end
  subgraph Transport["comms"]
    PUB[TelemetryPublisher]
    BUS{{MQTT broker<br/>or Loopback}}
    SUB[TelemetrySubscriber]
    HTTP[HTTP / WS / gRPC adapter]
  end
  subgraph Analytics["analytics"]
    PIPE[AnalyticsPipeline<br/>filters - R-peaks - SpO2 - SQI]
    ALM[AlarmEngine<br/>debounce - gating - ack]
    DX[DiagnosticAnalyzer plug-ins]
  end
  subgraph UI["ui_dashboard"]
    SESS[MonitorSession]
    APP[Streamlit app]
    REP[reporting<br/>JSON CSV MD HTML PDF]
  end
  SIM -- VitalsFrame JSON --> PUB --> BUS --> SUB --> SESS
  PUB -.-> HTTP
  SESS --> PIPE --> ALM
  PIPE --> DX
  ALM -- AlarmEvent --> SESS
  SESS -- devices/ID/alerts --> BUS
  SESS --> APP
  SESS --> REP
```

| Contract | Defined in | Consumers |
|---|---|---|
| `VitalsFrame` (schema `multipara.vitals.v1`) | `models.py` | simulator -> comms -> analytics |
| `PhysioMetrics` | `models.py` | analytics -> alarms, UI, reports |
| `Alarm` / `AlarmEvent` | `models.py` | alarm engine -> UI, alerts topic |
| `TelemetryPublisher` / `TelemetrySubscriber` | `comms/base.py` | every transport |
| `DiagnosticAnalyzer.analyze(SignalWindow)` | `analytics/diagnostics.py` | pipeline plug-ins |

## Extension points

- **New transport**: subclass `TelemetryPublisher`/`TelemetrySubscriber`, wire it in `comms/factory.py`.
- **New analyzer (PyTorch/TensorFlow/OpenCV)**: subclass `DiagnosticAnalyzer`; recipes in `analytics/diagnostics.py`.
- **New alarm**: add a ladder to `AlarmLimits` and an `_eval_phys` call in `AlarmEngine.update`.
- **Real device source**: implement the `FrameSource` protocol in `ui_dashboard/state.py` (`next_frame`, `close`).
- **Schema change**: bump `VITALS_SCHEMA`, keep `from_dict` tolerant of unknown fields.

## Time and determinism

The simulator is the only source of randomness (`numpy.random.Generator(seed)`), and all analytics take time from
the frame (`t_end`), never from the wall clock - so replay and tests are exactly reproducible.
