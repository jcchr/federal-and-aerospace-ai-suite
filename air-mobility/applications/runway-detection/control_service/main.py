# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One image, two deployment roles; neither requires a Docker socket."""

import argparse
import os

from aiohttp import web

import backend
import detector


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("control", "detector"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.role == "control":
        app = backend.create_app(
            os.environ.get("DETECTOR_URL", "http://control-adapter:8000"),
            mqtt_address=os.environ.get("MQTT_ADDRESS", "tcp://mosquitto:1883"),
            mqtt_topic=os.environ.get("MQTT_TOPIC", "runway/detections"),
            mqtt_username=os.environ.get("MQTT_USERNAME"), mqtt_password=os.environ.get("MQTT_PASSWORD"),
            removed_path=os.environ.get("REMOVED_PIPELINES_PATH"))
    else:
        app = detector.create_app(
            os.environ.get("IMAGE_ROOT", "/images"), os.environ.get("PREVIEW_ROOT", "/preview"),
            os.environ.get("DETECTOR_RUNTIME", "/detector/runtime"),
            os.environ.get("DLSPS_URL", "http://dlsps:8080"),
            os.environ.get("METRICS_URL", "http://metrics-manager:9090"),
            mqtt_address=os.environ.get("MQTT_PUBLISH_ADDRESS", "mosquitto:1883"),
            airport=os.environ.get("AIRPORT", "KATL"), source=os.environ.get("SOURCE", "arcgis"),
            capture_url=os.environ.get("CAMERA_CAPTURE_URL", "http://camera-capture:8000"))
    web.run_app(app, host=args.host, port=args.port, access_log=None, shutdown_timeout=5)


if __name__ == "__main__":
    main()