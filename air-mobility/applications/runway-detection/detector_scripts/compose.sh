#!/usr/bin/env bash
set -Eeuo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
env_file=${ENV_FILE:-/dev/null}
if [[ -z ${ENV_FILE:-} && -f .env ]]; then env_file=$PWD/.env; fi
compose=(bash detector_scripts/docker.sh compose --project-name runway-detector --project-directory .
  --env-file "$env_file" -f compose/detector.yaml -f compose/detector.control-adapter.yaml)

case ${1:-} in
  run|adapter)
    export HOST_UID=$(id -u)
    export HOST_GID=$(id -g)
    export USB_DEVICE=${USB_CAMERA_DEVICE:-/dev/video0}
    if [[ ${INPUT_TYPE:-4k} == usb || -n ${USB_CAMERA_DEVICE:-} ]]; then
      if [[ ! $USB_DEVICE =~ ^/dev/video(0|[1-9][0-9]{0,3})$ || ! -c $USB_DEVICE ]]; then
        printf 'USB_CAMERA_DEVICE must identify an available /dev/videoN character device\n' >&2
        exit 1
      fi
    fi
    camera_overlay=$(mktemp "${TMPDIR:-/tmp}/runway-usb.XXXXXXXX.json")
    trap 'rm -f -- "$camera_overlay"' EXIT
    python3 detector_scripts/usb_devices.py > "$camera_overlay"
    if [[ $(<"$camera_overlay") != '{}' ]]; then compose+=(-f "$camera_overlay"); fi
    external_mqtt=false
    if [[ -n ${MQTT_HOST:-} || -n ${MQTT_USERNAME:-} || -n ${MQTT_PASSWORD_FILE:-} || -n ${MQTT_CONFIG_FILE:-} ]]; then
      export MQTT_HOST=${MQTT_HOST:-}
      export MQTT_TOPIC=${MQTT_TOPIC:-runway/detections}
      export MQTT_PUBLISH_ADDRESS=${MQTT_HOST:-mosquitto:1883}
      python3 -c 'import os; from detector_runtime.start_pipeline import mqtt_settings; mqtt_settings(os.environ)'
      external_mqtt=true
      compose+=(-f compose/detector.mqtt-external.yaml)
    fi
    services=(dlsps control-adapter camera-capture)
    disabled=()
    for service in metrics mosquitto; do
      if [[ $service == metrics ]]; then
        enabled=${METRICS_ENABLED:-true}
        name=metrics-manager
      else
        if [[ $external_mqtt == true ]]; then enabled=false; else enabled=${MOSQUITTO_ENABLED:-true}; fi
        name=mosquitto
      fi
      case $enabled in
        true)
          services+=("$name")
          if [[ $name == mosquitto ]]; then services+=(pipeline-starter); fi
          ;;
        false)
          disabled+=("$name")
          if [[ $name == mosquitto ]]; then
            if [[ $external_mqtt == true ]]; then
              services+=(pipeline-starter)
            else
              disabled+=(pipeline-starter)
            fi
          fi
          ;;
        *) printf 'Invalid %s setting: %s (expected true or false)\n' "$service" "$enabled" >&2; exit 1 ;;
      esac
    done
    gpu_found=false
    shopt -s nullglob
    for device in /dev/dri/renderD*; do
      if [[ -c $device ]]; then
        export GPU_GID=$(stat -c '%g' "$device")
        gpu_found=true
        compose+=(-f compose/detector.gpu.yaml)
        break
      fi
    done
    for device in /dev/accel/accel*; do
      if [[ -c $device ]]; then
        export NPU_GID=$(stat -c '%g' "$device")
        if [[ $gpu_found == true && $NPU_GID == "$GPU_GID" ]]; then
          compose+=(-f compose/detector.npu.shared.yaml)
        else
          compose+=(-f compose/detector.npu.yaml)
        fi
        break
      fi
    done
    if [[ -c /dev/dxg ]] && grep -qi microsoft /proc/sys/kernel/osrelease; then
      if [[ -d /usr/lib/wsl/lib && -d /usr/lib/wsl/drivers ]]; then
        image=$("${compose[@]}" config --images dlsps)
        image_env=$(bash detector_scripts/docker.sh image inspect "$image" --format '{{range .Config.Env}}{{println .}}{{end}}')
        export WSL_LD_LIBRARY_PATH=/usr/lib/wsl/lib
        while IFS= read -r entry; do
          if [[ $entry == LD_LIBRARY_PATH=* && -n ${entry#LD_LIBRARY_PATH=} ]]; then
            WSL_LD_LIBRARY_PATH+=":${entry#LD_LIBRARY_PATH=}"
          fi
        done <<< "$image_env"
        compose+=(-f compose/detector.wsl.yaml)
        if [[ ${METRICS_ENABLED:-true} == true ]]; then
          metrics_image=$("${compose[@]}" config --images metrics-manager)
          metrics_env=$(bash detector_scripts/docker.sh image inspect "$metrics_image" --format '{{range .Config.Env}}{{println .}}{{end}}')
          export METRICS_WSL_LD_LIBRARY_PATH=/usr/lib/wsl/lib
          while IFS= read -r entry; do
            if [[ $entry == LD_LIBRARY_PATH=* && -n ${entry#LD_LIBRARY_PATH=} ]]; then
              METRICS_WSL_LD_LIBRARY_PATH+=":${entry#LD_LIBRARY_PATH=}"
            fi
          done <<< "$metrics_env"
        fi
      else
        printf 'Warning: WSL GPU libraries or drivers are unavailable; GPU access is not configured\n' >&2
      fi
    fi
    mkdir -p -- "${MODEL_DIR:-./data/models}" "${IMAGE_DIR:-./data/images}"
    if [[ $1 == adapter ]]; then
      services=(dlsps control-adapter camera-capture)
      disabled=()
    fi
    network=$("${compose[@]}" config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["networks"]["default"]["name"])')
    if ! bash detector_scripts/docker.sh network inspect "$network" >/dev/null 2>&1; then
      bash detector_scripts/docker.sh network create "$network" >/dev/null || \
        bash detector_scripts/docker.sh network inspect "$network" >/dev/null
    fi
    if ((${#disabled[@]})); then
      "${compose[@]}" stop "${disabled[@]}"
    fi
    "${compose[@]}" up -d --no-build --pull never --remove-orphans "${services[@]}"
    ;;
  stop)
    "${compose[@]}" down --remove-orphans
    ;;
  *) printf 'Usage: %s {run|adapter|stop}\n' "$0" >&2; exit 2 ;;
esac