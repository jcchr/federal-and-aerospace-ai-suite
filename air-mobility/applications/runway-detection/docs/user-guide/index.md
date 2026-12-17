<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Runway Detection User Guide

Runway Detection runs OpenVINO runway-detection pipelines on an edge computer.
Use the browser-based control app to create and manage pipelines, inspect
detections and previews, and monitor host and accelerator resources. The
detector and control app can run on the same computer or on separate computers.

![Runway Detection application architecture](../images/architecture.svg)

## Deploy and Use the Application

1. [Run the detector without the control UI](installation/detector-only.md) and
   receive detections over MQTT.
2. [Install on one computer](installation/same-machine.md) for the full local
   setup, including the default demo pipeline and optional outbound proxy settings.
3. [Run the control app on another computer](installation/remote-control-host.md)
   while keeping inference on the detector host.
4. [Use the control UI](using-the-ui.md) to create pipelines and understand
   detections, previews, performance, and resource readings.
5. See [Troubleshooting](troubleshooting.md) for common connection and data
   issues.

## Before You Start

The validated host platform is Ubuntu 24.04 or 26.04 on x86-64; WSL2 is also
supported. GNU Make and sudo must already be available to run the setup. The
`make -C detector_app prereq` and `make -C control_app prereq` install or check
Python 3, Docker Engine, Docker Compose, and required common host packages. The
detector setup additionally installs Intel GPU or NPU drivers only when the
corresponding hardware is detected. Internet access is needed for initial
image, model, and demo-data downloads.

Downloading the YOLO11 or YOLO26 models requires accepting their AGPL-3.0 terms.
The installer asks for acceptance unless `MODEL_LICENSE_ACCEPTED=1` is set after
you have accepted those terms.

<!--hide_directive
:::{toctree}
:hidden:

Install on One Computer <installation/same-machine.md>
Detector Only <installation/detector-only.md>
Remote Control Host <installation/remote-control-host.md>
Use the Control UI <using-the-ui.md>
Troubleshooting <troubleshooting.md>

:::
hide_directive-->