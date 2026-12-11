<div align="center">

# Multipara Telemetry Framework

**A layered, simulated patient-monitor stack: edge telemetry → transport → analytics → bedside UI → verification.**

[![CI](https://github.com/Chitira25/multipara-telemetry-framework/actions/workflows/ci.yml/badge.svg)](https://github.com/Chitira25/multipara-telemetry-framework/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Tests](https://img.shields.io/badge/tests-123%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-lightgrey)
![Status](https://img.shields.io/badge/status-simulated%20prototype-orange)

</div>

> [!CAUTION]
> **SIMULATED / NON-CLINICAL PROTOTYPE.**
> All data in this repository is **synthetic**. This software is an engineering and research
> demonstration. It is **not a cleared, approved or certified medical device** and must **never**
> be used for diagnosis, patient monitoring, treatment or any decision about real patients.

---

## Table of contents

1. [Overview](#1-overview)
2. [Features](#2-features)
3. [Architecture](#3-architecture)
4. [Quickstart](#4-quickstart)
5. [Using the framework](#5-using-the-framework)
6. [Layer reference](#6-layer-reference)
7. [Alarm behaviour](#7-alarm-behaviour)
8. [Configuration](#8-configuration)
9. [Testing and traceability](#9-testing-and-traceability)
10. [Extending the framework](#10-extending-the-framework)
11. [Repository layout](#11-repository-layout)
12. [Known limitations](#12-known-limitations)
13. [Disclaimer and license](#13-disclaimer-and-license)

---

## 1. Overview

The framework mirrors the layers of real medical-device software. A simulated bedside monitor
generates ECG, PPG/SpO₂, blood-pressure and temperature data. The data travels over a telemetry
transport (MQTT, with an automatic in-memory fallback), is analysed for heart rate, SpO₂, signal
quality and alarms, and is displayed on a Streamlit bedside dashboard with downloadable,
watermarked reports. A pytest suite and an IEC 62304-style traceability document complete the stack.

| | |
|---|---|
| **Purpose** | Engineering and research demonstration of device telemetry, waveform analysis and bedside monitoring |
| **Data** | 100 % synthetic, reproducible from a random seed |
| **Runs without** | A broker, cloud services, hardware or any real patient data |
| **Language** | Python 3.10+, type-hinted, structured `logging` (no `print` for system events) |

## 2. Features

| Layer | Highlights |
|---|---|
| **Edge simulator** | Lead-II-style ECG with HRV, baseline wander, mains noise and PVCs · red/IR PPG encoding SpO₂ · NIBP cycles · core/skin temperature · optional image metadata with quality score · scheduled or live-injected events · deterministic `--seed` |
| **Transport** | Abstract `TelemetryPublisher` / `TelemetrySubscriber` · MQTT (paho 2.x, QoS, TLS hooks, auto re-subscribe) · in-memory loopback broker · HTTP ingest adapter · WebSocket and gRPC stubs · automatic fallback |
| **Analytics** | Notch and 0.5–40 Hz band-pass (zero-phase and streaming) · R-peak detection and HR · SpO₂ and pulse rate · ECG/PPG signal-quality index · debounced alarm engine · pluggable `DiagnosticAnalyzer` |
| **Dashboard** | Scrolling ECG and PPG · large HR/SpO₂/NIBP/Temp cards · Advisory/Warning/Critical banners with acknowledge · event injection · live and replay modes · JSON, CSV, Markdown, HTML and PDF reports |
| **Verification** | 123 tests mapped to requirements and risk controls · IEC 62304 traceability template with SOUP list and known gaps · CI workflow |

## 3. Architecture

```mermaid
flowchart LR
  subgraph EDGE["edge_simulator"]
    SIM["PatientSimulator<br/>ECG · PPG · NIBP · Temp · Image"]
  end
  subgraph COMMS["comms"]
    PUB["TelemetryPublisher"]
    BUS{{"MQTT broker<br/>or Loopback"}}
    SUB["TelemetrySubscriber"]
    HTTP["HTTP / WebSocket / gRPC<br/>adapters"]
  end
  subgraph ANALYTICS["analytics"]
    PIPE["AnalyticsPipeline<br/>filters · R-peaks · SpO₂ · SQI"]
    ALM["AlarmEngine<br/>debounce · gating · ack"]
    DX["DiagnosticAnalyzer<br/>plug-ins"]
  end
  subgraph UI["ui_dashboard"]
    SESS["MonitorSession"]
    APP["Streamlit app"]
    REP["Reports<br/>JSON · CSV · MD · HTML · PDF"]
  end
  SIM -- "VitalsFrame (JSON)" --> PUB --> BUS --> SUB --> SESS
  PUB -.-> HTTP
  SESS --> PIPE --> ALM
  PIPE --> DX
  ALM -- "AlarmEvent" --> SESS
  SESS -- "devices/ID/alerts" --> BUS
  SESS --> APP
  SESS --> REP
```

**Design principles**

- **Layer isolation.** Layers communicate only through the data models in `models.py`.
- **Determinism.** The simulator is the only source of randomness, and analytics read time from the data, never the wall clock. Runs and tests are exactly repeatable.
- **Safe failure.** Missing broker → loopback. Crashing analyzer → logged and skipped. Invalid sensor signal → technical alarm instead of a false physiological one.

More detail: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## 4. Quickstart

Requires **Python 3.10+**. No broker is needed; the loopback transport is used automatically.

<details open>
<summary><b>Windows (Command Prompt)</b></summary>

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[all]"

python -m pytest
python -m multipara.demo --duration 90 --seed 7 --event tachycardia@25:35 --event lead_off@70:12 --out-dir reports
streamlit run src\multipara\ui_dashboard\app.py
```

</details>

<details>
<summary><b>Linux / macOS</b></summary>

```bash
python3 -m venv .venv && source .venv/bin/activate
make install-dev      # or: pip install -e ".[all]"

make test             # run the verification suite
make demo             # headless end-to-end run, writes reports/
make dashboard        # Streamlit bedside monitor
```

</details>

The dashboard opens at <http://localhost:8501>.

| Command | What it does |
|---|---|
| `make test` | Runs all 123 tests |
| `make demo` | 90 s simulation with a tachycardia and a lead-off event; writes all report formats to `reports/` |
| `make sim` | Records 120 s of simulator output to `recordings/sim.jsonl` |
| `make dashboard` | Launches the Streamlit monitor |
| `make broker-up` / `broker-down` | Starts or stops a local Mosquitto broker |

## 5. Using the framework

### 5.1 Edge simulator CLI

```bash
python -m multipara.edge_simulator.cli --duration 120 --seed 7 \
    --event tachycardia@30:40 --event lead_off@90:10 --out recordings/run.jsonl
```

| Option | Meaning |
|---|---|
| `--seed N` | Makes output bit-reproducible |
| `--duration S` | Seconds of data to generate |
| `--event name@start:duration` | Schedule an event (times in seconds) |
| `--hr`, `--spo2` | Baseline heart rate and SpO₂ |
| `--pvc-rate P` | Per-beat probability of a premature ventricular contraction |
| `--images` | Emit synthetic image-metadata payloads |
| `--transport auto\|mqtt\|loopback` | Transport backend |
| `--realtime` | Emit frames at wall-clock speed |
| `--out FILE.jsonl` | Also record frames for replay |

**Events:** `tachycardia` · `bradycardia` · `spo2_drop` · `motion` · `lead_off` · `probe_off` · `pvc_burst` · `fever`

### 5.2 Dashboard

| Area | What you get |
|---|---|
| **Banner** | Permanent red *SIMULATED / NON-CLINICAL PROTOTYPE* watermark |
| **Alarm panel** | Active alarms by severity, marked technical or physiological, with **Acknowledge** and **Acknowledge all** |
| **Vital cards** | HR, SpO₂, NIBP, temperature. Border colour follows alarm severity, and HR/SpO₂ show `--` when the signal is invalid |
| **Waveforms** | Scrolling 8 s ECG and PPG, refreshed every second |
| **Sidebar** | Live or replay mode · seed, baseline HR/SpO₂, wander, mains noise, PVC rate · event-injection buttons · NIBP trigger · pause |
| **Review tab** | Trends, alarm event log and report generation |

**Replay:** upload a `.jsonl` recording from the simulator CLI, or replay the current live run.

### 5.3 Reports

All formats carry the watermark and disclaimer.

| Format | Contents |
|---|---|
| **JSON** | Full structured report: summary, alarms, NIBP log, per-second metrics |
| **CSV** | Per-second trend table with a watermark comment line |
| **Markdown / HTML** | Clinical-style summary: device info, vital statistics, NIBP table, alarm table, automated-analysis note; HTML adds inline waveform strips and a diagonal watermark |
| **PDF** | Same summary with waveform strips and a watermark on every page (needs `reportlab`) |

### 5.4 Optional: real MQTT broker (Docker + Mosquitto)

```bash
cp .env.example .env
docker compose up -d mosquitto                  # broker on localhost:1883
TRANSPORT_BACKEND=mqtt make dashboard           # dashboard now uses MQTT
docker compose --profile app up --build         # or run everything in containers
```

On Windows Command Prompt, set the variable first: `set TRANSPORT_BACKEND=mqtt`.

| Topic | Content | QoS |
|---|---|---|
| `devices/{device_id}/vitals` | One-second frames with waveforms | 0/1 (configurable) |
| `devices/{device_id}/alerts` | Alarm state changes | 1 |
| `devices/{device_id}/images` | Reserved for image metadata | – |

> [!WARNING]
> The bundled Mosquitto config is anonymous and unencrypted: **local demo only**.
> For anything else use TLS, per-device credentials or certificates, and topic ACLs.

## 6. Layer reference

### 6.1 `edge_simulator/`

| Signal | Model |
|---|---|
| **ECG** (250 Hz) | Sum of Gaussian P, Q, R, S, T waves (R ≈ 1 mV), beat-to-beat variability, rate-dependent timing. PVCs are early, wide, without a P wave, and followed by a compensatory pause |
| **PPG** (100 Hz) | Red and infrared channels with systolic peak and dicrotic notch. SpO₂ is encoded as the ratio of ratios, `SpO₂ ≈ 110 − 25·R` |
| **NIBP** | Systolic, diastolic and MAP every 60 s or on demand, correlated with heart rate |
| **Temperature** | Core and skin with slow drift; fever event raises core by about 2.6 °C |
| **Image hook** | 64×64 grayscale phantom with SHA-256, sharpness, noise estimate, SNR and 0–1 quality score; pixels optional |

Event targets: tachycardia → 160 bpm, bradycardia → 36 bpm, SpO₂ drop → 82 %. HR and SpO₂ move
with a time constant of about 3 s.

### 6.2 `comms/`

| Module | Role |
|---|---|
| `base.py` | `TelemetryPublisher` / `TelemetrySubscriber` interfaces, topic helpers, MQTT wildcard matching, JSON encode/decode |
| `loopback.py` | Thread-safe in-memory broker with wildcards, retained messages and subscriber fault isolation |
| `mqtt.py` | paho-mqtt 2.x client with QoS, credentials, TLS (CA, client cert, key) and auto re-subscribe; imported lazily |
| `http_stub.py` | Working `HttpIngestPublisher` (stdlib only); documented `WebSocketPublisher` and `GrpcIngestPublisher` stubs |
| `factory.py` | `create_transport()` with automatic MQTT → loopback fallback, or strict failure with `allow_fallback=False` |

### 6.3 `analytics/`

| Module | Role |
|---|---|
| `filters.py` | Notch (50/60 Hz), 0.5–40 Hz band-pass, ECG cleaning, chunk-invariant `StreamingFilter` |
| `ecg.py` | Pan-Tompkins-style R-peak detection, median-RR heart rate, RR variability |
| `spo2.py` | Ratio-of-ratios SpO₂, perfusion index, pulse rate |
| `sqi.py` | ECG signal quality (template correlation × RR plausibility) and PPG quality (spectral concentration) |
| `alarms.py` | Threshold ladders, persistence, clear delay, validity gating, escalation, acknowledgement |
| `diagnostics.py` | `DiagnosticAnalyzer` base, rule-based rhythm placeholder, image-quality analyzer, PyTorch/TensorFlow/OpenCV recipes |
| `pipeline.py` | Rolling 8 s windows, ~5 s warm-up, ties everything together and isolates analyzer failures |

### 6.4 `ui_dashboard/`

| Module | Role |
|---|---|
| `state.py` | Framework-independent `MonitorSession`, `LiveSource` (through the real transport), `ReplaySource`, recording loader |
| `reporting.py` | JSON, CSV, Markdown, HTML and PDF generation |
| `app.py` | Streamlit presentation layer |

## 7. Alarm behaviour

Default limits are generic demonstration values, **not** clinically validated settings. They are
editable through `AlarmLimits`.

| Parameter | Advisory | Warning | Critical |
|---|:---:|:---:|:---:|
| Heart rate, low (bpm) | – | < 50 | < 40 |
| Heart rate, high (bpm) | – | > 120 | > 150 |
| SpO₂ (%) | < 92 | < 90 | < 85 |
| Core temperature, high (°C) | > 38.0 | > 39.0 | > 40.5 |
| Core temperature, low (°C) | – | < 35 | < 33 |
| Systolic BP, high (mmHg) | – | > 180 | > 200 |
| Systolic BP, low (mmHg) | – | < 90 | < 70 |

**Technical alarms:** ECG lead-off, SpO₂ probe-off, low ECG signal quality, low PPG signal quality.

| Control | Behaviour |
|---|---|
| **Persistence** (RC-01) | A condition must last 3 s (Critical), 5 s (Warning/Advisory) or 2 s (technical) before an alarm is raised, so transient noise does not alarm |
| **Clear delay** (RC-02) | 5 s of normal values before an alarm clears or de-escalates, preventing chatter |
| **Validity gating** (RC-03) | Physiological alarms are not evaluated while the sensor is off or signal quality is below 0.5. A technical alarm is raised instead |
| **Escalation** (RC-04) | Escalation un-acknowledges an alarm. Acknowledged alarms stay visible until the condition clears |

## 8. Configuration

Settings come from environment variables or a `.env` file (copy [`.env.example`](.env.example)).

| Variable | Default | Description |
|---|---|---|
| `DEVICE_ID` | `SIM-MP-001` | Device identifier used in topics |
| `TRANSPORT_BACKEND` | `auto` | `auto`, `mqtt` or `loopback` |
| `MQTT_HOST` / `MQTT_PORT` | `localhost` / `1883` | Broker address |
| `MQTT_QOS` | `1` | 0, 1 or 2 |
| `MQTT_TOPIC_PREFIX` | `devices` | Topic root |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | – | Optional credentials |
| `MQTT_TLS_ENABLED`, `MQTT_TLS_CA_CERTS`, `MQTT_TLS_CERTFILE`, `MQTT_TLS_KEYFILE` | off | TLS hooks |
| `HTTP_INGEST_URL` / `HTTP_INGEST_TOKEN` | – | Optional HTTP ingestion adapter |
| `SIM_SEED` | `42` | Simulator seed |
| `SIM_ECG_FS` / `SIM_PPG_FS` | `250` / `100` | Sampling rates (Hz) |
| `POWERLINE_HZ` | `50` | Mains frequency (use 60 where applicable) |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / `false` | Logging level and JSON-lines output |

## 9. Testing and traceability

```bash
python -m pytest
```

| Test file | Covers |
|---|---|
| `test_simulator.py` | Determinism, frame shape, noise toggles, events, NIBP, imaging |
| `test_filters_peaks.py` | Notch and band-pass, streaming filter, HR accuracy 45–150 bpm, R-peak timing |
| `test_spo2_sqi.py` | SpO₂ accuracy 75–100 %, pulse rate, signal-quality ordering |
| `test_alarms.py` | Thresholds, debounce, chatter, gating, acknowledgement, end-to-end scenarios |
| `test_comms.py` | Topics, serialisation, loopback, MQTT (fake client), TLS, fallback, HTTP, settings |
| `test_reports_session.py` | Monitor session, replay, all report formats, analyzers, dropout recovery |

Each test docstring names the requirement or risk-control ID it verifies. The full mapping is in
[`docs/IEC_62304_TRACEABILITY.md`](docs/IEC_62304_TRACEABILITY.md), which contains:

- software items and about 25 requirements
- risk controls RC-01 to RC-08
- a requirement-to-test verification matrix
- a SOUP list, known verification gaps and a manual UI checklist

> [!NOTE]
> The traceability file is a **template** for engineering practice, not a compliance claim.

## 10. Extending the framework

| To add… | Do this |
|---|---|
| An ML model | Subclass `DiagnosticAnalyzer` and pass it to `AnalyticsPipeline(analyzers=[...])`. Recipes are in `analytics/diagnostics.py` |
| Real image processing | Replace `SyntheticImageSource` with a reader such as OpenCV and score with `ImageQualityAnalyzer` |
| Cloud ingestion | Use `HttpIngestPublisher` or implement the WebSocket or gRPC stub |
| A new transport | Subclass the publisher and subscriber, then register it in `comms/factory.py` |
| A new alarm | Add a limit ladder to `AlarmLimits` and one evaluation call in `AlarmEngine.update` |
| A real device | Implement the `FrameSource` protocol (`next_frame`, `close`) in `ui_dashboard/state.py` |

## 11. Repository layout

```text
multipara-telemetry-framework/
├── src/multipara/
│   ├── models.py  config.py  logging_config.py  demo.py
│   ├── edge_simulator/    ecg.py  ppg.py  imaging.py  device.py  cli.py
│   ├── comms/             base.py  loopback.py  mqtt.py  http_stub.py  factory.py
│   ├── analytics/         filters.py  ecg.py  spo2.py  sqi.py  alarms.py  diagnostics.py  pipeline.py
│   └── ui_dashboard/      state.py  reporting.py  app.py
├── regulatory_and_testing/tests/    pytest suite (123 tests)
├── docs/                            IEC_62304_TRACEABILITY.md  ARCHITECTURE.md
├── docker/                          mosquitto.conf
├── .github/workflows/ci.yml
├── Dockerfile  docker-compose.yml  Makefile  pyproject.toml  .env.example
└── LICENSE  README.md
```

## 12. Known limitations

- Algorithms are verified only against this project's own simulator, not clinical databases.
- The SpO₂ calibration is a textbook linear approximation.
- Alarm limits are generic. There are no audible alarms.
- No authentication, message signing, audit trail or data-at-rest protection.
- WebSocket and gRPC adapters are stubs. The Mosquitto config is for local demos only.
- The Streamlit UI is covered by a manual checklist, and real-broker MQTT is tested manually.
- This is not developed, verified or documented as a product under IEC 62304, ISO 14971 or IEC 60601-1-8.

## 13. Disclaimer and license

This repository uses **synthetic data only** and is provided for engineering and research
demonstration. It is **not a cleared or certified medical device** and must never be used for
clinical diagnosis, patient monitoring or care. Every generated report is watermarked
**SIMULATED / NON-CLINICAL PROTOTYPE**.

Released under the [MIT License](LICENSE).
