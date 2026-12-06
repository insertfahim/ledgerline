PYTHON ?= python3.12
VENV := .venv
BIN := $(VENV)/bin

.PHONY: help install lint format typecheck test test-unit check up down logs migrate load clean

help:  ## Show available targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-11s %s\n", $$1, $$2}'

$(BIN)/activate: pyproject.toml
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e '.[dev]'
	touch $(BIN)/activate

install: $(BIN)/activate  ## Create the venv and install dev dependencies

lint: install  ## Ruff lint + format check
	$(BIN)/ruff check .
	$(BIN)/ruff format --check .

format: install  ## Auto-format and fix lint
	$(BIN)/ruff format .
	$(BIN)/ruff check --fix .

typecheck: install  ## mypy --strict
	$(BIN)/mypy

test: install  ## Full suite; starts throwaway Postgres/Redis containers via testcontainers
	$(BIN)/pytest

test-unit: install  ## Unit + property tests only (no Docker needed)
	$(BIN)/pytest -m "not integration"

check: lint typecheck test  ## Everything CI runs

up:  ## Start postgres, redis, migrations, api and worker
	docker compose up -d --build --wait

down:  ## Stop the stack and delete its volumes
	docker compose --profile demo down -v

logs:
	docker compose logs -f api worker

migrate: install  ## Apply migrations to LEDGERLINE_DATABASE_URL
	$(BIN)/alembic upgrade head

load: install  ## Load test the running stack (make up first)
	$(BIN)/python scripts/loadtest.py

clean:
	rm -rf $(VENV) .pytest_cache .mypy_cache .ruff_cache .hypothesis
