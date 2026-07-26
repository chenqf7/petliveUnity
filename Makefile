.PHONY: test lint api

test:
	uv run pytest

lint:
	uv run ruff check src tests scripts

api:
	uv run uvicorn pet_companion.api:app --reload --port 8080
