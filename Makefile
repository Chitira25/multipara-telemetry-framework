PY ?= python3

.PHONY: help install install-dev test cov lint demo sim dashboard broker-up broker-down docker-build clean

help:
	@echo "Targets:"
	@echo "  install       install runtime + dashboard + report extras (editable)"
	@echo "  install-dev   install everything incl. test/lint tools"
	@echo "  test          run the pytest verification suite"
	@echo "  cov           run tests with coverage"
	@echo "  demo          end-to-end CLI demo (loopback transport, no broker needed)"
	@echo "  sim           run only the edge simulator (records to recordings/sim.jsonl)"
	@echo "  dashboard     launch the Streamlit bedside monitor"
	@echo "  broker-up     start a local Mosquitto broker via docker compose"
	@echo "  broker-down   stop it"

install:
	$(PY) -m pip install -e ".[dashboard,report]"

install-dev:
	$(PY) -m pip install -e ".[all]"

test:
	$(PY) -m pytest

cov:
	$(PY) -m pytest --cov=multipara --cov-report=term-missing

lint:
	ruff check src regulatory_and_testing

demo:
	PYTHONPATH=src $(PY) -m multipara.demo --duration 90 --seed 7 \
		--event tachycardia@25:35 --event lead_off@70:12 --out-dir reports

sim:
	mkdir -p recordings
	PYTHONPATH=src $(PY) -m multipara.edge_simulator.cli --duration 120 --seed 7 \
		--event spo2_drop@30:30 --out recordings/sim.jsonl

dashboard:
	PYTHONPATH=src streamlit run src/multipara/ui_dashboard/app.py

broker-up:
	docker compose up -d mosquitto

broker-down:
	docker compose down

docker-build:
	docker build -t multipara-telemetry-framework .

clean:
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov build dist reports recordings
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
