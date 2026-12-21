.PHONY: install install-mcp test lint type pylint check

install:
	uv sync --all-extras

install-mcp:
	bash scripts/install_mcp_servers.sh

test:
	uv run pytest

lint:
	uv run ruff check .

type:
	uv run mypy src

pylint:
	uv run --with pylint pylint -E src/travel_agent evaluation
	uv run --with pylint pylint --disable=all --enable=C0114,C0115,C0116 src/travel_agent evaluation

check: lint type pylint test
