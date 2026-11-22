.PHONY: install lint typecheck test-unit test-postgres test-integration build example
PYTHON := .venv/bin/python
PACKAGES := monitoring-audit chunk-embed document-parser entity-extract knowledge-eval knowledge-orchestrator knowledge-sources
SOURCES := $(foreach name,$(PACKAGES),packages/$(name)/src)
empty :=
space := $(empty) $(empty)
export PYTHONPATH := $(subst $(space),:,$(strip $(SOURCES)))

install:
	uv sync --group dev
lint:
	.venv/bin/ruff check packages conftest.py
	.venv/bin/ruff format --check packages conftest.py
typecheck:
	.venv/bin/mypy $(SOURCES)
test-unit:
	$(PYTHON) packages/monitoring-audit/scripts/check_postgres_only.py
	$(PYTHON) -m pytest -q
test-postgres:
	@test -n "$$KDOCS_TEST_POSTGRES_URL" || (echo "Set KDOCS_TEST_POSTGRES_URL to a disposable PostgreSQL database"; exit 1)
	$(PYTHON) -m pytest packages -q -k 'postgres or checkpoint or storage_conformance or materialization_recovery'
test-integration:
	$(PYTHON) -m pytest packages -q -m integration
build:
	@set -e; for package in $(PACKAGES); do $(PYTHON) -m build packages/$$package; done
example:
	$(PYTHON) packages/knowledge-orchestrator/examples/create_knowledge_product.py --output .products/example
