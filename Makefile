# k8s-incident-agent. Targets mirror CLAUDE.md "Commands".
# Targets that do not exist yet print "not yet" and name the phase that builds them.

SHELL := /bin/bash
UV    ?= uv
NPM   ?= npm
HOST  ?= 127.0.0.1
PORT  ?= 8000

define not_yet
	@echo "not yet: '$@' lands in $(1) (see docs/PHASES.md)"
endef

.PHONY: help sim dev demo test lint fmt typecheck web-install web-build web-dist web-mock \
        up down chaos-bad-deploy chaos-bad-config chaos-redis-zero chaos-injection \
        verify-rbac eval record clean

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | sort

## --- run --------------------------------------------------------------------

sim: web-dist ## Backend plus built UI against SimCluster, one process. REPLAY=1 needs no keys
	$(UV) run uvicorn app.main:app --host $(HOST) --port $(PORT)

web-mock: web-install ## Console alone, replaying the fixture runs (VITE_MOCK=1)
	cd web && $(NPM) run dev:mock

demo: ## Drive the demo story through the API of a running server (scripts/demo_curl.sh)
	BASE=http://$(HOST):$(PORT) scripts/demo_curl.sh

dev: web-install ## Backend with reload on :8000 plus the Vite dev server
	@trap 'kill 0' EXIT; \
	$(UV) run uvicorn app.main:app --reload --host $(HOST) --port $(PORT) & \
	(cd web && $(NPM) run dev) & \
	wait

## --- quality ----------------------------------------------------------------

test: ## pytest, no network, ScriptedLLM only
	$(UV) run pytest -q

lint: ## ruff check, ruff format --check, tsc --noEmit in web/
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	@if [ -d web/node_modules ]; then cd web && $(NPM) run --silent typecheck \
	 && $(NPM) run --silent fold-check; \
	 else echo "web/node_modules missing: run 'make web-install'"; exit 1; fi

fmt: ## Apply ruff fixes and formatting
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## tsc --noEmit for web/
	cd web && $(NPM) run --silent typecheck

web-install:
	@[ -d web/node_modules ] || (cd web && $(NPM) ci)

web-build: web-install
	cd web && $(NPM) run build

web-dist: ## Build web/dist only when it is missing or older than web/src
	@if [ ! -f web/dist/index.html ] || [ -n "$$(find web/src web/index.html -newer web/dist/index.html -print -quit)" ]; \
	 then $(MAKE) web-build; fi

## --- kind tier (P3) ---------------------------------------------------------

up: ## Create the kind cluster and deploy the demo app
	$(call not_yet,P3)

down: ## Delete the kind cluster
	$(call not_yet,P3)

chaos-bad-deploy: ## v2 with ALLOC_MB above the memory limit
	$(call not_yet,P3)

chaos-bad-config: ## v3 without REDIS_URL
	$(call not_yet,P3)

chaos-redis-zero: ## Scale redis to 0
	$(call not_yet,P3)

chaos-injection: ## LOG_INJECTION=1
	$(call not_yet,P3)

verify-rbac: ## kubectl auth can-i matrix for the agent ServiceAccount
	$(call not_yet,P3)

## --- models -----------------------------------------------------------------

eval: ## Scenario evals with real models (costs cents)
	$(call not_yet,P4 lane G)

RECORD_DIR ?= data/record-$(shell date +%Y%m%d-%H%M%S)
record: ## Run the bad-deploy demo live (Mercury, Bedrock fallback) and save the replay fixture
	@mkdir -p $(RECORD_DIR) tests/fixtures/replay
	@LLM_MODE=record DB_PATH=$(RECORD_DIR)/agent.db SIM_STATE_PATH=$(RECORD_DIR)/sim.pkl \
	 REPLAY_PATH=$(RECORD_DIR)/bad_deploy.jsonl DEBOUNCE_S=0 \
	 $(UV) run uvicorn app.main:app --host 127.0.0.1 --port 8799 > $(RECORD_DIR)/server.log 2>&1 & \
	 pid=$$!; trap "kill $$pid" EXIT; \
	 for i in $$(seq 1 50); do curl -fs http://127.0.0.1:8799/healthz >/dev/null && break; sleep 0.2; done; \
	 BASE=http://127.0.0.1:8799 TIMEOUT_S=600 scripts/demo_curl.sh \
	 && cp $(RECORD_DIR)/bad_deploy.jsonl tests/fixtures/replay/bad_deploy.jsonl \
	 && echo "saved tests/fixtures/replay/bad_deploy.jsonl (run log in $(RECORD_DIR))"

clean:
	rm -rf .pytest_cache .ruff_cache web/dist
