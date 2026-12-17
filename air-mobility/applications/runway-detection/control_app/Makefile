# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
.DEFAULT_GOAL := help
export HTTP_PROXY := $(or $(HTTP_PROXY),$(http_proxy))
export HTTPS_PROXY := $(or $(HTTPS_PROXY),$(https_proxy),$(HTTP_PROXY))
export NO_PROXY := $(or $(NO_PROXY),$(no_proxy))
ENV_FILE ?= $(if $(wildcard $(ROOT)/.env),$(ROOT)/.env,/dev/null)
DOCKER := bash "$(ROOT)/detector_scripts/docker.sh"
COMPOSE := $(DOCKER) compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml"

.PHONY: help prereq test test-ui build run stop
.NOTPARALLEL: prereq
help:
	@echo 'Control UI: make prereq (install host prerequisites and build), run, stop, test, test-ui'
prereq:
	$(MAKE) -C "$(ROOT)" host-prereq
	$(MAKE) build
test:
	PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$(ROOT)/control_service" python3 -m unittest discover -s "$(ROOT)/tests/control" -v
test-ui:
	node --test "$(ROOT)/tests/control/test_ui.mjs"
build:
	$(COMPOSE) build --build-arg HTTP_PROXY --build-arg HTTPS_PROXY --build-arg NO_PROXY
run:
	@detector_url="$${DETECTOR_URL:-}"; \
	  if [ -z "$$detector_url" ] && [ -f "$(ENV_FILE)" ] && [ "$(ENV_FILE)" != /dev/null ]; then detector_url=$$(awk -F= '$$1 == "DETECTOR_URL" { value=substr($$0,index($$0,"=")+1) } END { print value }' "$(ENV_FILE)"); fi; \
	  if [ -z "$$detector_url" ]; then \
	    network=$$($(DOCKER) compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" -f "$(ROOT)/compose/control.detector-network.yaml" config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["networks"]["detector"]["name"])') || exit; \
	    $(DOCKER) network inspect "$$network" >/dev/null 2>&1 || { $(DOCKER) network create "$$network" >/dev/null || $(DOCKER) network inspect "$$network" >/dev/null; } || exit; \
	    $(DOCKER) compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" -f "$(ROOT)/compose/control.detector-network.yaml" up -d --no-build; \
	  else \
	    docker compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" up -d --no-build; \
	  fi
stop:
	$(COMPOSE) down