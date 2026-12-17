<!--
SPDX-FileCopyrightText: (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
-->

# Run the Control App on Another Computer

In this deployment, the detector host runs DLSPS, the detector-side adapter,
and the MQTT broker. A separate control host runs the browser UI and its API.
The control host connects to the detector adapter over HTTP and to the broker
over MQTT; it does not join the detector host's Docker network.

Use routable host addresses that are reachable from the containers on the other
computer. The addresses below are examples; replace them with addresses from
your network.

## Start the Detector Host

Prepare the detector host as described in [Install on One Computer](same-machine.md).
The demo data is optional if you will configure another input in the UI.

Bind the detector adapter to an interface reachable from the control host, then
start the detector services:

```bash
DETECTOR_BIND=192.0.2.10 make -C detector_app run
```

The detector adapter listens on port `8090` by default, and the local MQTT
broker is published on port `1883`. The adapter normally binds to `127.0.0.1`,
so set `DETECTOR_BIND` to the detector host's reachable address for this
deployment.

## Configure and Start the Control Host

The control host needs Ubuntu 24.04 or 26.04 on x86-64, GNU Make, and sudo.
Running `make -C control_app prereq` installs or checks the shared host
prerequisites, including Python 3, Docker Engine, and Docker Compose, then builds
the control image. It does not install detector-only GPU or NPU drivers.

Build the control image on the control host:

```bash
make -C control_app prereq
```

Configure the control app with addresses for the detector host and choose which
interface should serve the UI. These can be exported in the shell or set in the
application root `.env` file:

```bash
export DETECTOR_URL="http://192.0.2.10:8090"
export MQTT_ADDRESS="tcp://192.0.2.10:1883"
export CONTROL_BIND="192.0.2.20"
make -C control_app run
```

`DETECTOR_URL` selects the remote detector adapter; `MQTT_ADDRESS` points to
the detector host's broker. `CONTROL_BIND` defaults to loopback. Use a
reachable control-host interface address, or `0.0.0.0` to listen on all
interfaces, only when that is appropriate for your network. The UI port is
`8000` by default.

Open `http://192.0.2.20:8000` from an operator workstation, replacing the
example address with the control host's actual address. Stop the control app
with `make -C control_app stop` and the detector services with
`make -C detector_app stop` on their respective hosts.

## Network and Proxy Requirements

Allow the control host to reach the detector adapter on TCP port `8090` and
the MQTT broker on TCP port `1883`. Allow operator workstations to reach the
control app on TCP port `8000`. Restrict access with host or network firewalls
to trusted clients; do not expose service ports broadly. DLSPS and Metrics
Manager do not need to be directly reachable from the control host.

The outbound proxy variables are the same as for a single-computer setup. Set
them on each host that needs proxy access for its own image builds or downloads.
For setup instructions, see [Outbound Proxy for Setup](same-machine.md#outbound-proxy-for-setup).
If the control host uses a proxy at runtime, make sure the detector address is
configured to bypass it and that direct network access between the hosts is
permitted.