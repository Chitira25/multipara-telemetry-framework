# IEC 62304 Traceability Template

> **SIMULATED / NON-CLINICAL PROTOTYPE.** This is an engineering *template* showing how
> requirements, risk controls and verification evidence can be linked. It is **not** a
> compliance claim. The software is not a cleared or certified medical device, has no
> design history file, and has not been through a risk-management process (ISO 14971)
> or usability engineering (IEC 62366).

## 1. Scope and assumptions

| Item | Value |
|---|---|
| Software system | `multipara-telemetry-framework` v0.1.0 |
| Intended use (demonstration) | Engineering/research demo of telemetry, waveform analytics and bedside display using **synthetic** data |
| Illustrative safety class | **Class B** (non-serious injury possible if misused) - chosen only to show a realistic process depth; a real product would justify its class from a hazard analysis |
| Software items (IEC 62304 §5.3) | One per layer: `SI-EDG`, `SI-COM`, `SI-ANL`, `SI-UI` |
| SOUP (§8.1.2) | numpy, scipy, paho-mqtt, streamlit, pandas, reportlab, Mosquitto (see §6) |

## 2. Software items and architecture

| ID | Software item | Module(s) | Responsibility |
|---|---|---|---|
| SI-EDG | Edge simulator | `src/multipara/edge_simulator/` | Deterministic synthetic ECG, PPG/SpO2, NIBP, temperature, image metadata |
| SI-COM | Transport | `src/multipara/comms/` | Publisher/subscriber ABCs, MQTT, loopback, HTTP/WS/gRPC adapters |
| SI-ANL | Analytics | `src/multipara/analytics/` | Filtering, R-peaks/HR, SpO2/PR, SQI, alarm engine, analyzer hook |
| SI-UI | Presentation & reporting | `src/multipara/ui_dashboard/` | Session state, Streamlit monitor, reports |

## 3. Software requirements (SRS excerpt)

| Req ID | Requirement | SI |
|---|---|---|
| SRS-EDG-001 | Generate frames at configurable ECG/PPG rates, bit-reproducible for a given seed; reject invalid configuration | SI-EDG |
| SRS-EDG-002 | ECG shall support baseline wander, powerline noise, PVC and sensor-off toggles | SI-EDG |
| SRS-EDG-003 | PPG/SpO2/HR values shall respond to injected events (tachy/brady/SpO2 drop/motion/probe-off) | SI-EDG |
| SRS-EDG-004 | NIBP (sys/dia/MAP) shall be emitted periodically or on demand; core/skin temperature shall be reported | SI-EDG |
| SRS-EDG-005 | Optional image metadata payload with a bounded quality score | SI-EDG |
| SRS-COM-001 | Topics shall follow `{prefix}/{device_id}/{vitals\|alerts\|images}` with MQTT wildcard matching | SI-COM |
| SRS-COM-002 | Payloads shall serialise to compact JSON and round-trip without loss | SI-COM |
| SRS-COM-003 | A broker-less loopback transport shall implement the same interfaces | SI-COM |
| SRS-COM-004 | MQTT publisher/subscriber shall honour QoS and re-subscribe after reconnect | SI-COM |
| SRS-COM-005 | Broker host/port, credentials and TLS options shall be configurable | SI-COM |
| SRS-COM-006 | If MQTT is unavailable the system shall fall back to loopback (or fail loudly when fallback is disabled) | SI-COM |
| SRS-COM-007 | HTTP ingest adapter shall be provided; WebSocket/gRPC adapters shall be documented stubs that fail explicitly | SI-COM |
| SRS-ANL-001 | Provide notch and 0.5-40 Hz band-pass conditioning, incl. chunk-invariant streaming form | SI-ANL |
| SRS-ANL-002 | Estimate HR from R-peaks within ±3 bpm over 45-150 bpm on simulated data | SI-ANL |
| SRS-ANL-003 | Estimate SpO2 (±1.5 %-points, 75-100 %) and pulse rate (±3 bpm) | SI-ANL |
| SRS-ANL-004 | Compute ECG and PPG SQI in [0,1] that rank clean > noisy > disconnected | SI-ANL |
| SRS-ANL-005 | Support pluggable diagnostic analyzers; analyzer failures shall not stop monitoring | SI-ANL |
| SRS-ALM-001 | Alarm limits shall be configurable threshold ladders (Advisory/Warning/Critical) | SI-ANL |
| SRS-ALM-002 | Alarms for bradycardia, tachycardia, hypoxia, temperature, NIBP | SI-ANL |
| SRS-ALM-003 | Technical alarms for lead-off, probe-off, low SQI | SI-ANL |
| SRS-ALM-005 | No alarms during warm-up | SI-ANL |
| SRS-ALM-006 | Active alarms ordered by severity; alarm events machine-readable | SI-ANL |
| SRS-UI-001 | Live mode shall route data through the transport layer and publish alarm events | SI-UI |
| SRS-UI-002 | Operator controls: event injection, pause, NIBP trigger, alarm acknowledgement | SI-UI |
| SRS-UI-003 | Replay of recorded frames with identical analytics behaviour | SI-UI |
| SRS-UI-004 | Downloadable JSON, CSV, Markdown, HTML and PDF reports | SI-UI |
| SRS-UI-005 | Every report format shall carry the SIMULATED / NON-CLINICAL PROTOTYPE watermark and disclaimer | SI-UI |

## 4. Risk controls

Hazards below are *illustrative* for a bedside-monitor class of device.

| RC | Hazard / hazardous situation | Control (implemented in) | Residual-risk note |
|---|---|---|---|
| RC-01 | **Alarm fatigue** from transient artefact; or **late alarm** | Persistence before raising: 3 s (Critical), 5 s (Warning/Advisory), 2 s (technical). `analytics/alarms.py::AlarmLimits.onset_s` | Trade-off: added latency. Worst-case budget = persistence + 5 s analysis window effect (see `test_end_to_end_alarm_latency`) |
| RC-02 | **Alarm chatter** around a threshold | 5 s clear delay before clearing/de-escalating. `AlarmLimits.clear_s` | Standing alarm may persist up to 5 s after recovery |
| RC-03 | **False physiological alarm / missed alarm during signal dropout** (e.g. lead-off read as bradycardia) | Validity gating: physiological alarms are not evaluated when `lead_off`, `probe_off` or SQI < 0.5; a technical alarm is raised instead; stale alarms retired after 30 s of invalid signal. `AlarmEngine.update`, `AnalyticsPipeline` buffer invalidation | Gating can mask a true event while the sensor is off - mitigated by the technical alarm itself |
| RC-04 | **Operator unaware of worsening condition** after acknowledgement | Escalation un-acknowledges; acknowledged alarms remain visible until cleared. `AlarmEngine._apply` | Audible-alarm behaviour (IEC 60601-1-8) is out of scope here |
| RC-05 | **Loss/corruption of telemetry** in transit | JSON schema field + `seq` per frame for gap detection; QoS 1 for alerts; loopback fallback logged; `allow_fallback=False` for strict deployments. `comms/` | No end-to-end authentication/signing implemented |
| RC-06 | **Synthetic data mistaken for real patient data** | Watermark in every report, UI banner, `simulated: true` in each frame, README/disclaimer. `models.WATERMARK` | Procedural controls still required |
| RC-07 | **Faulty analytics plug-in stops monitoring** | Exceptions in analyzers are logged and isolated. `AnalyticsPipeline.process_frame` | Plug-in outputs are non-diagnostic placeholders |
| RC-08 | **Insecure transport configuration** | TLS opt-in with CA/client-cert hooks; insecure mode logs a warning and must be set explicitly. `comms/mqtt.py` | No default-on TLS; no ACLs shipped (see `docker/mosquitto.conf`) |

## 5. Verification matrix

Run: `make test` (`pytest regulatory_and_testing/tests`). Each test docstring starts with the IDs it verifies.

| Requirement / RC | Verification (test file :: test) | Method |
|---|---|---|
| SRS-EDG-001 | `test_simulator.py::test_seed_determinism`, `::test_frame_shape_and_roundtrip`, `::test_invalid_config_rejected`, `::test_event_parsing` | Automated unit |
| SRS-EDG-002 | `::test_ecg_interference_toggles`, `::test_pvc_toggle`, `::test_ecg_amplitude_realistic`, `::test_sensor_off_flags` | Automated unit (spectral checks) |
| SRS-EDG-003 | `::test_injected_events_move_vitals`, `::test_sensor_off_flags` | Automated unit |
| SRS-EDG-004 | `::test_nibp_and_temperature`, `::test_manual_nibp_trigger` | Automated unit |
| SRS-EDG-005 | `::test_image_payload_hook`, `::test_image_quality_decreases_with_noise` | Automated unit |
| SRS-COM-001 | `test_comms.py::test_topic_hierarchy`, `::test_topic_matching` | Automated unit |
| SRS-COM-002 | `::test_vitals_frame_serialisation_roundtrip`, `::test_encode_payload_variants`, `::test_mqtt_publisher_serialisation_and_qos` | Automated unit |
| SRS-COM-003 | `::test_loopback_pubsub_routing`, `::test_loopback_retain_unsubscribe_and_fault_isolation` | Automated unit |
| SRS-COM-004 | `::test_mqtt_publisher_serialisation_and_qos`, `::test_mqtt_subscriber_dispatch_and_resubscribe`, `::test_mqtt_connect_failure_raises` | Unit with fake `paho` client (no broker) |
| SRS-COM-005 | `::test_mqtt_tls_hooks`, `::test_settings_loading`, `::test_env_example_matches_settings_defaults` | Automated unit |
| SRS-COM-006 | `::test_factory_falls_back_to_loopback`, `::test_factory_explicit_loopback`, `::test_mqtt_without_paho_gives_clear_error` | Automated unit |
| SRS-COM-007 | `::test_http_adapter_posts_envelope`, `::test_websocket_stub_is_documented_not_implemented` | Automated unit |
| SRS-ANL-001 | `test_filters_peaks.py::test_notch_attenuates_mains`, `::test_bandpass_rejects_drift_and_hf_noise`, `::test_streaming_filter_is_chunk_invariant`, `::test_filters_handle_short_input`, `::test_ecg_clean_removes_baseline` | Automated unit |
| SRS-ANL-002 | `::test_heart_rate_accuracy_across_range`, `::test_heart_rate_with_60hz_mains`, `::test_r_peak_positions_match_ground_truth`, `::test_pvc_does_not_break_hr_but_raises_irregularity`, `::test_no_peaks_in_flatline_or_noise_only` | Automated, against simulator ground truth |
| SRS-ANL-003 | `test_spo2_sqi.py::test_spo2_accuracy`, `::test_pulse_rate_estimation`, `::test_spo2_invalid_inputs` | Automated unit |
| SRS-ANL-004 | `::test_ecg_sqi_orders_signal_conditions`, `::test_ppg_sqi_orders_signal_conditions`, `::test_sqi_bounds_on_random_noise` | Automated unit |
| SRS-ANL-005 | `test_reports_session.py::test_feature_analyzer_labels`, `::test_analyzer_suppressed_on_poor_signal`, `::test_custom_analyzer_plugs_in_and_faults_are_isolated`, `::test_image_quality_analyzer` | Automated unit |
| SRS-ALM-001 | `test_alarms.py::test_ladder_severity`, `::test_threshold_boundaries_are_strict`, `::test_custom_limits_and_reset` | Automated unit |
| SRS-ALM-002/003 | `::test_parameter_alarms`, `::test_end_to_end_events`, `::test_lead_off_gates_heart_rate_alarms`, `::test_probe_off_gates_spo2_alarm` | Automated unit + pipeline |
| SRS-ALM-005/006 | `::test_warmup_is_silent`, `::test_active_alarms_sorted_by_severity`, `::test_alarm_serialisation` | Automated unit |
| RC-01 | `::test_transient_does_not_alarm`, `::test_sustained_condition_raises_after_persistence`, `::test_warning_level_needs_longer_persistence`, `::test_end_to_end_alarm_latency`, `::test_no_false_alarms_on_clean_baseline` | Automated; latency measured |
| RC-02 | `::test_clear_delay_prevents_chatter` | Automated |
| RC-03 | `::test_lead_off_gates_heart_rate_alarms`, `::test_low_sqi_suppresses_physiological_alarm`, `::test_probe_off_gates_spo2_alarm`, `::test_active_alarm_held_through_short_dropout_then_dropped`, `::test_motion_gives_technical_not_physiological_alarms`, `test_reports_session.py::test_pipeline_signal_dropout_recovery` | Automated; fault injection |
| RC-04 | `::test_escalation_unacknowledges`, `::test_acknowledge_semantics`, `::test_acknowledge_all` | Automated |
| RC-05 | `test_comms.py::test_factory_falls_back_to_loopback`, `::test_vitals_frame_serialisation_roundtrip` | Automated (partial) |
| RC-06 / SRS-UI-005 | `test_reports_session.py::test_json_report_structure_and_watermark`, `::test_csv_report`, `::test_markdown_report`, `::test_html_report_is_safe_and_watermarked`, `::test_pdf_report` | Automated |
| RC-07 | `::test_custom_analyzer_plugs_in_and_faults_are_isolated` | Automated |
| RC-08 | `test_comms.py::test_mqtt_tls_hooks` | Automated (config only) |
| SRS-UI-001..004 | `test_reports_session.py::test_live_session_uses_transport`, `::test_session_controls`, `::test_replay_mode_matches_live`, `::test_load_recording_jsonl`, `::test_empty_report_is_graceful`, `::test_report_stats_ignore_warmup_and_none` | Automated unit |

### Known verification gaps (be honest in a real file)

- The Streamlit rendering code in `ui_dashboard/app.py` is **not** covered by automated tests; verify manually (checklist below). All logic it calls (`state.py`, `reporting.py`) is tested.
- Real MQTT broker integration is exercised only manually (`make broker-up`), not in CI.
- Algorithm accuracy is verified against the project's own simulator only - no clinical or public-database (e.g. MIT-BIH) validation.
- No audio alarm, alarm-latency measurement on target hardware, or performance/soak testing.

### Manual UI checklist

1. `make dashboard` -> red watermark banner visible; waveforms scroll once per second.
2. Inject *Tachycardia* -> within ~15 s a Warning then Critical HR banner appears; **Acknowledge** greys it out; HR card border follows severity.
3. Inject *ECG lead-off* -> technical Warning banner; HR card shows `--`; no bradycardia alarm.
4. Switch to *Replay* -> "Replay live run" reproduces the same alarms; injection is disabled.
5. Review tab -> *Generate report snapshot* -> download all formats; each shows the watermark.

## 6. SOUP list (IEC 62304 §8.1.2 template)

| SOUP | Version policy | Purpose | Known-anomaly review |
|---|---|---|---|
| numpy / scipy | `>=` pinned in `pyproject.toml` | DSP, peaks, filters | Review release notes on upgrade |
| paho-mqtt (>=2.0) | `>=2.0` (callback API v2) | MQTT client | Review CVEs/changelog |
| streamlit, pandas | optional `dashboard` extra | UI | Review on upgrade |
| reportlab | optional `report` extra | PDF export | Review on upgrade |
| Eclipse Mosquitto | docker image tag | Demo broker only | Not part of the product |

## 7. Maintenance and change control (template)

- Every change references a requirement (or adds one) and updates §5.
- Run `make lint test` on each change (CI: `.github/workflows/ci.yml`).
- Problem reports: track as issues labelled with the affected SI and RC.
- Version policy: semantic versioning; the report includes the software version.
