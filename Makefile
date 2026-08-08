# Local development helpers for Hermes Relay.
# Production deploy paths are intentionally not covered here.

.PHONY: dev seed-dev seed-dev-reset dev-reset test lint format-check

dev:
	./scripts/run_dev.sh

seed-dev:
	python scripts/seed_dev_data.py

seed-dev-reset:
	python scripts/seed_dev_data.py --reset

dev-reset:
	./scripts/reset_dev.sh

test:
	python -m pytest

lint:
	ruff check .

format-check:
	ruff format --check .
