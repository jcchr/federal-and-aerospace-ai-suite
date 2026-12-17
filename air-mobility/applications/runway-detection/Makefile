ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
SHELL := /bin/bash
.SHELLFLAGS := -Eeuo pipefail -c
.DEFAULT_GOAL := help
.NOTPARALLEL:
DATA_DIR ?= $(ROOT)/data
override DATA_DIR := $(abspath $(if $(filter /%,$(DATA_DIR)),$(DATA_DIR),$(ROOT)/$(DATA_DIR)))
MODEL_DIR ?= $(DATA_DIR)/models
override MODEL_DIR := $(abspath $(if $(filter /%,$(MODEL_DIR)),$(MODEL_DIR),$(ROOT)/$(MODEL_DIR)))
IMAGE_DIR ?= $(DATA_DIR)/images
override IMAGE_DIR := $(abspath $(if $(filter /%,$(IMAGE_DIR)),$(IMAGE_DIR),$(ROOT)/$(IMAGE_DIR)))

.PHONY: help clean test
.PHONY: help check clean test
.PHONY: host-prereq detector-host-prereq
help:
	@echo 'Run app targets with make -C detector_app <target> or make -C control_app <target>.'
	@echo 'Run make check here to check host prerequisites and prepared artifacts offline.'
	@echo 'Run make clean here to remove DATA_DIR, MODEL_DIR, IMAGE_DIR, .env, and Python caches.'

host-prereq:
	bash "$(ROOT)/detector_scripts/host_prereq.sh"

detector-host-prereq:
	bash "$(ROOT)/detector_scripts/host_prereq.sh" --detector

check:
	@MODEL_DIR="$(MODEL_DIR)" IMAGE_DIR="$(IMAGE_DIR)" PYTHONDONTWRITEBYTECODE=1 python3 "$(ROOT)/detector_scripts/check_prereq.py"

clean:
	@targets=("$(DATA_DIR)" "$(MODEL_DIR)" "$(IMAGE_DIR)"); \
	  project="$(ROOT)"; home="$$(realpath -m -- "$$HOME")"; \
	  for target in "$${targets[@]}"; do \
	    [[ -n $$target ]] || { echo 'Refusing to remove an empty path' >&2; exit 1; }; \
	    resolved="$$(realpath -m -- "$$target")"; \
	    [[ $$target == "$$resolved" && $$target != / && $$(dirname -- "$$target") != / && \
	       $$project/ != "$$target/"* && $$home/ != "$$target/"* && \
	       ! -L $$target && ( ! -e $$target || -d $$target ) ]] || \
	      { echo "Refusing to remove unsafe directory: $$target" >&2; exit 1; }; \
	  done; \
	  [[ ! -d $$project/.env || -L $$project/.env ]] || { echo 'Refusing to remove .env directory' >&2; exit 1; }; \
	  rm -rf -- "$${targets[@]}"; \
	  rm -f -- "$$project/.env"; \
	  for path in "$$project/detector_runtime" "$$project/detector_init" "$$project/control_service" "$$project/detector_scripts" "$$project/tests"; do \
	    [[ -d $$path && ! -L $$path ]] || continue; \
	    find "$$path" -type d -name __pycache__ -prune -exec rm -rf -- {} +; \
	  done

test:
	$(MAKE) -C "$(ROOT)/detector_app" test
	$(MAKE) -C "$(ROOT)/control_app" test
	$(MAKE) -C "$(ROOT)/control_app" test-ui