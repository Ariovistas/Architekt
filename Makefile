.PHONY: install dev test lint ui ui-test demo serve seed screenshots bench docker clean

PY ?= python3

install:
	$(PY) -m pip install -e .

dev:
	$(PY) -m pip install -e '.[dev]'
	cd frontend && npm ci

test:
	pytest -q

lint:
	ruff check src tests scripts

ui:
	cd frontend && npm run build

ui-test:
	cd frontend && npm test && npm run typecheck

demo:
	architekt demo --out ./architekt-demo-out

seed:
	architekt seed --data ./.architekt

serve: seed
	architekt serve --data ./.architekt

screenshots:
	$(PY) scripts/screenshots.py http://127.0.0.1:8750 docs/images

bench:
	$(PY) scripts/bench.py

docker:
	docker compose up --build

clean:
	rm -rf .pytest_cache .ruff_cache .hypothesis architekt-demo-out build dist src/*.egg-info
