
# Runway Detection

Runway Detection is an edge computer-vision application for finding runways in
image sequences, video files, and live RTSP streams. It runs YOLO11 or YOLO26
OpenVINO models trained on LARD V2, publishes timestamped detections over MQTT,
and provides an operator UI for managing pipelines, viewing results, and
monitoring host and accelerator resources. The detector and control services
work together as one application while remaining deployable on separate hosts.

The default setup continuously processes prepared 4K demo images with YOLO26 on
the CPU and publishes detections to a local Mosquitto broker.

![Temporary Runway Detection UI screenshot placeholder](docs/images/runway_detection.png)

## Features

- **Runway detection:** YOLO11 and YOLO26 OpenVINO models trained on LARD V2.
- **Flexible sources:** looping image sequences, local video files, or live RTSP.
- **Hardware choice:** CPU by default, with Intel GPU and NPU options where available.
- **Detection events:** timestamped MQTT messages to the local broker or a configured external broker.
- **Operator control:** create, inspect, stop, and restart detector pipelines from the browser UI.
- **Pipeline performance:** FPS and a rolling 10-second average latency, measured from decoded frames entering inference through metadata conversion. Latency excludes decoding, MQTT delivery, and browser rendering.
- **Visual results:** source-image overlays, bounded split previews, or no-preview mode.
- **Resource monitoring:** CPU, memory, and available GPU/NPU telemetry through Metrics Manager.
- **Local operation:** after models, media, and container images are prepared, inference runs on the edge device without access to the Internet.

## Project Structure

```text
Makefile             Application-level check, clean, and test targets
control_app/         Control UI/API image build and lifecycle targets
detector_app/        Detector setup, media preparation, and lifecycle targets
control_service/     Control backend, detector adapter, contracts, and transport
control_ui/          Static browser UI, styles, icons, and client logic
detector_runtime/    Pipeline builder, image identity, and preview processing
detector_init/       OpenVINO model and demo-media preparation
detector_config/     DLSPS, MQTT, and model-processing configuration
detector_scripts/    Host checks, Docker wrapper, and Compose launcher
compose/             Detector/control services and hardware/network overlays
docker/              Control and preparation image definitions
tests/               Control and detector test suites
docs/                Architecture, setup, and operator guides
data/models/         Generated OpenVINO model assets - created by the prereq target
data/images/         Generated demo image sequences and video - created by the demo-prereq target
```

## Stack

| Component | Image | Role |
|-----------|---------------------|------|
| Control UI and API | `runway-control:local` | Serves the browser interface, pipeline controls, event stream, and resource views. |
| Detector-side adapter | `runway-control:local` | Connects the control service to DLSPS and Metrics Manager; serves source and preview images. |
| Pipeline starter | `intel/dlstreamer-pipeline-server` | Builds the configured input and inference pipeline, submits it to DLSPS, then exits. |
| Camera capture | `intel/dlstreamer-pipeline-server` | Provides on-demand USB camera video to the detector-side adapter. |
| DL Streamer Pipeline Server | `intel/dlstreamer-pipeline-server` | Runs the GStreamer inference pipeline and publishes detection metadata. |
| MQTT broker | `eclipse-mosquitto` by default, or external MQTT | Carries detection events to the control service and other subscribers. |
| Metrics Manager | `intel/metrics-manager` | Exposes host and available accelerator telemetry. |
| Detector init | `runway-init:local` | Downloads/converts models and prepares the demo image sequence and video. |

Runtime image tags and digests are pinned in [compose/detector.yaml](compose/detector.yaml).
The diagram shows the integrated runtime, including the control service and the
detector-side adapter:

![Runway Detection application architecture](docs/images/architecture.svg)

## Prerequisites

| Requirement | Notes |
|-------------|-------|
| Ubuntu x86-64 | Ubuntu 24.04 and 26.04 are validated; WSL2 is supported. |
| GNU Make and sudo | Needed to run the host prerequisite installer; `make` and `sudo` must already be available. |
| Python 3, Docker Engine, and Docker Compose | Installed or checked by the shared host prerequisite target; the current user needs Docker daemon access. |
| Internet access and disk space | Initial setup downloads container images, models, and demo images. |
| Intel GPU/NPU drivers | Optional; required only when selecting that accelerator. CPU is the default. |

Model preparation requires accepting the YOLO model's AGPL-3.0 terms. The
`prereq` target prompts before downloading. For unattended setup, set
`MODEL_LICENSE_ACCEPTED=1` only after accepting those terms.

## Quick Start

From this directory, prepare the detector, download the default demo dataset, and
start the detector stack:

```bash
make -C detector_app prereq
make -C detector_app demo-prereq
make -C detector_app run
```

Start the local control app. It joins the detector's local Compose
network by default and opens the UI on loopback:

```bash
make -C control_app run
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The default UI uses the
detector adapter and MQTT broker started with the detector stack. 

> [!NOTE]
> By default, the control app binds to `127.0.0.1` and is reachable only from the
> host. To access it from another machine, set `CONTROL_BIND` env variable before starting the
> control app. Bind to the host's reachable interface address, or use `0.0.0.0`
> to listen on all interfaces:
>
> ```bash
> CONTROL_BIND=0.0.0.0 make -C control_app run
> ```

> Then open `http://<host-ip>:8000` from the other machine. Expose port 8000 only
> on a trusted network and restrict access with a firewall.

Stop the services with:

```bash
make -C control_app stop
make -C detector_app stop
```

## Make Targets

Run these commands from the application root unless a target uses `-C`:

| Command | Purpose |
|---------|---------|
| `make check` | Offline readiness check for host, devices, models, media, and runtime images. |
| `make test` | Run detector, control API, and UI tests. |
| `make clean` | Remove generated data, `.env`, and Python caches under the configured application paths. |
| `make -C detector_app prereq` | Install/check shared host prerequisites and detector-specific drivers, prepare both models, build required images, and pull runtime images. |
| `make -C detector_app demo-prereq` | Download the selected LARD V2 test images and generate 4K frames and video. |
| `make -C detector_app run` / `stop` | Start or stop the detector stack and detector-side adapter. |
| `make -C detector_app test` | Run detector and host-prerequisite tests. |
| `make -C control_app prereq` | Install/check shared host prerequisites, then build the control UI/API image. |
| `make -C control_app run` / `stop` | Start or stop the local control app. |
| `make -C control_app test` / `test-ui` | Run the control backend/API tests or offline JavaScript UI tests. |

The root `make clean` removes generated model and image directories; stop the
services first and review any custom `DATA_DIR`, `MODEL_DIR`, or `IMAGE_DIR`.