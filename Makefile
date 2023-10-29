PYTHON ?= python3
VENV ?= .venv
PIP_CACHE_DIR ?= $(HOME)/.cache/pip
NPM_CACHE ?= $(HOME)/.npm

.PHONY: install test lint typecheck run web seed clean

install:
	$(PYTHON) -m venv $(VENV)
	PIP_CACHE_DIR=$(PIP_CACHE_DIR) $(VENV)/bin/python -m pip install --upgrade pip
	PIP_CACHE_DIR=$(PIP_CACHE_DIR) $(VENV)/bin/python -m pip install -e .
	cd web && npm install --no-audit --no-fund --cache $(NPM_CACHE)

test:
	$(PYTHON) -m pytest -q
	cd web && npx vitest run

lint:
	$(PYTHON) -m ruff check .
	cd web && npx tsc --noEmit

typecheck:
	cd web && npx tsc --noEmit

run:
	$(PYTHON) -m server

web:
	cd web && npm run dev

seed:
	$(PYTHON) -m server.seed

clean:
	rm -rf web/.next web/node_modules .pytest_cache .ruff_cache
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
