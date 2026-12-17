// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert/strict";
import {actionsFor, availableDevices, bbox, cameraModeOptions, eventParser, fpsForPipeline, latencyForPipeline, resourceView, formatReading, resourceHistory} from "../../control_ui/core.mjs";

test("camera choices contain only reported combinations", () => {
  const modes = [{format: "mjpeg", resolution: "3840x2160", framerate: "5/1"},
    {format: "mjpeg", resolution: "640x480", framerate: "30/1"},
    {format: "nv12", resolution: "640x480", framerate: "15/1"},
    {format: "other", resolution: "640x480", framerate: "30/1"}];
  assert.deepEqual(cameraModeOptions(modes, "mjpeg", "3840x2160"),
    {formats: ["mjpeg", "nv12"], resolutions: ["640x480", "3840x2160"], rates: ["5/1"]});
  assert.deepEqual(cameraModeOptions(modes, "nv12", "640x480").rates, ["15/1"]);
});

test("resource history retains five minutes and leaves gaps for stale or unavailable readings", () => {
  const history = resourceHistory([{time: 1, values: {}}, {time: 1000, values: {CPU: 2}}], {
    CPU: {state: "ok", value: 0}, GPU: {state: "stale", value: 42}, NPU: undefined,
  }, 301000);
  assert.deepEqual(history, [{time: 1000, values: {CPU: 2}},
    {time: 301000, values: {CPU: 0, GPU: null, NPU: null}}]);
});

test("available devices are deduplicated and CPU is listed first", () => {
  assert.deepEqual(availableDevices({devices: ["GPU", "NPU", "CPU", "GPU.0", "CPU"]}), ["CPU", "GPU", "GPU.0", "NPU"]);
  assert.deepEqual(availableDevices({devices: ["../bad", "GPU ", 42]}), []);
});

test("lifecycle controls allow removal only for failed pipelines", () => {
  assert.deepEqual(actionsFor(null), []);
  assert.deepEqual(actionsFor({state: "RUNNING"}), ["stop"]);
  assert.deepEqual(actionsFor({state: "ABORTED"}), []);
  assert.deepEqual(actionsFor({state: "ERROR"}), ["start", "remove"]);
  assert.deepEqual(actionsFor({state: "FAILED"}), ["start", "remove"]);
  assert.deepEqual(actionsFor({state: "COMPLETED"}), ["start"]);
  assert.deepEqual(actionsFor({desired: "stopped", state: "STOPPING"}), []);
});
test("FPS is shown only for a running pipeline", () => {
  const running = {state: "RUNNING", desired: "running", stats: {frame_fps: 18.25}};
  assert.equal(fpsForPipeline(running), 18.25);
  for (const state of ["STOPPED", "STOPPING", "ABORTED", "ERROR", "QUEUED", "UNKNOWN"])
    assert.equal(fpsForPipeline({...running, state, stats: {frame_fps: 18.25}}), null);
});

test("latency is shown only when a running pipeline has a valid sample", () => {
  assert.equal(latencyForPipeline({state: "RUNNING", stats: {latency_ms: 0}}), 0);
  assert.equal(latencyForPipeline({state: "RUNNING", stats: {latency_ms: 41.5}}), 41.5);
  for (const record of [null, {state: "STOPPED", stats: {latency_ms: 12}},
    {state: "RUNNING", stats: {}}, {state: "RUNNING", stats: {latency_ms: -1}}])
    assert.equal(latencyForPipeline(record), null);
});

test("boxes use source coordinates, support normalized results, and clip safely", () => {
  const resolution = {width: 640, height: 360};
  assert.deepEqual(bbox({x: 64, y: 36, w: 128, h: 72}, resolution), [.1, .1, .2, .2]);
  const normalized = bbox({detection: {bounding_box: {x_min: .1, y_min: .1, x_max: .3, y_max: .3}}}, resolution);
  normalized.forEach((value, index) => assert.ok(Math.abs(value - [.1, .1, .2, .2][index]) < 1e-8));
  assert.equal(bbox({x: 1, y: 1, w: -3, h: 4}, resolution), null);
  assert.equal(bbox({x: 1, y: 1, w: 3, h: 4}, null), null);
});
test("SSE handles chunk boundaries, CRLF, heartbeats and multiline data", () => {
  const events = [];
  const feed = eventParser((event, body) => events.push([event, body]));
  for (const chunk of [": heartbeat\r", "\n\r\n", "event: snapshot\r", "\ndata: {\r\ndata: \"pipelines\": []}\r\n\r", "\n"]) feed(chunk);
  assert.deepEqual(events, [["snapshot", {pipelines: []}]]);
});
test("resources preserve real zero, sentinel values, stale state and host identity", () => {
  const now = 1800000000000;
  const series = (name, value, host, tags = {}) => ({name, fields: {value}, tags: {host, ...tags}, timestamp: now * 1e6});
  const envelope = {state: "ok", sampled: now / 1000, payload: {metrics: {
    cpu: series("cpu_usage_user", 0, "detector", {cpu: "cpu-total"}),
    npu: series("npu_memory_bytes", -1, "detector"),
    other: series("cpu_usage_user", 99, "other-host", {cpu: "cpu-total"}),
  }}};
  const view = resourceView(envelope, "detector", now);
  assert.equal(view.groups[0].readings[0].value, 0);
  assert.equal(view.groups[0].readings[0].state, "ok");
  assert.equal(formatReading(view.groups[0].readings[0]), "0 %");
  assert.equal(view.groups[2].readings[2].value, null);
  assert.equal(view.groups[1].readings[0].state, "unavailable");
  assert.equal(resourceView(envelope, "detector", now + 6000).groups[0].readings[0].state, "stale");
  assert.equal(resourceView(envelope, "other-host", now).groups[0].readings[0].value, 99);
});

test("GPU engine labels identify CCS, RCS, VCS and BCS compute roles", () => {
  const now = 1800000000000;
  const metric = (name, engine) => ({name, fields: {value: 42}, tags: {host: "host-1", engine}, timestamp: now * 1e6});
  const envelope = {state: "ok", sampled: now / 1000, payload: {metrics: {
    ccs: metric("gpu_engine_usage_usage", "ccs"),
    rcs: metric("gpu_engine_usage_usage", "rcs"),
    vcs: metric("gpu_engine_usage_usage", "vcs"),
    bcs: metric("gpu_engine_usage_usage", "bcs"),
  }}};
  const gpu = resourceView(envelope, "host-1", now).groups.find(group => group.name === "GPU").readings;
  assert.equal(gpu.find(reading => reading.label === "Compute").displayLabel, "GPU compute / CCS");
  assert.equal(gpu.find(reading => reading.label === "Render").displayLabel, "GPU render / RCS");
  assert.equal(gpu.find(reading => reading.label === "Video").displayLabel, "GPU video / VCS");
  assert.equal(gpu.find(reading => reading.label === "Copy").displayLabel, "GPU copy / BCS");
  assert.equal(gpu.find(reading => reading.label === "Compute").value, 42);
});

test("resource labels identify the CPU, GPU, NPU and system memory they measure", () => {
  const now = 1800000000000;
  const metric = (name, tags = {}) => ({name, fields: {value: 1}, tags: {host: "host-1", ...tags}, timestamp: now * 1e6});
  const envelope = {state: "ok", sampled: now / 1000, payload: {metrics: {
    cpu_frequency: metric("cpu_frequency_avg_frequency_hz"),
    gpu_frequency: metric("gpu_frequency_cur_freq_hz", {type: "cur_freq", tile: "gt0"}),
    npu_bandwidth: metric("npu_bandwidth_bytes_per_second"),
    npu_memory: metric("npu_memory_bytes"),
    system_read: metric("memory_bandwidth_read_bytes_per_second"),
    system_write: metric("memory_bandwidth_write_bytes_per_second"),
    system_memory: metric("mem_used"),
  }}};
  const groups = resourceView(envelope, "host-1", now).groups;
  const reading = (name, label) => groups.find(group => group.name === name).readings.find(item => item.label === label);
  assert.equal(reading("CPU", "Frequency").displayLabel, "CPU frequency");
  assert.equal(reading("GPU", "Frequency").displayLabel, "GPU frequency");
  assert.equal(reading("NPU", "Bandwidth").displayLabel, "NPU bandwidth");
  assert.equal(reading("NPU", "Memory").displayLabel, "NPU memory");
  assert.equal(reading("Memory", "Read bandwidth").displayLabel, "System memory read bandwidth");
  assert.equal(reading("Memory", "Write bandwidth").displayLabel, "System memory write bandwidth");
  assert.equal(reading("Memory", "Used").displayLabel, "Used");
});