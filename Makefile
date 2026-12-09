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

.PHONY: help sim dev test lint fmt typecheck web-install web-build \
        up down chaos-bad-deploy chaos-bad-config chaos-redis-zero chaos-injection \
        verify-rbac eval record clean

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | sort

## --- run --------------------------------------------------------------------

sim: ## Backend plus built UI against SimCluster, one process (P2)
	$(call not_yet,P2)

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
	@if [ -d web/node_modules ]; then cd web && $(NPM) run --silent typecheck; \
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

record: ## Run demo scenarios live and save replay fixtures
	$(call not_yet,P2)

clean:
	rm -rf .pytest_cache .ruff_cache web/dist
