.PHONY: install test lint type check

install:
	uv sync --all-extras

test:
	uv run pytest

lint:
	uv run ruff check .

type:
	uv run mypy src

check: lint type test
