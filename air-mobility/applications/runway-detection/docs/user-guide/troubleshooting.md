<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Troubleshooting

## The UI Shows Disconnected Services

Check that the control app is running and that it can reach the detector
adapter and MQTT broker. For a separate control host, confirm `DETECTOR_URL`
and `MQTT_ADDRESS` point to reachable detector-host addresses and that firewall
rules allow TCP ports `8090` and `1883`. See [Remote Control Host](installation/remote-control-host.md).

## No Pipeline or No Detections

Confirm that the detector stack is running and that the selected pipeline is
in a running state. The default pipeline uses prepared demo images; run
`make -C detector_app demo-prereq` if those assets have not been downloaded.
Check the MQTT connection status and the configured input source. A high
confidence threshold can reduce the number of reported detections.

## Preview Is Missing or Stale

Check the selected pipeline's preview mode. **No display** intentionally
disables previews. Browser overlay uses source images; Pipeline split requests
previews from DLSPS. A stopped pipeline, unavailable source image, or delayed
preview can leave the preview blank or stale while the rest of the UI remains
available.

## Resource Readings Are Unavailable or Stale

Resource values come from Metrics Manager and depend on available hardware,
drivers, and reported metrics. Confirm Metrics Manager is enabled and running.
Some GPU or NPU readings are absent when the corresponding hardware or driver
is unavailable; stale values indicate that recent samples have not arrived.

## USB Camera Is Not Available

Connect the camera before starting the detector stack and verify that the host
exposes a `/dev/videoN` device. When starting a default USB input, set
`INPUT_TYPE=usb` and, if needed, `USB_CAMERA_DEVICE=/dev/videoN`. The camera
must be passed into the relevant containers and its supported format,
resolution, and frame rate selected in the UI.

## Downloads or Builds Fail Behind a Proxy

Check that `HTTP_PROXY`, `HTTPS_PROXY`, and `NO_PROXY` are set in the
environment used by the setup command. Registry pulls can also require proxy
configuration on the Docker daemon. See [Outbound Proxy for Setup](installation/same-machine.md#outbound-proxy-for-setup).