<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Install on One Computer

This procedure runs the detector, detector-side adapter, MQTT broker, and
control app on one computer. The default configuration runs YOLO26 on the CPU
against prepared 4K images and publishes detections to the local Mosquitto
broker.

## Prerequisites

- Ubuntu 24.04 or 26.04 on x86-64, or WSL2.
- GNU Make and sudo access to install host prerequisites.
- Internet access for the initial container-image, model, and demo-data setup.

The `make -C detector_app prereq` target installs or checks Python 3, Docker
Engine, Docker Compose, and required host packages. It installs Intel GPU or
NPU drivers only when the corresponding hardware is detected. The target
prompts you to accept the YOLO model AGPL-3.0 terms before downloading. Set
`MODEL_LICENSE_ACCEPTED=1` only after accepting those terms to run the setup
non-interactively.

## Prepare and Start

Run these commands from repository directory:

```bash
make -C detector_app prereq
make -C detector_app demo-prereq
make -C detector_app run
make -C control_app run
```

The prerequisite target checks the host, prepares the models, builds the
control image, and pulls the runtime images. `demo-prereq` prepares the default
image sequence and video. The detector target starts inference services and
the detector-side adapter; the control target starts the browser UI.

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) on the host. The control app
binds to loopback by default. To stop the application:

```bash
make -C control_app stop
make -C detector_app stop
```

## Configuration

Set supported variables in the shell before running the relevant `make` target,
or in the application root `.env` file used by Compose. Common detector
settings include:

| Variable | Default | Description |
|---|---|---|
| `MODEL` | `yolo26` | Default pipeline model; `yolo11` is also available. |
| `DEVICE` | `CPU` | OpenVINO inference device. GPU and NPU choices require working drivers. |
| `INPUT_TYPE` | `4k` | Default pipeline input: `4k`, `original`, `video`, `rtsp`, or `usb`. |
| `INPUT_FRAMERATE` | `unlimited` | Playback pace for file or image-sequence input. |
| `RTSP_URI` | Empty | URI used for an RTSP input, for example `rtsp://camera/stream`. |
| `USB_CAMERA_DEVICE` | Empty | Optional host device such as `/dev/video0` for USB camera passthrough. |
| `CONFIDENCE` | `0.25` | Default minimum detection confidence, from `0` to `1`. |
| `METRICS_ENABLED` | `true` | Start Metrics Manager. |
| `MOSQUITTO_ENABLED` | `true` | Start the local MQTT broker. |

For example, to start the default pipeline with a reachable RTSP source:

```bash
INPUT_TYPE=rtsp RTSP_URI=rtsp://camera/stream make -C detector_app run
```

The control UI can also create additional pipelines with their own model, input,
device, confidence, and preview settings. See [Use the Control UI](../using-the-ui.md).
To run the detector without starting the browser control app, see
[Detector Only](detector-only.md).

## Outbound Proxy for Setup

If the host requires an HTTP(S) proxy to download images, models, or demo data,
export the proxy variables before running the setup targets:

```bash
export HTTP_PROXY="http://proxy.example.net:8080"
export HTTPS_PROXY="http://proxy.example.net:8080"
export NO_PROXY="localhost,127.0.0.1"
```

Replace the example proxy address and extend `NO_PROXY` for internal hosts or
services that must be reached directly.

Additionaly - before executing the `prereq` target - define proxy for docker 
daemon - even if it is not installed yet. The way how it can be done is
described [here](https://docs.docker.com/engine/daemon/proxy/).

Without this setting docker installed by this target won't be able to download
images and the target fails.

This covers outbound access needed during setup, not a reverse proxy in front
of the browser UI. The DLSPS startup command unsets proxy variables before
launching the server; runtime connections such as MQTT must be reachable using
the application's configured network path.

For a control app on a separate computer, also see [Remote Control Host](remote-control-host.md).