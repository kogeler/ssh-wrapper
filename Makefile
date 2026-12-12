# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
.NOTPARALLEL:

PY ?= python3
BIN := bin

# uv is an ordinary PyPI package: Make installs the hash-pinned release from its
# one owner file into the selected machine namespace. uv.lock is the only
# committed Python lock; every other environment syncs one dependency group.
UV_REQUIREMENTS := tools/uv/requirements.txt
AUDIT_BASE_REF ?=

VENV_ROOT := $(shell $(PY) -I tools/machine.py)
ifeq ($(VENV_ROOT),)
$(error Cannot select machine-specific environments; check Python and /etc/machine-id)
endif
VENV_DEV := $(VENV_ROOT)/dev
VENV_DOCS := $(VENV_ROOT)/docs
VENV_PACKAGE := $(VENV_ROOT)/package
VENV_TEST := $(VENV_ROOT)/test
VENV_UV := $(VENV_ROOT)/uv
PYTHON_DEV := $(VENV_DEV)/$(BIN)/python
PYTHON_DOCS := $(VENV_DOCS)/$(BIN)/python
PYTHON_PACKAGE := $(VENV_PACKAGE)/$(BIN)/python
PYTHON_TEST := $(VENV_TEST)/$(BIN)/python
UV := $(VENV_UV)/$(BIN)/uv
UV_STAMP := $(VENV_UV)/.requirements.txt

# Every uv command uses exactly the selected PY; uv neither downloads nor
# prefers its own managed interpreters.
export UV_PYTHON := $(shell $(PY) -I -c 'import sys; print(sys.executable)')
export UV_PYTHON_DOWNLOADS := never
export UV_PYTHON_PREFERENCE := only-system
# --locked refuses a stale lock instead of rewriting it, --no-build accepts only
# published third-party wheels, and --only-group omits this project itself.
UV_SYNC = $(UV) sync --quiet --locked --no-build

ARTIFACTS := .artifacts
RELEASE_NOTES := $(ARTIFACTS)/release-notes.md
SOURCE_DATE_EPOCH ?= $(shell git log -1 --format=%ct 2>/dev/null || printf '315532800')
COVERAGE_MIN ?= 80
RUFF_OUTPUT_FORMAT ?=
RUFF_OUTPUT := $(if $(RUFF_OUTPUT_FORMAT),--output-format=$(RUFF_OUTPUT_FORMAT))
PYTHON_SOURCES := ssh_wrapper tests tests_acceptance tools .github/scripts
ACTIONLINT_IMAGE := docker.io/rhysd/actionlint@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667
CONTAINER ?= $(shell command -v podman 2>/dev/null || command -v docker 2>/dev/null)
ACCEPTANCE_IMAGE_ID := $(VENV_ROOT)/acceptance-image.id
ACCEPTANCE_DEBUG ?= 0

.PHONY: help check-python venv-path venv-uv venv-dev venv-test venv-package venv-docs \
	lock lock-check refresh-dependencies dependency-validate audit audit-raw outdated \
	format format-check lint typecheck bandit syntax test test-full test-network-block \
	version-check release-notes build checksums package confinement-test \
	smoke-wheel smoke-sdist smoke reproducibility docs-build docs-audit docs-serve \
	validate-actions acceptance-image test-acceptance-support test-acceptance test-fido quality policy check ci clean

help: ## list supported development targets
	@grep -hE '^[a-zA-Z][a-zA-Z0-9_-]*:.*##' $(MAKEFILE_LIST) | \
		awk -F':.*## ' '{printf "  %-24s %s\n", $$1, $$2}'

venv-path: ## print the selected machine/user/interpreter environment root
	@printf '%s\n' '$(VENV_ROOT)'

check-python:
	@command -v $(PY) >/dev/null 2>&1 || { \
		printf 'required command not found: %s\n' '$(PY)' >&2; exit 1; \
	}
	@$(PY) -c 'import sys; sys.exit("CPython 3.13 or 3.14 is required") if sys.implementation.name != "cpython" or sys.version_info[:2] not in {(3, 13), (3, 14)} else None'

$(UV_STAMP): $(UV_REQUIREMENTS) | check-python
	@if [[ -e "$(VENV_UV)" ]]; then find "$(VENV_UV)" -depth -delete; fi
	@$(PY) -m venv "$(VENV_UV)"
	@$(VENV_UV)/$(BIN)/python -m pip install --quiet --require-hashes \
		--only-binary=:all: --no-deps --requirement $(UV_REQUIREMENTS)
	@cp -- $(UV_REQUIREMENTS) "$(UV_STAMP)"

venv-uv: $(UV_STAMP) ## install the hash-pinned uv that owns every other environment

venv-dev: venv-uv ## sync the locked quality group
	@UV_PROJECT_ENVIRONMENT='$(VENV_DEV)' $(UV_SYNC) --only-group dev

venv-test: venv-uv ## sync the locked test group
	@UV_PROJECT_ENVIRONMENT='$(VENV_TEST)' $(UV_SYNC) --only-group test

venv-package: venv-uv ## sync the locked packaging group
	@UV_PROJECT_ENVIRONMENT='$(VENV_PACKAGE)' $(UV_SYNC) --only-group package

venv-docs: venv-uv ## sync the locked documentation group
	@UV_PROJECT_ENVIRONMENT='$(VENV_DOCS)' $(UV_SYNC) --only-group docs

lock: venv-uv ## update uv.lock after editing pyproject.toml requirements
	@$(UV) lock --quiet
	@$(MAKE) --no-print-directory dependency-validate

lock-check: venv-uv ## verify uv.lock matches pyproject.toml without rewriting it
	@$(UV) lock --quiet --check

refresh-dependencies: venv-uv ## upgrade the complete locked graph within declared bounds
	@$(UV) lock --quiet --upgrade
	@$(MAKE) --no-print-directory dependency-validate

dependency-validate: ## validate dependency groups, uv.lock coverage, and the uv pin
	@$(PY) tools/dependency_policy.py validate

audit: venv-dev venv-uv ## fail on unreviewed advisories; AUDIT_BASE_REF fails only new ones
	@$(PYTHON_DEV) tools/dependency_audit.py --uv '$(UV)' \
		$(if $(AUDIT_BASE_REF),--base-ref '$(AUDIT_BASE_REF)')

audit-raw: venv-dev venv-uv ## print strict raw findings for the locked graph and uv
	@temporary="$$(mktemp -d)"; trap 'find "$$temporary" -depth -delete' EXIT; \
		$(UV) export --quiet --locked --all-groups --no-emit-project \
			--format pylock.toml --output-file "$$temporary/pylock.toml"; \
		$(PYTHON_DEV) -m pip_audit --strict --progress-spinner off \
			--locked "$$temporary"; \
		$(PYTHON_DEV) -m pip_audit --strict --progress-spinner off --disable-pip \
			--require-hashes --requirement $(UV_REQUIREMENTS)

outdated: venv-uv ## list direct dependencies with newer releases
	@$(UV) tree --outdated --depth=1 --all-groups

format: venv-dev ## apply Ruff fixes and formatting
	@$(VENV_DEV)/$(BIN)/ruff check --fix $(PYTHON_SOURCES)
	@$(VENV_DEV)/$(BIN)/ruff format $(PYTHON_SOURCES)

format-check: venv-dev ## check formatting without changing files
	@$(VENV_DEV)/$(BIN)/ruff format --check $(PYTHON_SOURCES)

lint: venv-dev ## run Ruff lint checks
	@$(VENV_DEV)/$(BIN)/ruff check $(RUFF_OUTPUT) $(PYTHON_SOURCES)

typecheck: venv-dev ## run strict mypy over the runtime package
	@$(VENV_DEV)/$(BIN)/mypy

bandit: venv-dev ## scan runtime sources for common security defects
	@$(PYTHON_DEV) -m bandit -q -c pyproject.toml -r ssh_wrapper

syntax: venv-dev ## compile every maintained Python source
	@$(PYTHON_DEV) -m compileall -q $(PYTHON_SOURCES)

test: venv-test ## run the network-guarded test suite
	@$(PYTHON_TEST) tools/run_tests.py -q tests

test-full: venv-test ## run tests with branch coverage and the blocking floor
	@mkdir -p "$(ARTIFACTS)"
	@$(PYTHON_TEST) tools/run_tests.py tests --cov=ssh_wrapper \
		--cov-report=term-missing --cov-report=xml:$(ARTIFACTS)/coverage.xml \
		--cov-fail-under=$(COVERAGE_MIN)
	@$(PYTHON_TEST) -m coverage report --format=markdown > $(ARTIFACTS)/coverage-report.md

test-network-block: venv-test ## prove the unit-test network guard is active
	@$(PYTHON_TEST) tools/run_tests.py --probe

version-check: ## verify dynamic version ownership and changelog agreement
	@$(PY) tools/version.py check $(VERSION_ARGS)

release-notes: ## generate the exact current-version GitHub release body
	@mkdir -p "$(ARTIFACTS)"
	@$(PY) tools/version.py notes --repository kogeler/ssh-wrapper \
		--output "$(RELEASE_NOTES)"

build: venv-package ## build one deterministic wheel and normalized sdist
	@$(PY) tools/build_distributions.py --python $(PYTHON_PACKAGE) \
		--output dist --epoch "$(SOURCE_DATE_EPOCH)"

checksums: ## write the exact release SHA-256 inventory
	@$(PY) tools/checksums.py --directory dist

confinement-test: ## verify complete wheel and sdist contents
	@$(PY) tools/verify_distribution.py dist --epoch "$(SOURCE_DATE_EPOCH)"

package: build confinement-test checksums ## build and verify release distributions

smoke-wheel: venv-package venv-dev ## clean-install and type-check the built wheel
	@$(PY) tools/smoke_distribution.py --kind wheel --dist-dir dist \
		--python $(PY) --mypy $(VENV_DEV)/$(BIN)/mypy

smoke-sdist: venv-package venv-dev ## offline-build, clean-install, and type-check the sdist
	@$(PY) tools/smoke_distribution.py --kind sdist --dist-dir dist \
		--python $(PY) --build-python $(PYTHON_PACKAGE) \
		--mypy $(VENV_DEV)/$(BIN)/mypy

smoke: package smoke-wheel smoke-sdist ## exercise both release distributions

reproducibility: venv-package ## compare equivalent clean-tree builds byte-for-byte
	@$(PY) tools/verify_reproducible.py --python $(PYTHON_PACKAGE) \
		--epoch "$(SOURCE_DATE_EPOCH)"

docs-build: venv-docs ## build the documentation site with strict checks
	@$(VENV_DOCS)/$(BIN)/mkdocs build --strict

docs-audit: docs-build ## audit generated routes, links, anchors, and canonical URLs
	@$(PY) tools/audit_docs_site.py --site-dir site \
		--site-url https://kogeler.github.io/ssh-wrapper/

docs-serve: venv-docs ## serve documentation locally with live reload
	@$(VENV_DOCS)/$(BIN)/mkdocs serve

# Use the host service buses even when launched from a private application bus.
validate-actions: ## lint workflows in an immutable networkless container
	@test -n "$(CONTAINER)" || { printf '%s\n' 'Podman or Docker is required' >&2; exit 1; }
	@env -u DBUS_SESSION_BUS_ADDRESS -u DBUS_SYSTEM_BUS_ADDRESS \
		$(CONTAINER) run --rm --network=none --read-only --cap-drop=all \
		--security-opt=no-new-privileges --volume "$(CURDIR):/repo:ro,z" \
		--workdir /repo $(ACTIONLINT_IMAGE) -config-file .github/actionlint.yaml

acceptance-image: check-python ## build the isolated test-only SSH server image
	@test -n "$(CONTAINER)" || { printf '%s\n' 'Podman or Docker is required' >&2; exit 1; }
	@mkdir -p "$(VENV_ROOT)"
	@env -u DBUS_SESSION_BUS_ADDRESS -u DBUS_SYSTEM_BUS_ADDRESS \
		$(CONTAINER) build --file tests_acceptance/server/Containerfile \
		--iidfile "$(ACCEPTANCE_IMAGE_ID)" tests_acceptance/server

test-acceptance-support: venv-test ## test container-fixture policy without an engine or hardware
	@$(PYTHON_TEST) tools/run_tests.py -q tests/test_acceptance_support.py

test-acceptance: venv-test acceptance-image ## test the host client against a containerized SSH server
	@SSH_WRAPPER_TEST_CONTAINER="$(CONTAINER)" \
		SSH_WRAPPER_TEST_IMAGE="$$(< "$(ACCEPTANCE_IMAGE_ID)")" \
		SSH_WRAPPER_TEST_DEBUG="$(ACCEPTANCE_DEBUG)" \
		$(PYTHON_TEST) -m pytest -q -m acceptance tests_acceptance

test-fido: venv-test acceptance-image ## test the host FIDO client against the same container server
	@SSH_WRAPPER_TEST_CONTAINER="$(CONTAINER)" \
		SSH_WRAPPER_TEST_IMAGE="$$(< "$(ACCEPTANCE_IMAGE_ID)")" \
		SSH_WRAPPER_TEST_DEBUG="$(ACCEPTANCE_DEBUG)" \
		$(PYTHON_TEST) -m pytest -q -s -m fido tests_acceptance

quality: format-check lint typecheck bandit syntax version-check dependency-validate ## run static source and ownership gates

policy: lock-check validate-actions ## run lock and workflow policy gates

check: quality test test-network-block ## run source-quality and unit-test gates

ci: quality test-full test-network-block policy test-acceptance docs-audit audit smoke reproducibility ## run each complete Linux gate exactly once

clean: ## remove only project-owned generated state
	@for path in "$(VENV_DEV)" "$(VENV_TEST)" "$(VENV_PACKAGE)" \
		"$(VENV_DOCS)" "$(VENV_UV)" .pytest_cache .ruff_cache .mypy_cache \
		.artifacts build dist site coverage.xml .coverage htmlcov ssh_wrapper.egg-info; do \
		if [[ -d "$$path" ]]; then find "$$path" -depth -delete; \
		elif [[ -e "$$path" ]]; then unlink "$$path"; fi; \
	done
	@find ssh_wrapper tests tests_acceptance tools .github/scripts docs/site -type f \
		-path '*/__pycache__/*' -delete 2>/dev/null || true
	@find ssh_wrapper tests tests_acceptance tools .github/scripts docs/site -depth -type d \
		-name __pycache__ -empty -delete 2>/dev/null || true
