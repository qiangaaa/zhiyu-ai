.PHONY: dev test lint migrate build offline verify

# Interpreter resolution (override with: make test PY=/path/to/python)
#   1. $PY if already set (env or command line)
#   2. conda base on this machine (project's primary environment)
#   3. project .venv
#   4. bare `python` on PATH
# No hardcoded absolute path is forced, so the repo stays portable.
ifndef PY
  ifneq ($(wildcard D:/conda/python.exe),)
    PY := D:/conda/python.exe
  else
    ifneq ($(wildcard $(CURDIR)/.venv/Scripts/python.exe),)
      PY := $(CURDIR)/.venv/Scripts/python.exe
    else
      PY := python
    endif
  endif
endif

dev: ## Start backend + frontend locally (Redis must be running)
	@echo "Run scripts/start-local.ps1 on Windows, or start Redis + uvicorn + npm dev manually."

test:
	cd server && "$(PY)" -m pytest -p no:cacheprovider

lint:
	cd server && "$(PY)" -m ruff check . --no-cache
	cd web && npm run lint && npm run typecheck

migrate:
	cd server && "$(PY)" -m alembic upgrade head

build:
	cd web && npm run build

offline: ## Build offline bundle (requires network on prep machine)
	bash scripts/build-offline.sh

verify:
	bash scripts/verify-offline.sh
