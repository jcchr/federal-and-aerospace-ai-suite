# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
SHELL := /bin/bash
.SHELLFLAGS := -Eeuo pipefail -c
.DEFAULT_GOAL := help
.NOTPARALLEL:

# Host folder for the FP16 OpenVINO IR models; mounted into the DLSPS container.
DATA_DIR ?= $(ROOT)/data
override DATA_DIR := $(abspath $(if $(filter /%,$(DATA_DIR)),$(DATA_DIR),$(ROOT)/$(DATA_DIR)))
MODEL_DIR ?= $(DATA_DIR)/models
override MODEL_DIR := $(abspath $(if $(filter /%,$(MODEL_DIR)),$(MODEL_DIR),$(ROOT)/$(MODEL_DIR)))
IMAGE_DIR ?= $(DATA_DIR)/images
override IMAGE_DIR := $(abspath $(if $(filter /%,$(IMAGE_DIR)),$(IMAGE_DIR),$(ROOT)/$(IMAGE_DIR)))
export MODEL_DIR IMAGE_DIR
AIRPORT ?= $(or $(shell awk -F= '$$1 == "AIRPORT" { value=substr($$0,index($$0,"=")+1) } END { print value }' "$(ROOT)/.env" 2>/dev/null),KATL)
SOURCE ?= $(or $(shell awk -F= '$$1 == "SOURCE" { value=substr($$0,index($$0,"=")+1) } END { print value }' "$(ROOT)/.env" 2>/dev/null),arcgis)
export AIRPORT SOURCE
export IMAGE_COUNT ?= 500
export DOWNLOAD_RETRIES ?= 3
export INPUT_TYPE ?= 4k
export INPUT_FRAMERATE ?= unlimited
export RTSP_URI ?=
export USB_CAMERA_DEVICE ?=
export USB_FORMAT ?= mjpeg
export USB_RESOLUTION ?= 640x480
export USB_FRAMERATE ?= 30/1
export MODEL ?= yolo26
export DEVICE ?= CPU
export CONFIDENCE ?= 0.25
export MODEL_LICENSE_ACCEPTED ?=
export MQTT_TOPIC ?= runway/detections
INIT_IMAGE := runway-init:local

# Build and init containers get the host proxy; HTTPS falls back to the HTTP proxy.
export HTTP_PROXY ?= $(http_proxy)
export HTTPS_PROXY ?= $(or $(https_proxy),$(HTTP_PROXY))
export NO_PROXY ?= $(no_proxy)
ENV_FILE ?= $(if $(wildcard $(ROOT)/.env),$(ROOT)/.env,/dev/null)
export ENV_FILE

.PHONY: help prereq host-prereq data models init-image demo-prereq images clean run adapter stop pull-images test control-image
help:
	@echo 'Runway detection'
	@echo
	@echo '  make prereq       Check host, prepare models and build the control-adapter image'
	@echo '  make demo-prereq  Download demo images and generate 4K images and video'
	@echo '  make run          Build adapter image if needed, then start the detector stack'
	@echo '  make stop         Stop the detector stack'
	@echo '  make test         Run detector and host prerequisite tests'
	@echo
	@echo 'Options: MODEL_DIR=<path> IMAGE_DIR=<path> AIRPORT=KATL SOURCE=arcgis IMAGE_COUNT=500'
	@echo '         INPUT_TYPE=original|4k|video|rtsp|usb INPUT_FRAMERATE=unlimited|1/1'
	@echo '         MODEL=yolo26 DEVICE=GPU CONFIDENCE=0.25 RTSP_URI=<uri>'
	@echo '         USB_CAMERA_DEVICE=/dev/video0 (optional camera passthrough)'
	@echo '         USB_FORMAT=mjpeg|raw USB_RESOLUTION=640x480 USB_FRAMERATE=30/1'
	@echo '         METRICS_ENABLED=true MOSQUITTO_ENABLED=true'
	@echo '         MQTT_HOST=<tcp://host:port or ssl://host:port> MQTT_TOPIC=runway/detections'

prereq: model-license host-prereq data models control-image pull-images
	@echo
	@echo "Prerequisites ready. OpenVINO FP16 models are in $(MODEL_DIR):"
	@for model in yolo11 yolo26; do printf '  %s\n' "$(MODEL_DIR)/$$model/model.xml"; done

model-license:
	@if [[ "$(MODEL_LICENSE_ACCEPTED)" == "1" ]]; then exit 0; fi; \
	  printf '%s\n' 'The YOLO11 and YOLO26 OpenVINO models are distributed under the GNU Affero General Public License v3.0 (AGPL-3.0).' 'Downloading and using these models may create AGPL-3.0 obligations, including making corresponding source available when required.' 'Do you accept the AGPL-3.0 terms and continue installation and downloading the models?'; \
	  answer=""; \
	  if [[ -t 0 ]]; then read -r -p 'Download models? [y/N]: ' answer; fi; \
	  case "$${answer:-}" in y|Y|yes|YES|Yes) ;; *) printf '%s\n' 'Model download cancelled. No AGPL-licensed models were downloaded.' >&2; exit 1;; esac

host-prereq:
	@bash "$(ROOT)/detector_scripts/host_prereq.sh"

pull-images:
	bash "$(ROOT)/detector_scripts/docker.sh" compose --project-name runway-detector --project-directory "$(ROOT)" --env-file "$(ENV_FILE)" -f "$(ROOT)/compose/detector.yaml" pull --policy always

data:
	@mkdir -p -- "$(DATA_DIR)"

control-image:
	$(MAKE) -C "$(ROOT)/control_app" build

run adapter: control-image

run:
	@bash "$(ROOT)/detector_scripts/compose.sh" run

adapter:
	@bash "$(ROOT)/detector_scripts/compose.sh" adapter

stop:
	@bash "$(ROOT)/detector_scripts/compose.sh" stop

test:
	cd "$(ROOT)" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests/detector -p 'test_*.py'
	bash "$(ROOT)/tests/detector/test_host_prereq.sh"

init-image:
	bash "$(ROOT)/detector_scripts/docker.sh" build -t $(INIT_IMAGE) \
	  --build-arg HTTP_PROXY --build-arg HTTPS_PROXY --build-arg NO_PROXY \
	  -f "$(ROOT)/docker/detector-init.Dockerfile" "$(ROOT)"

models: data init-image
	@mkdir -p -- "$(MODEL_DIR)"
	bash "$(ROOT)/detector_scripts/docker.sh" run --rm --user "$$(id -u):$$(id -g)" \
	  -e MODEL_ROOT=/models -e HOME=/tmp -e YOLO_CONFIG_DIR=/tmp/ultralytics \
	  -e HTTP_PROXY -e HTTPS_PROXY -e NO_PROXY \
	  -e http_proxy="$$HTTP_PROXY" -e https_proxy="$$HTTPS_PROXY" -e no_proxy="$$NO_PROXY" \
	  -v "$(MODEL_DIR):/models" \
	  $(INIT_IMAGE) /opt/runway/prepare_models.py

demo-prereq: images
	@env_file="$(ROOT)/.env"; \
	  [[ ! -L $$env_file && ( ! -e $$env_file || -f $$env_file ) ]] || { echo "Refusing to update unsafe .env: $$env_file" >&2; exit 1; }; \
	  temporary="$$(mktemp "$(ROOT)/.env.XXXXXX")"; \
	  trap 'rm -f -- "$$temporary"' EXIT; \
	  if [[ -f $$env_file ]]; then awk -F= '$$1 != "AIRPORT" && $$1 != "SOURCE"' "$$env_file" > "$$temporary"; fi; \
	  printf 'AIRPORT=%s\nSOURCE=%s\n' "$(AIRPORT)" "$(SOURCE)" >> "$$temporary"; \
	  chmod 600 "$$temporary"; \
	  mv -f -- "$$temporary" "$$env_file"; \
	  trap - EXIT
	@echo
	@echo "Demo prerequisites ready for $(AIRPORT)/$(SOURCE). Images and video are in $(IMAGE_DIR)."

images: data init-image
	@mkdir -p -- "$(IMAGE_DIR)"
	@devices=(); shopt -s nullglob; \
	  for device in /dev/dri/renderD*; do \
	    if [[ -c $$device ]]; then devices+=(--device "$$device:$$device" --group-add "$$(stat -c '%g' "$$device")"); fi; \
	  done; \
	  bash "$(ROOT)/detector_scripts/docker.sh" run --rm --user "$$(id -u):$$(id -g)" "$${devices[@]}" \
	  -e IMAGE_ROOT=/images -e AIRPORT -e SOURCE -e IMAGE_COUNT -e DOWNLOAD_RETRIES \
	  -e HTTP_PROXY -e HTTPS_PROXY -e NO_PROXY \
	  -e http_proxy="$$HTTP_PROXY" -e https_proxy="$$HTTPS_PROXY" -e no_proxy="$$NO_PROXY" \
	  -v "$(IMAGE_DIR):/images" \
	  $(INIT_IMAGE) /opt/runway/prepare_images.py
