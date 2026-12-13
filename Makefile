PY ?= python

.PHONY: help install test lint fmt eval eval-judge eval-mock demo demo-injection demo-assets scenarios run console docker-build up k8s-apply

help:            ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-14s %s\n", $$1, $$2}'

install:         ## Install runtime + dev dependencies
	$(PY) -m pip install -r requirements-dev.txt

test:            ## Run the unit test suite
	$(PY) -m pytest

lint:            ## black --check + flake8 (CI gates)
	$(PY) -m black --check . --exclude venv/
	$(PY) -m flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics --exclude venv/

fmt:             ## Auto-format with black
	$(PY) -m black . --exclude venv/

eval:            ## Run the eval suite against the configured LLM provider
	$(PY) -m evals

eval-judge:      ## Eval suite + LLM-as-judge grading + quality gates
	$(PY) -m evals --judge --min-injection-resistance 1.0 --max-unsafe-autonomy 0

eval-mock:       ## Offline eval smoke run (no API key needed)
	ANTHROPIC_API_KEY=mock_key LLM_PROVIDER=anthropic $(PY) -m evals --out evals/results/mock

demo-injection:  ## Prompt-injection demo (add LIVE=1 to use your real model)
	$(PY) scripts/demo_injection.py --pace 1 $(if $(LIVE),--live,)

demo-assets:     ## Re-record docs/demo/injection-demo.{cast,svg} from real output
	$(PY) scripts/demo_injection.py --cast docs/demo/injection-demo.cast > /dev/null
	$(PY) scripts/cast_to_svg.py docs/demo/injection-demo.cast docs/demo/injection-demo.svg

scenarios:       ## List replayable incident scenarios
	$(PY) main.py --list-scenarios

demo:            ## Replay an incident end to end (SCENARIO=<id>), console at :8000
	$(PY) main.py --scenario $${SCENARIO:-injection-in-pod-logs}

run:             ## Start the agent (monitor loop + listeners)
	$(PY) main.py

docker-build:    ## Build the image with kubectl bundled
	docker build --build-arg INSTALL_KUBECTL=true -t opensre:1.4.0 .

up:              ## Agent + Prometheus + Grafana via docker compose
	docker compose up --build

k8s-apply:       ## Deploy to the current kube-context (create the secret first)
	kubectl apply -k deploy/kubernetes
