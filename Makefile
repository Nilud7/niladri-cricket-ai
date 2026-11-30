# Task runner. Activate your virtual environment first, then run `make <target>`.
#
# No `make` on your machine (Git Bash on Windows does not ship it)? Every
# target is one or two plain commands; docs/TESTING_GUIDE.md lists them all.

PY ?= python
PORT ?= 8000
FIXTURE_DB := data/fixture.duckdb

.DEFAULT_GOAL := help
.PHONY: help setup data download db qa catalog fixture-db test lint format run demo \
        check-llm eval-stats eval-clips docker-build docker-run clean

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "} {printf "  %-14s %s\n", $$1, $$2}'

setup: ## Install runtime and development dependencies
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements-dev.txt

data: download db qa catalog ## Download Cricsheet IPL data and build the database (all four steps)

download: ## Step 1: download the IPL ball-by-ball archive
	$(PY) -m scripts.download_cricsheet

db: ## Step 2: build data/cricket.duckdb (safe to re-run)
	$(PY) -m scripts.build_db

qa: ## Step 3: data-quality checks and coverage report
	$(PY) -m scripts.qa_db

catalog: ## Step 4: regenerate the value catalog shown to the model
	$(PY) -m scripts.build_value_catalog

fixture-db: ## Build a tiny database from the three synthetic test matches
	$(PY) -m scripts.build_db --raw-dir tests/fixtures/matches --db $(FIXTURE_DB) \
		--seed tests/fixtures/player_attributes.csv
	$(PY) -m scripts.qa_db --db $(FIXTURE_DB) --missing-top 0

test: ## Run the test suite (no network, no API key needed)
	$(PY) -m pytest

lint: ## Check style and common bugs
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format: ## Fix formatting and auto-fixable lint findings
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

run: ## Start the app at http://127.0.0.1:8000 (reads .env)
	$(PY) -m flask --app app run --host 127.0.0.1 --port $(PORT)

demo: fixture-db ## Start an offline demo: synthetic data, canned replies, no key needed
	DB_PATH=$(FIXTURE_DB) APP_STATE_DB=data/demo_state.sqlite LLM_PROVIDER=fake LLM_FALLBACKS= \
		$(PY) -m flask --app app run --host 127.0.0.1 --port $(PORT)

check-llm: ## Send one test request to the configured model
	$(PY) -m scripts.check_llm

eval-stats: ## Run the stats golden set against the configured provider
	$(PY) -m eval.run_stats_eval

eval-clips: ## Run the clip cases against the configured provider
	$(PY) -m eval.run_clips_eval

docker-build: ## Build the container image
	docker build -t cricket-ai .

docker-run: ## Run the image with the local database mounted read-only
	docker run --rm -p 7860:7860 --env-file .env \
		-e DB_PATH=/srv/app/data/cricket.duckdb \
		-v "$(CURDIR)/data/cricket.duckdb:/srv/app/data/cricket.duckdb:ro" cricket-ai

clean: ## Remove caches (keeps data and .env)
	rm -rf .pytest_cache .ruff_cache eval/.cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
