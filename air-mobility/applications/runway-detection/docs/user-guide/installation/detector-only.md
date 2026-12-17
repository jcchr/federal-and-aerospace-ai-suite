<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Run the Detector without the Control UI

Use this deployment when pipelines are configured at startup and detections
are consumed through MQTT rather than the browser UI. The detector stack still
starts its detector-side adapter, but it does not start the separate browser
control app.

## Prepare the Host

On the detector host, run:

```bash
make -C detector_app prereq
```

This target installs or checks host prerequisites, builds the model-preparation
and detector-side adapter images, prepares both YOLO models, and pulls the
DLSPS runtime images. It prompts for acceptance of the YOLO model AGPL-3.0
terms before downloading. The adapter image is built by this target even when
you do not start the browser control app.

For the default demo input, prepare the LARD V2 test data:

```bash
make -C detector_app demo-prereq
```

The default selection is airport `KATL`, source provider `arcgis`, and up to
500 images. To choose another airport or provider, set `AIRPORT`, `SOURCE`,
and optionally `IMAGE_COUNT` when preparing the data:

```bash
AIRPORT=KJFK SOURCE=bingmaps IMAGE_COUNT=500 make -C detector_app demo-prereq
```

Supported LARD V2 source providers are `arcgis`, `bingmaps`, `flsim`, `ges`,
and `xplane`. `AIRPORT` is a four-character airport code. The selected airport
and provider are saved in the application `.env` file and used by image-sequence
pipelines.
`IMAGE_COUNT` sets the maximum number of images downloaded for a given combination
of airport and source. If not set - the limit is set to 500 images.

## Select the Model and Input

The default model is YOLO26 on the CPU. Set `MODEL` to `yolo11` or `yolo26`,
and `DEVICE` to an available OpenVINO device such as `CPU`, `GPU`, or `NPU`.
Accelerator options require supported hardware and drivers. For example:

```bash
MODEL=yolo11 DEVICE=CPU INPUT_TYPE=original make -C detector_app run
```

The detector run target starts the configured pipeline automatically. Use
`INPUT_TYPE` to select its source:

| `INPUT_TYPE` | Source and configuration |
|---|---|
| `4k` | Loop over the prepared 4K images. This is the default. |
| `original` | Loop over the prepared original-resolution images. |
| `video` | Loop over the generated `video/runway.mp4` demo video. |
| `rtsp` | Read a live stream; set `RTSP_URI` to a reachable, credential-free `rtsp://` or `rtsps://` URI. |
| `usb` | Read a host camera; set `USB_CAMERA_DEVICE`, and optionally `USB_FORMAT`, `USB_RESOLUTION`, and `USB_FRAMERATE`. |

For image-sequence and demo-video inputs, `demo-prereq` downloads and prepares
the selected LARD V2 images and stores them under `IMAGE_DIR` (default:
`data/images`). `SOURCE` selects the LARD V2 provider; `INPUT_TYPE` selects
whether the pipeline uses original images, converted 4K images, or the prepared
video. For `rtsp` and `usb`, the airport and provider settings are not used as
the live video source.

Other useful startup settings include `INPUT_FRAMERATE` (`unlimited` by
default) and `CONFIDENCE` (`0.25` by default). 

## Receive Detection Events

By default, the detector publishes JSON events to the local Mosquitto broker on
port `1883`, using topic `runway/detections`. Install an MQTT client such as
`mosquitto_sub` (provided by the `mosquitto-clients` package) and subscribe on
the detector host:

```bash
mosquitto_sub -h 127.0.0.1 -p 1883 -t runway/detections -v
```

Events include detection objects and frame metadata such as source, timestamp,
and resolution. Frames with no detections can still produce an event with an
empty object list. Change the topic with `MQTT_TOPIC`.

To publish directly to an external anonymous MQTT broker instead, set
`MQTT_HOST` and optionally `MQTT_TOPIC` when starting the detector:

```bash
MQTT_HOST=tcp://broker.example.net:1883 MQTT_TOPIC=runway/detections make -C detector_app run
```

`MQTT_HOST` accepts a hostname or a `tcp://` or `ssl://` address. For example,
`ssl://broker.example.net:8883` enables TLS with server-certificate validation
against the container's system CA certificates. Setting `MQTT_HOST` disables
the local Mosquitto service; ensure the detector host can reach the external
broker. MQTT username/password authentication is not supported by this
deployment.

The bundled Mosquitto configuration allows anonymous connections and does not
persist messages. Restrict its network access to trusted consumers. 

Stop the detector services with:

```bash
make -C detector_app stop
```