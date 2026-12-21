.PHONY: sync lint format typecheck schema-gen schema-check test check

sync:
	uv sync --all-groups

lint:
	uv run ruff check wsim tests scripts
	uv run ruff format --check wsim tests scripts

format:
	uv run ruff format wsim tests scripts
	uv run ruff check --fix wsim tests scripts

typecheck:
	uv run mypy wsim tests scripts

schema-gen:
	uv run python scripts/export_schemas.py

schema-check:
	uv run python scripts/export_schemas.py --check

test:
	uv run pytest

check: lint typecheck schema-check test
