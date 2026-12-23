.PHONY: install migrate seed run test lint demo db-up db-down reset

install:
	pip install -e ".[dev]"

migrate:
	alembic upgrade head

seed:
	python -m scripts.seed_catalog

run:
	uvicorn app.main:app --reload --port 8011

test:
	pytest -q

lint:
	ruff check .
	ruff format --check .
	python -m scripts.check_service_key_usage

check-key:
	python -m scripts.check_service_key_usage

demo:
	./scripts/demo_slice.sh

db-up:
	cd ../infra && docker compose up -d

db-down:
	cd ../infra && docker compose down

reset:
	alembic downgrade base && alembic upgrade head && python -m scripts.seed_catalog
