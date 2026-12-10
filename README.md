# multipara-telemetry-framework

> ## ⚠️ SIMULATED / NON-CLINICAL PROTOTYPE
> All data in this repository is **synthetic**. This software is an engineering and research
> demonstration. It is **not a cleared, approved or certified medical device** and must **not** be
> used for diagnosis, monitoring, treatment or any decision about real patients.

A modular Python prototype of a layered medical-device software stack: simulated bedside
multiparameter monitor (ECG, PPG/SpO2, NIBP, temperature, optional imaging metadata) -> telemetry
transport (MQTT with in-memory fallback) -> signal analytics and alarm logic -> Streamlit bedside
dashboard and watermarked reports -> verification and IEC 62304-style traceability.

## Architecture

```
 edge_simulator          comms                       analytics                    ui_dashboard
┌───────────────┐   ┌──────────────────────┐   ┌────────────────────────┐   ┌──────────────────────┐
│ PatientSim    │   │ TelemetryPublisher   │   │ filters (notch/BP)     │   │ MonitorSession       │
│  ECG  PPG     │──▶│  MQTT │ Loopback │   │──▶│ R-peaks / HR           │──▶│ Streamlit app.py     │
│  NIBP Temp    │   │  HTTP │ WS/gRPC* │   │   │ SpO2 / PR / SQI        │   │  waveforms, cards,   │
│  Image meta   │   │ TelemetrySubscriber  │   │ AlarmEngine (debounce, │   │  alarms + ack,       │
│  events/seed  │   │ topics: devices/{id}/│   │  gating, ack)          │   │  inject / replay     │
└───────────────┘   │  vitals alerts images│   │ DiagnosticAnalyzer hook│   │ reports JSON CSV MD  │
                    └──────────────────────┘   └────────────────────────┘   │  HTML PDF            │
                       * stubs                                              └──────────────────────┘
                                   regulatory_and_testing/  +  docs/IEC_62304_TRACEABILITY.md
```

A Mermaid version with the data contracts and extension points is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Repository layout

```
src/multipara/
  models.py  config.py  logging_config.py  demo.py
  edge_simulator/   ecg.py ppg.py imaging.py device.py cli.py
  comms/            base.py loopback.py mqtt.py http_stub.py factory.py
  analytics/        filters.py ecg.py spo2.py sqi.py alarms.py diagnostics.py pipeline.py
  ui_dashboard/     state.py reporting.py app.py
regulatory_and_testing/tests/   pytest suite (123 tests)
docs/                           IEC_62304_TRACEABILITY.md, ARCHITECTURE.md
docker/ Dockerfile docker-compose.yml Makefile pyproject.toml .env.example
```

## Quickstart (no broker needed)

Requires Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate
make install-dev            # or: pip install -e ".[all]"

make test                   # run the verification suite
make demo                   # headless end-to-end run; writes reports/ (JSON, CSV, MD, HTML, PDF)
make dashboard              # Streamlit bedside monitor at http://localhost:8501
```

Without a broker the framework automatically uses the **in-memory loopback transport**
(`TRANSPORT_BACKEND=auto`), so everything above works out of the box.

### Edge simulator CLI

```bash
python -m multipara.edge_simulator.cli --duration 120 --seed 7 \
    --event tachycardia@30:40 --event lead_off@90:10 --out recordings/run.jsonl
```

`--seed` makes output bit-reproducible. Events are `name@start_s:duration_s`; names:
`tachycardia bradycardia spo2_drop motion lead_off probe_off pvc_burst fever`.
Recordings can be loaded in the dashboard's **Replay** mode.

### Optional: real MQTT broker (Docker + Mosquitto)

```bash
cp .env.example .env
make broker-up                                   # Mosquitto on localhost:1883
TRANSPORT_BACKEND=mqtt make dashboard            # dashboard publishes/subscribes over MQTT
mosquitto_sub -t 'devices/+/#' -v                # watch vitals + alerts (optional)
# or everything in containers:
docker compose --profile app up --build          # dashboard at http://localhost:8501
```

Topics: `devices/{device_id}/vitals` (1 s frames with waveforms), `devices/{device_id}/alerts`
(alarm state changes), `devices/{device_id}/images` (reserved). QoS, host/port, credentials and TLS
(CA / client certificate) are set in `.env` — see [.env.example](.env.example). The shipped
broker config is anonymous and unencrypted: **demo only**.

## What each layer does

| Layer | Highlights |
|---|---|
| **edge_simulator** | Lead-II-style Gaussian-wave ECG with HRV, baseline wander, mains noise, PVCs; red/IR PPG built from a ratio-of-ratios SpO2 model; NIBP cycles; core/skin temperature; synthetic image metadata with quality score; scheduled/injectable events |
| **comms** | `TelemetryPublisher`/`TelemetrySubscriber` ABCs; paho-mqtt v2 client with auto re-subscribe and TLS hooks; loopback broker with MQTT wildcards; HTTP ingest adapter + documented WebSocket/gRPC stubs; factory with automatic fallback |
| **analytics** | Notch + 0.5-40 Hz band-pass (zero-phase and streaming), Pan-Tompkins-style R-peaks, HR/irregularity, SpO2 and pulse rate, ECG/PPG SQI, alarm engine with persistence, clear delay, validity gating, escalation and acknowledgement; `DiagnosticAnalyzer` plug-in base class + rule-based placeholder |
| **ui_dashboard** | Scrolling ECG/PPG, large HR/SpO2/NIBP/Temp cards, Advisory/Warning/Critical banners with acknowledge, event injection, live vs replay, trends, JSON/CSV/Markdown/HTML/PDF reports with watermark |
| **regulatory_and_testing** | 123 pytest tests mapped to requirements and risk controls; IEC 62304 traceability template with SOUP list, known gaps and manual UI checklist |

### Default alarm behaviour (demonstration values)

| Condition | Advisory | Warning | Critical |
|---|---|---|---|
| HR low / high (bpm) | - | < 50 / > 120 | < 40 / > 150 |
| SpO2 (%) | < 92 | < 90 | < 85 |
| Core temp high (°C) | > 38.0 | > 39.0 | > 40.5 |

Persistence before raising: 3 s (Critical), 5 s (others); 5 s clear delay. Lead-off, probe-off and
low-SQI raise **technical** alarms and suppress the affected physiological alarms. Limits are
generic placeholders, **not** clinically validated settings.

## Extending

- **ML model**: subclass `DiagnosticAnalyzer` (PyTorch/TensorFlow recipe in `analytics/diagnostics.py`).
- **Image pipeline**: replace `SyntheticImageSource` with a real reader (e.g. OpenCV) and score with `ImageQualityAnalyzer`.
- **Cloud ingestion**: implement `WebSocketPublisher`/`GrpcIngestPublisher` (stubs document the contract) or use `HttpIngestPublisher`.
- **Real device**: implement the `FrameSource` protocol in `ui_dashboard/state.py`.

## Logging and configuration

All events use the `logging` module (`LOG_LEVEL`, `LOG_JSON=true` for JSON lines). Configuration comes
from environment variables / `.env` (see `.env.example`).

## Known limitations

- Algorithms are validated only against this project's own simulator, not clinical databases.
- The SpO2 calibration is a textbook linear approximation.
- No audible alarms, authentication, signing, audit trail or data-at-rest protection.
- The Streamlit UI has a manual test checklist rather than automated tests; real-broker MQTT is tested manually.
- Not designed, verified or documented to IEC 62304 / ISO 14971 / IEC 60601-1-8 as a product; the
  traceability file is a *template*.

## Disclaimer

This repository uses **synthetic data only** and is provided for engineering and research
demonstration. It is **not a cleared or certified medical device** and must never be used for
clinical diagnosis, patient monitoring or care. Reports generated by it are watermarked
**SIMULATED / NON-CLINICAL PROTOTYPE**.

## License

MIT (see `pyproject.toml`). Add a `LICENSE` file before publishing.
