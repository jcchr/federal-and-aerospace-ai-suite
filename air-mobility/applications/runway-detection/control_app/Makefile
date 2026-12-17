# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
.DEFAULT_GOAL := help
export HTTP_PROXY := $(or $(HTTP_PROXY),$(http_proxy))
export HTTPS_PROXY := $(or $(HTTPS_PROXY),$(https_proxy),$(HTTP_PROXY))
export NO_PROXY := $(or $(NO_PROXY),$(no_proxy))
ENV_FILE ?= $(if $(wildcard $(ROOT)/.env),$(ROOT)/.env,/dev/null)
COMPOSE := docker compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml"

.PHONY: help prereq test test-ui build run stop
help:
	@echo 'Control UI: make prereq (build), run, stop, test, test-ui'
prereq: build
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
	    network=$$(docker compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" -f "$(ROOT)/compose/control.detector-network.yaml" config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["networks"]["detector"]["name"])') || exit; \
	    docker network inspect "$$network" >/dev/null 2>&1 || { docker network create "$$network" >/dev/null || docker network inspect "$$network" >/dev/null; } || exit; \
	    docker compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" -f "$(ROOT)/compose/control.detector-network.yaml" up -d --no-build; \
	  else \
	    docker compose --project-name control-app --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/control.yaml" up -d --no-build; \
	  fi
stop:
	$(COMPOSE) down