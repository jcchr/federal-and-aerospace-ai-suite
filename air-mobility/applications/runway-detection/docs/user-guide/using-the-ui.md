<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Use the Control UI

This page explains the dashboard and how to interpret its controls and
readings. For setup instructions, see [Install on One Computer](installation/same-machine.md)
or [Run the Control App on Another Computer](installation/remote-control-host.md).

![Runway Control dashboard with pipeline status, preview, detections, and resource readings](../images/runway_detection.png)

*Example screen with a running GPU pipeline. The displayed values are sample readings.*

## Dashboard at a Glance

| Area | Where to find it |
|---|---|
| Connection statuses | Top-right of the header |
| Pipeline cards and **New pipeline** | Strip below the header |
| Selected pipeline name, state, actions, and parameters | Upper-left of the main panel |
| Preview and frame details | Large center-left panel |
| Detections table and **Raw message** | Right-hand panel |
| Resource tiles, additional readings, and chart | Bottom panel |

## Connection, Performance, and Controls

The connection indicators report whether the UI is receiving live updates and
whether the detector and MQTT services are connected. If live updates are
reconnecting or disconnected, displayed pipeline and resource information may
not be current.

Each pipeline card can be selected to inspect that pipeline. The selected
pipeline's parameters identify its model, input type, and inference device.
Inference FPS measures detector throughput, not preview frame rate. Latency is
a rolling 10-second average from decoded frames entering inference through
metadata conversion; it excludes video decoding, MQTT delivery, and browser
rendering. These performance values may be unavailable when the pipeline is
not running or updates are stale.

Available pipeline actions depend on its current lifecycle state. Use them to
start, stop, or restart a pipeline. **New pipeline** opens a form for creating
a pipeline with:

- A pipeline name, model (`YOLO26` or `YOLO11`), and available OpenVINO device.
- An input source: 4K images, original images, video, RTSP, or an available USB camera.
- Input-specific settings such as frame rate, RTSP URI, and USB camera format,
  resolution, and frame rate.
- A confidence threshold from `0.00` to `1.00`.
- A preview mode: Browser overlay, Pipeline split, or No display.

## Interpret Previews and Detection Events

The preview mode determines how images are displayed. Browser overlay draws
boxes over source images in the UI; Pipeline split requests preview frames from
DLSPS; No display disables previews. Previews are sampled separately from
MQTT events, so the displayed image and latest detection event may represent
different frames. The source image name and time beneath the preview identify
the displayed sample.

Each detection-history entry corresponds to an MQTT event. Object rows include
the label, bounding-box `X`, `Y`, `W`, and `H` coordinates in image pixels,
and the model confidence shown as **Accuracy**. An event can contain no object
rows when no detections were produced. Expand **Raw message** to inspect the
latest event JSON, including source, timestamps, resolution, and object data
when present.

## Resource Readings

The Resources section shows readings reported by Metrics Manager for the
detector host. Its primary tiles are CPU load, GPU usage, NPU utilization,
system memory usage, and CPU package power. Select a tile to view its recent
history in the chart. Expand the readings to see additional CPU, GPU, NPU, and
memory measurements, including temperatures, frequencies, engine activity,
bandwidth, and memory totals when available.

Readings are hardware- and driver-dependent. A value can be **Unavailable** if
the metric is not provided, or **Stale** when it has not been refreshed
recently. These states do not by themselves mean inference has stopped.