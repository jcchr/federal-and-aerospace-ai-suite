# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Functions used to calculate latency for runway detection frames.

import json
import time

MARKER = "_runway_latency_started_ns"


class LatencyStart:
    def process(self, frame):
        frame.add_message(json.dumps({MARKER: time.monotonic_ns()}))
        return True


class LatencyFinish:
    def process(self, frame):
        finished = time.monotonic_ns()
        messages = [(message, json.loads(message)) for message in frame.messages()]
        markers = [(message, payload[MARKER]) for message, payload in messages
                   if isinstance(payload, dict) and MARKER in payload]
        # Keep instrumentation metadata out of the published detection messages.
        for message, _ in markers:
            frame.remove_message(message)
        if len(markers) != 1:
            return True
        started = markers[0][1]
        if type(started) is not int or started < 0 or started > finished:
            return True
        for message, payload in messages:
            if not isinstance(payload, dict) or MARKER in payload:
                continue
            payload["latency_ms"] = (finished - started) / 1_000_000
            frame.remove_message(message)
            frame.add_message(json.dumps(payload))
        return True