// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

export function availableDevices(payload) {
  const names = Array.isArray(payload?.devices) ? payload.devices : [];
  const valid = names.filter(name => typeof name === "string" && /^[A-Za-z0-9_.:-]{1,64}$/.test(name));
  return [...new Set(valid)].sort((a, b) => (a === "CPU" ? -1 : b === "CPU" ? 1 : a.localeCompare(b)));
}

export function cameraModeOptions(modes, format, resolution) {
  const valid = Array.isArray(modes) ? modes.filter(mode => mode &&
    ["mjpeg", "yuyv", "nv12"].includes(mode.format) &&
    typeof mode.resolution === "string" && /^[1-9][0-9]{0,3}x[1-9][0-9]{0,3}$/.test(mode.resolution) &&
    typeof mode.framerate === "string" && /^[1-9][0-9]{0,5}\/[1-9][0-9]{0,5}$/.test(mode.framerate)) : [];
  const formats = [...new Set(valid.map(mode => mode.format))];
  const resolutions = [...new Set(valid.filter(mode => mode.format === format).map(mode => mode.resolution))]
    .sort((first, second) => Number(first.split("x")[0]) - Number(second.split("x")[0]));
  const rates = [...new Set(valid.filter(mode => mode.format === format && mode.resolution === resolution).map(mode => mode.framerate))];
  return {formats, resolutions, rates};
}

export function fpsForPipeline(record) {
  if (!record || record.state !== "RUNNING") return null;
  return Number.isFinite(record.stats?.frame_fps) ? record.stats.frame_fps : null;
}

export function latencyForPipeline(record) {
  if (!record || record.state !== "RUNNING") return null;
  const latency = record.stats?.latency_ms;
  return Number.isFinite(latency) && latency >= 0 ? latency : null;
}

export function actionsFor(record) {
  if (!record) return [];
  if (record.state === "ABORTED") return [];
  if (record.state === "STOPPING") return [];
  if (["ERROR", "FAILED"].includes(record.state)) return ["start", "remove"];
  return ["ABORTED", "COMPLETED", "ERROR", "FAILED", "STOPPED"].includes(record.state) ? ["start"] : ["stop"];
}

export function bbox(object, resolution) {
  const width = Number(resolution?.width), height = Number(resolution?.height);
  if (!(width > 0 && height > 0)) return null;
  let box = [object.x, object.y, object.w, object.h];
  if (!box.every(value => typeof value === "number" && Number.isFinite(value))) {
    const bounds = object.detection?.bounding_box;
    if (!bounds) return null;
    box = [bounds.x_min * width, bounds.y_min * height,
      (bounds.x_max - bounds.x_min) * width, (bounds.y_max - bounds.y_min) * height];
  }
  if (!box.every(Number.isFinite) || box[2] <= 0 || box[3] <= 0) return null;
  const left = Math.max(0, Math.min(width, box[0])), top = Math.max(0, Math.min(height, box[1]));
  const right = Math.max(left, Math.min(width, box[0] + box[2]));
  const bottom = Math.max(top, Math.min(height, box[1] + box[3]));
  return right > left && bottom > top ? [left / width, top / height, (right - left) / width, (bottom - top) / height] : null;
}

export function eventParser(deliver) {
  let buffer = "";
  return chunk => {
    buffer += chunk.replace(/\r\n/g, "\n");
    buffer = buffer.replace(/\r\n/g, "\n");
    if (buffer.length > 16 * 1024 * 1024) throw new Error("Event stream exceeded its size limit");
    let end;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (data.length) deliver(event, JSON.parse(data.join("\n")));
    }
  };
}

function epoch(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) return 0;
  return numeric > 1e15 ? numeric / 1e6 : numeric > 1e12 ? numeric : numeric * 1000;
}

export function resourceView(envelope, selectedHost = "", now = Date.now()) {
  const raw = envelope?.payload?.metrics;
  const all = raw && typeof raw === "object" ? Object.values(raw).filter(value => value && typeof value === "object") : [];
  const hosts = [...new Set(all.map(item => item.tags?.host).filter(Boolean))].sort();
  const host = hosts.includes(selectedHost) ? selectedHost : hosts[0] || "";
  const series = all.filter(item => item.tags?.host === host);
  const overallStale = envelope?.state !== "ok" || !envelope?.sampled || now - envelope.sampled * 1000 > 5000;
  function metric(label, names, unit, {displayLabel = label, scale = 1, match = () => true, note = ""} = {}) {
    const candidates = series.filter(item => names.includes(item.name) && match(item.tags || {}));
    const item = candidates.sort((first, second) => epoch(second.timestamp) - epoch(first.timestamp))[0];
    const value = item?.fields?.value;
    const valid = typeof value === "number" && Number.isFinite(value) && value >= 0;
    const state = !valid ? "unavailable" : overallStale || now - epoch(item.timestamp) > 5000 ? "stale" : "ok";
    return {label, displayLabel, value: valid ? value * scale : null, unit, state, note,
      source: item?.name || names.join(" / "), tags: item?.tags || {}};
  }
  const total = tags => tags.cpu === "cpu-total";
  const frequency = {scale: 1e-6};
  const cpu = [
    metric("User", ["cpu_usage_user"], "%", {match: total}),
    metric("System", ["cpu_usage_system"], "%", {match: total}),
    metric("Idle", ["cpu_usage_idle"], "%", {match: total}),
    metric("Temperature", ["temp_temp"], "C", {match: tags => String(tags.sensor).startsWith("coretemp_package_id_")}),
    metric("Frequency", ["cpu_frequency_avg_frequency_hz"], "MHz", {
      ...frequency, displayLabel: "CPU frequency"}),
    metric("Package power", ["powerstat_package_current_power_consumption_watts", "rapl_power_power_w"], "W", {
      match: tags => tags.package_id === "0" || tags.domain === "package-0", note: "CPU package, not wall power"}),
  ];
  const engines = [
    ["Compute", /^(compute|ccs)(?:[0-9]+)?$/i], ["Render", /^(render|rcs)(?:[0-9]+)?$/i],
    ["Video", /^(video|vcs)(?:[0-9]+)?$/i], ["Copy", /^(copy|bcs|blitter)(?:[0-9]+)?$/i],
  ];
  const gpu = engines.map(([label, expression]) => metric(label, ["gpu_engine_usage_usage"], "%", {
    match: tags => expression.test(tags.engine),
    displayLabel: label === "Compute" ? "GPU compute / CCS" :
                  label === "Render" ? "GPU render / RCS" :
                  label === "Video" ? "GPU video / VCS" :
                  label === "Copy" ? "GPU copy / BCS" : label,
    note: "Newest matching engine; inspect source for device identity"}));
  gpu.push(metric("Frequency", ["gpu_frequency_cur_freq_hz"], "MHz", {
    ...frequency, displayLabel: "GPU frequency", match: tags => tags.type === "cur_freq"}));
  const npu = [metric("Utilization", ["npu_utilization"], "%"),
    metric("Bandwidth", ["npu_bandwidth_bytes_per_second"], "GB/s", {scale: 1e-9, displayLabel: "NPU bandwidth"}),
    metric("Memory", ["npu_memory_bytes"], "MiB", {scale: 1 / 1048576, displayLabel: "NPU memory"}),
    metric("SoC temperature", ["npu_temperature_c"], "C", {note: "SoC sensor; not necessarily isolated NPU temperature"})];
  const memory = [metric("Used", ["mem_used"], "GiB", {scale: 1 / 1073741824}),
    metric("Total", ["mem_total"], "GiB", {scale: 1 / 1073741824}),
    metric("Available", ["mem_available_percent"], "%"),
    metric("Read bandwidth", ["memory_bandwidth_read_bytes_per_second", "mem_read_bandwidth_bytes_per_second"], "GB/s", {scale: 1e-9, displayLabel: "System memory read bandwidth"}),
    metric("Write bandwidth", ["memory_bandwidth_write_bytes_per_second", "mem_write_bandwidth_bytes_per_second"], "GB/s", {scale: 1e-9, displayLabel: "System memory write bandwidth"})];
  return {hosts, host, groups: [{name: "CPU", readings: cpu}, {name: "GPU", readings: gpu},
    {name: "NPU", readings: npu}, {name: "Memory", readings: memory}]};
}

export function formatReading(reading) {
  if (reading.value === null) return "Unavailable";
  return `${reading.value.toLocaleString("en-US", {maximumFractionDigits: 1})} ${reading.unit === "C" ? "\u00b0C" : reading.unit}`;
}

export function resourceHistory(history, readings, now = Date.now()) {
  const values = Object.fromEntries(Object.entries(readings).map(([name, reading]) =>
    [name, reading?.state === "ok" && Number.isFinite(reading.value) ? reading.value : null]));
  return [...history.filter(sample => sample.time >= now - 300000 && sample.time < now), {time: now, values}];
}