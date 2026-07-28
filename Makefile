VENV := .venv
PY   := $(VENV)/bin/python
PIP  := $(VENV)/bin/pip
PORT ?= 8080

.DEFAULT_GOAL := help

.PHONY: help install demo test bench run docker-build docker-run smoke clean

help:  ## Show this help
	@echo ""
	@echo "  AI Model Gateway — make targets"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'
	@echo ""

$(VENV)/bin/activate:
	python3 -m venv $(VENV)
	$(PIP) install -q --upgrade pip
	$(PIP) install -q -r requirements-dev.txt

install: $(VENV)/bin/activate  ## Create the venv and install dependencies

demo: install  ## Narrated end-to-end walkthrough (no API keys needed)
	$(PY) demo/demo.py

test: install  ## Run the test suite
	$(PY) -m pytest

bench: install  ## Cost + latency benchmark (cache off vs on)
	$(PY) bench/benchmark.py

run: install  ## Start the gateway on http://localhost:$(PORT)
	$(PY) -m uvicorn gateway.main:app --host 0.0.0.0 --port $(PORT)

smoke: install  ## Curl a live server (run `make run` in another terminal first)
	@curl -s http://localhost:$(PORT)/healthz | $(PY) -m json.tool
	@curl -s -X POST http://localhost:$(PORT)/v1/chat/completions \
		-H "Authorization: Bearer sk-gw-demo" -H "Content-Type: application/json" \
		-d '{"model":"demo","messages":[{"role":"user","content":"hello"}]}' \
		| $(PY) -m json.tool

docker-build:  ## Build the container image
	docker build -t ai-model-gateway:latest .

docker-run: docker-build  ## Run the container on port $(PORT)
	docker run --rm -p $(PORT):8080 --env-file .env ai-model-gateway:latest

clean:  ## Remove venv, caches and the local usage DB
	rm -rf $(VENV) .pytest_cache **/__pycache__ __pycache__ data/usage.db
