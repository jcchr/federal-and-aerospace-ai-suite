// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import {actionsFor, availableDevices, bbox, cameraModeOptions, eventParser, fpsForPipeline, latencyForPipeline, resourceView, formatReading, resourceHistory} from "./core.mjs?v=28";
import {icon} from "./icons.mjs?v=18";

const element = id => document.getElementById(id);
const state = {pipelines: new Map(), selected: null, connected: false, pending: new Set(),
  services: {}, metrics: null, host: "", revision: 0, stream: null, previewAbort: null,
  previewBusy: false, previewPending: null, previewKey: null, shownPayload: null,
  listSignature: null, actionSignature: null, previewProblem: null, shownSample: null,
  devices: [], cameras: [], cameraModes: [], cameraModeDevice: "", cameraModeRevision: 0, cameraModeStatus: "",
  resourcesExpanded: false, resourceMetric: "CPU", resourceHistory: [], resourceHistoryHost: "",
  snapshotReceived: 0, latencyExpired: false};
for (const node of document.querySelectorAll("[data-icon]")) node.replaceChildren(icon(node.dataset.icon));

function node(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}
function notify(message) {
  element("notification").hidden = !message;
  element("notification").querySelector("span").textContent = message || "";
}
function formatTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Unavailable" : date.toLocaleTimeString([], {hour12: false});
}
function selected() { return state.pipelines.get(state.selected); }
function liveLatency(record) {
  return state.connected && Date.now() - state.snapshotReceived < 5000 ? latencyForPipeline(record) : null;
}
async function api(path, options = {}) {
  const response = await fetch(path, {...options, headers: {...options.headers, ...(options.body ? {"Content-Type": "application/json"} : {})}, cache: "no-store"});
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(`${body.error || "Request failed"} (${response.status})`);
  }
  return response.status === 204 ? null : response.json();
}
function setStatus(id, text, online, warning = false) {
  element(id).textContent = text;
  element(id).dataset.state = online ? "online" : warning ? "warning" : "offline";
}
function renderHealth() {
  setStatus("stream-status", state.connected ? "Live updates" : "Reconnecting", state.connected, false);
  setStatus("detector-status", "Detector", state.connected && state.services.detector === "connected");
  setStatus("mqtt-status", "MQTT", state.connected && state.services.mqtt === "connected");
}
function renderPipelines() {
  const items = [...state.pipelines.values()];
  items.sort((first, second) => Number(second.state === "RUNNING") - Number(first.state === "RUNNING"));
  const signature = JSON.stringify([state.selected, items.map(record => [record.id, record.config.name, record.state, record.config.device])]);
  if (state.listSignature !== signature) {
    state.listSignature = signature;
    element("pipeline-count").textContent = String(items.length);
    const buttons = items.map(record => {
      const button = node("button", "pipeline-item");
      button.type = "button";
      button.setAttribute("aria-pressed", String(record.id === state.selected));
      button.title = record.config.name;
      button.append(node("strong", "", record.config.name));
      const status = node("small", "");
      status.dataset.live = String(record.state === "RUNNING");
      status.append(node("span", "pipeline-state", `${record.state} / ${record.config.device}`), node("span", "pipeline-fps"));
      button.append(status);
      button.addEventListener("click", () => selectPipeline(record.id));
      return button;
    });
    element("pipeline-list").replaceChildren(...(buttons.length ? buttons : [node("p", "muted", "No pipelines")]));
  }
  element("pipeline-list").querySelectorAll(".pipeline-fps").forEach((item, index) => {
    const fps = fpsForPipeline(items[index]);
    const latency = liveLatency(items[index]);
    item.textContent = `${fps === null ? "\u2014" : fps.toFixed(1)} FPS \u00b7 ${latency === null ? "\u2014" : latency.toFixed(1)} ms`;
    item.title = "Decoded-frame-to-result latency, 10-second average";
  });
}
function resetPreview(message = "Waiting for image") {
  state.revision += 1;
  state.previewAbort?.abort();
  state.previewPending = null;
  state.previewKey = null;
  state.shownPayload = null;
  state.shownSample = null;
  state.previewProblem = null;
  const canvas = element("preview");
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
  canvas.hidden = true;
  element("preview-empty").hidden = false;
  element("preview-empty").querySelector("strong").textContent = message;
  element("preview-status").hidden = true;
  element("frame-name").textContent = "\u2014";
  element("frame-time").textContent = "\u2014";
  renderDetections(null);
}
function selectPipeline(id) {
  if (state.selected !== id) {
    state.selected = id;
    resetPreview();
  }
  renderPipelines();
  renderSelected();
}
function actionButton(action, record) {
  const names = {start: ["play", "Start"], stop: ["square", "Stop"], remove: ["trash-2", "Remove"]};
  const [glyph, label] = names[action];
  const button = node("button", "text-button");
  button.type = "button";
  button.title = `${label} pipeline`;
  button.setAttribute("aria-label", `${label} pipeline`);
  button.disabled = !state.connected || state.pending.has(record.id);
  button.append(icon(glyph));
  button.append(node("span", "", label));
  button.addEventListener("click", () => lifecycle(record.id, action));
  return button;
}
function renderSelected() {
  const record = selected();
  element("selected-name").replaceChildren(icon("camera"), node("span", "", record?.config.name || "No pipeline selected"));
  element("selected-state").textContent = record?.state || "\u2014";
  element("selected-state").dataset.state = record?.state || "";
  const actionSignature = JSON.stringify([record?.id, record?.state, state.connected, state.pending.has(record?.id)]);
  if (actionSignature !== state.actionSignature) {
    state.actionSignature = actionSignature;
    element("pipeline-actions").replaceChildren(...actionsFor(record).map(action => actionButton(action, record)));
  }
  element("footer-pipeline").textContent = record?.id?.slice(0, 8) || "\u2014";
  const fps = fpsForPipeline(record);
  const latency = liveLatency(record);
  const values = record ? [record.config.model.toUpperCase(), record.config.input_type === "rtsp" ? "RTSP" : record.config.input_type.toUpperCase(), record.config.device,
    fps === null ? "\u2014" : fps.toFixed(1), latency === null ? "\u2014" : `${latency.toFixed(1)} ms`] : ["\u2014", "\u2014", "\u2014", "\u2014", "\u2014"];
  element("pipeline-parameters").querySelectorAll("dd").forEach((item, index) => { item.textContent = values[index]; });
  if (!record) { resetPreview("Select a pipeline"); return; }
  if (record.error) notify(record.error);
  renderDetections(record);
  if (record.config.preview_mode === "none") {
    if (!element("preview").hidden || element("preview-empty").querySelector("strong").textContent !== "Preview disabled") resetPreview("Preview disabled");
    renderDetections(record);
    return;
  }
  if (!state.shownPayload && !state.previewBusy) {
    element("preview-empty").querySelector("strong").textContent = record.state === "STOPPED" ? "Pipeline stopped" : "Waiting for image";
  }
  queuePreview(record);
  refreshPreviewStatus();
}
function refreshPreviewStatus() {
  const record = selected();
  if (!record || record.config.preview_mode === "none" || !state.shownPayload) return;
  const sampled = state.shownSample;
  const threshold = record.config.preview_mode === "split" ? 3000 : 5000;
  const message = state.previewProblem || (!state.connected ? "Updates disconnected" :
    ["ABORTED", "COMPLETED", "ERROR", "FAILED", "STOPPED"].includes(record.state) ? "Pipeline stopped" :
    sampled && Date.now() - sampled * 1000 > threshold ? "Stale preview" : "");
  element("preview-status").textContent = message;
  element("preview-status").hidden = !message;
}
function renderDetections(record) {
  const history = Array.isArray(record?.detection_history) ? record.detection_history : record?.latest ? [record.latest] : [];
  const latest = history[0];
  element("detection-count").textContent = String(history.length);
  element("detection-source").textContent = "Latest MQTT";
  element("detection-time").textContent = latest?.system_timestamp ? formatTime(latest.system_timestamp) : latest ? "Received" : "No results";
  element("raw-message").textContent = latest ? JSON.stringify(latest, null, 2) : "{}";
  const table = node("table", "detection-table");
  const header = node("thead"), headerRow = node("tr");
  ["Label", "X", "Y", "W", "H", "Accuracy"].forEach(label => {
    const cell = node("th", "", label);
    cell.scope = "col";
    headerRow.append(cell);
  });
  header.append(headerRow);
  table.append(header);
  const entries = history.map(payload => {
    const entry = node("tbody", "inference-entry");
    entry.title = payload.system_timestamp ? formatTime(payload.system_timestamp) : "Received";
    const objects = Array.isArray(payload.objects) ? payload.objects : [];
    const rows = objects.map((object, index) => {
      const row = node("tr");
      const confidence = object.detection?.confidence;
      const box = bbox(object, payload.resolution);
      const values = box ? [box[0] * payload.resolution.width, box[1] * payload.resolution.height, box[2] * payload.resolution.width, box[3] * payload.resolution.height] : [];
      const label = object.detection?.label || object.roi_type || `Object ${index + 1}`;
      const accuracy = typeof confidence === "number" && Number.isFinite(confidence) ? `${(confidence * 100).toFixed(1)}%` : "\u2014";
      row.append(node("td", "", label), ...[0, 1, 2, 3].map(position => node("td", "", Number.isFinite(values[position]) ? String(Math.round(values[position])) : "\u2014")), node("td", "", accuracy));
      return row;
    });
    if (rows.length) entry.append(...rows);
    else {
      const row = node("tr"), cell = node("td", "muted", "No objects detected");
      cell.colSpan = 6;
      row.append(cell);
      entry.append(row);
    }
    return entry;
  });
  if (!entries.length) {
    const empty = node("tbody"), row = node("tr"), cell = node("td", "muted", "No detections");
    cell.colSpan = 6;
    row.append(cell);
    empty.append(row);
    entries.push(empty);
  }
  table.append(...entries);
  const list = element("detections"), scroll = list.scrollTop;
  list.replaceChildren(table);
  list.scrollTop = scroll;
}
function queuePreview(record) {
  const overlay = record.config.preview_mode === "browser-overlay";
  const payload = record.latest;
  const identifier = overlay ? payload?.image_id : record.preview?.preview_id;
  if (!identifier || !record.run_id) return;
  const key = `${record.id}:${record.run_id}:${overlay ? payload.timestamp : identifier}`;
  if (key === state.previewKey) return;
  state.previewPending = {record, payload, identifier, overlay, key, revision: state.revision,
    sampled: overlay ? record.received : record.preview.created};
  if (!state.previewBusy) void loadPreview();
}
async function loadPreview() {
  const job = state.previewPending;
  if (!job) return;
  state.previewPending = null;
  state.previewBusy = true;
  const abort = new AbortController();
  state.previewAbort = abort;
  let bitmap;
  try {
    const parameter = job.overlay ? "image_id" : "preview_id";
    const response = await fetch(`/api/pipelines/${job.record.id}/image?${parameter}=${encodeURIComponent(job.identifier)}`, {signal: abort.signal, cache: "no-store"});
    if (!response.ok) throw new Error(response.status === 404 ? "Frame expired; waiting for next image" : "Preview unavailable");
    bitmap = await createImageBitmap(await response.blob());
    if (job.revision !== state.revision || selected()?.run_id !== job.record.run_id) return;
    const canvas = element("preview");
    canvas.width = Math.min(bitmap.width, 1920);
    canvas.height = Math.round(bitmap.height * canvas.width / bitmap.width);
    const context = canvas.getContext("2d");
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    if (job.overlay) {
      context.lineWidth = Math.max(2, canvas.width / 550);
      context.strokeStyle = "#72e4df";
      context.font = `${Math.max(14, canvas.width / 85)}px sans-serif`;
      for (const object of job.payload.objects || []) {
        const box = bbox(object, job.payload.resolution);
        if (!box) continue;
        const [left, top, width, height] = [box[0] * canvas.width, box[1] * canvas.height, box[2] * canvas.width, box[3] * canvas.height];
        context.strokeRect(left, top, width, height);
        const label = String(object.detection?.label || object.roi_type || "runway").slice(0, 50);
        const confidence = object.detection?.confidence;
        const text = label + (typeof confidence === "number" ? ` ${(confidence * 100).toFixed(0)}%` : "");
        const labelWidth = Math.min(canvas.width, context.measureText(text).width + 12);
        const labelTop = Math.max(0, top - 24), labelLeft = Math.min(left, canvas.width - labelWidth);
        context.fillStyle = "#72e4df";
        context.fillRect(labelLeft, labelTop, labelWidth, 24);
        context.fillStyle = "#102731";
        context.fillText(text, labelLeft + 6, labelTop + 17, labelWidth - 8);
      }
    }
    state.shownPayload = job.payload || {};
    state.shownSample = job.sampled;
    state.previewProblem = null;
    state.previewKey = job.key;
    canvas.hidden = false;
    element("preview-empty").hidden = true;
    refreshPreviewStatus();
    element("frame-name").textContent = job.overlay ? job.identifier : `Annotated preview / ${job.identifier.split("/").at(-1)}`;
    element("frame-time").textContent = job.overlay ? formatTime(job.payload.system_timestamp) : formatTime(job.record.preview.created * 1000);
  } catch (error) {
    if (error.name !== "AbortError" && job.revision === state.revision) {
      state.previewProblem = error.message;
      element("preview-status").textContent = error.message;
      element("preview-status").hidden = false;
    }
  } finally {
    bitmap?.close();
    state.previewBusy = false;
    if (state.previewPending?.key === state.previewKey) state.previewPending = null;
    if (state.previewPending) void loadPreview();
  }
}
function resourceTile(title, reading, detail, extraLabel = "") {
  const tile = node("article", "resource-tile");
  tile.dataset.state = reading?.state || "unavailable";
  tile.title = reading ? `${reading.source}\n${JSON.stringify(reading.tags)}${reading.note ? "\n" + reading.note : ""}` : extraLabel;
  tile.append(node("h3", "", title));
  tile.append(node("strong", "", reading ? formatReading(reading) : "Unavailable"));
  if (detail || extraLabel) tile.append(node("small", "", detail || extraLabel));
  return tile;
}
function renderResourceChart(reading) {
  const chart = element("resource-chart");
  chart.hidden = state.resourcesExpanded;
  if (chart.hidden) return;
  const canvas = element("resource-chart-canvas");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.scale(ratio, ratio);
  const now = Date.now(), left = 48, right = width - 8, top = 10, bottom = height - 24;
  const samples = state.resourceHistory.filter(sample => sample.time >= now - 300000);
  const values = samples.map(sample => sample.values[state.resourceMetric]).filter(Number.isFinite);
  const maximum = reading?.unit === "%" ? Math.max(100, ...values) : Math.max(1, ...values) * 1.1;
  const unit = reading?.unit || ({CPU: "%", GPU: "%", NPU: "%", "System memory": "GiB", Power: "W"})[state.resourceMetric];
  element("resource-chart-title").textContent = `${state.resourceMetric} usage`;
  element("resource-chart-current").textContent = reading ? formatReading(reading) : "Unavailable";
  canvas.setAttribute("aria-label", `${state.resourceMetric} usage over the last five minutes, ${values.length} available samples`);
  context.font = "10px ui-monospace, monospace";
  context.fillStyle = "#b2c2d7";
  context.strokeStyle = "#415977";
  context.lineWidth = 1;
  context.textAlign = "right";
  for (let tick = 0; tick <= 2; tick++) {
    const y = top + (bottom - top) * tick / 2;
    context.beginPath(); context.moveTo(left, y); context.lineTo(right, y); context.stroke();
    context.fillText(`${Number((maximum * (1 - tick / 2)).toFixed(1))}`, left - 6, y + 3);
  }
  context.textAlign = "left";
  context.fillText(unit, 0, top + 3);
  context.fillText("-5 min", left, height - 4);
  context.textAlign = "right";
  context.fillText("now", right, height - 4);
  context.strokeStyle = "#72e4df";
  context.lineWidth = 2;
  context.beginPath();
  let drawing = false;
  for (const sample of samples) {
    const value = sample.values[state.resourceMetric];
    if (!Number.isFinite(value)) { drawing = false; continue; }
    const x = left + (sample.time - (now - 300000)) / 300000 * (right - left);
    const y = bottom - value / maximum * (bottom - top);
    if (drawing) context.lineTo(x, y); else context.moveTo(x, y);
    drawing = true;
  }
  context.stroke();
  context.fillStyle = "#72e4df";
  for (const sample of samples) {
    const value = sample.values[state.resourceMetric];
    if (!Number.isFinite(value)) continue;
    const x = left + (sample.time - (now - 300000)) / 300000 * (right - left);
    const y = bottom - value / maximum * (bottom - top);
    context.beginPath(); context.arc(x, y, 2, 0, 2 * Math.PI); context.fill();
  }
  element("resource-chart-empty").hidden = values.length > 0;
}
function renderResources(sample = false) {
  const resources = resourceView(state.metrics, state.host);
  state.host = resources.host;
  if (state.resourceHistoryHost !== resources.host) {
    state.resourceHistoryHost = resources.host;
    state.resourceHistory = [];
  }
  const readings = resources.groups.flatMap(group => group.readings);
  const available = readings.filter(reading => reading.state === "ok").length;
  element("resource-status").textContent = available ? `${available} live readings` : readings.some(reading => reading.state === "stale") ? "Stale" : "Unavailable";

  const cpu = resources.groups.find(group => group.name === "CPU")?.readings || [];
  const gpu = resources.groups.find(group => group.name === "GPU")?.readings || [];
  const npu = resources.groups.find(group => group.name === "NPU")?.readings || [];
  const memory = resources.groups.find(group => group.name === "Memory")?.readings || [];
  const idle = cpu.find(reading => reading.label === "Idle");
  const user = cpu.find(reading => reading.label === "User");
  const system = cpu.find(reading => reading.label === "System");
  const cpuLoad = idle?.value !== null && idle?.value !== undefined
    ? {...idle, label: "CPU load", value: Math.max(0, Math.min(100, 100 - idle.value))}
    : user?.value !== null && system?.value !== null
      ? {...user, label: "CPU load", value: (user.value || 0) + (system.value || 0)}
      : {state: "unavailable", label: "CPU load", value: null, unit: "%", source: "CPU", tags: {}};
  const gpuUsage = gpu.find(reading => ["Compute", "Render", "Video", "Copy"].includes(reading.label) && reading.state === "ok")
    || gpu.find(reading => ["Compute", "Render", "Video", "Copy"].includes(reading.label));
  const npuUsage = npu.find(reading => reading.label === "Utilization");
  const memoryUsed = memory.find(reading => reading.label === "Used");
  const memoryTotal = memory.find(reading => reading.label === "Total");
  const memoryAvailable = memory.find(reading => reading.label === "Available");
  const power = cpu.find(reading => reading.label === "Package power");
  const chartReadings = {CPU: cpuLoad, GPU: gpuUsage, NPU: npuUsage, "System memory": memoryUsed, Power: power};
  if (sample || (state.metrics && !state.resourceHistory.length)) {
    state.resourceHistory = resourceHistory(state.resourceHistory, chartReadings);
  }

  const primary = [
    resourceTile("CPU", cpuLoad, "", ""),
    resourceTile("GPU", gpuUsage, "", ""),
    resourceTile("NPU", npuUsage, "", ""),
    resourceTile("System memory", memoryUsed, memoryTotal?.value !== null && memoryTotal?.value !== undefined
      ? `of ${formatReading(memoryTotal)}${memoryAvailable?.value !== null && memoryAvailable?.value !== undefined ? ` · ${formatReading(memoryAvailable)} available` : ""}`
      : "", ""),
    resourceTile("Power", power, "", "")
  ];
  const focusedMetric = document.activeElement?.dataset.resourceMetric;
  primary.forEach((tile, index) => {
    const name = Object.keys(chartReadings)[index];
    tile.setAttribute("role", "button");
    tile.setAttribute("tabindex", "0");
    tile.setAttribute("aria-pressed", String(name === state.resourceMetric));
    tile.dataset.resourceMetric = name;
    const select = () => { state.resourceMetric = name; renderResources(); };
    tile.addEventListener("click", select);
    tile.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(); }
    });
  });

  const primaryLabels = new Set(["User", "System", "Idle", "Compute", "Render", "Video", "Copy",
    "Utilization", "Used", "Total", "Available", "Package power"]);
  const remaining = readings.filter(reading => {
    if (reading.label === "Package power") return false;
    if (["Compute", "Render", "Video", "Copy"].includes(reading.label) && reading !== gpuUsage) return true;
    return !primaryLabels.has(reading.label);
  });

  const expandButton = element("resource-expand");
  expandButton.hidden = remaining.length === 0;
  expandButton.setAttribute("aria-expanded", String(state.resourcesExpanded));
  expandButton.innerHTML = state.resourcesExpanded
    ? `Show less <span aria-hidden="true">−</span>`
    : `${remaining.length} more readings <span aria-hidden="true">+</span>`;

  const grid = element("resource-grid");
  grid.classList.toggle("expanded", state.resourcesExpanded);
  const detailHeader = state.resourcesExpanded && remaining.length ? [node("p", "resource-details-label", "Additional readings")] : [];
  const details = state.resourcesExpanded ? remaining.map(reading => {
    const tile = resourceTile(reading.displayLabel || reading.label, reading, "", "");
    tile.classList.add("detail");
    return tile;
  }) : [];
  grid.replaceChildren(...primary, ...detailHeader, ...details);
  if (focusedMetric) grid.querySelector(`[data-resource-metric="${focusedMetric}"]`)?.focus({preventScroll: true});
  renderResourceChart(chartReadings[state.resourceMetric]);
}
function applyEvent(event, data) {
  if (event === "snapshot") {
    const previous = selected();
    state.snapshotReceived = Date.now();
    state.latencyExpired = false;
    state.pipelines = new Map((data.pipelines || []).map(record => [record.id, record]));
    if (!state.pipelines.has(state.selected)) {
      state.selected = state.pipelines.keys().next().value || null;
      resetPreview();
    } else if (previous?.run_id !== selected()?.run_id) resetPreview();
    state.services = data.services || {};
    state.devices = availableDevices(data);
    state.cameras = Array.isArray(data.cameras) ? data.cameras : [];
    updateCameraOptions();
    renderPipelines(); renderSelected(); renderResources(); renderHealth();
  } else if (event === "pipeline") {
    const previous = state.pipelines.get(data.id);
    state.pipelines.set(data.id, data);
    if (!state.selected) state.selected = data.id;
    if (state.selected === data.id && previous?.run_id !== data.run_id) resetPreview();
    renderPipelines(); renderSelected();
  } else if (event === "removed") {
    state.pipelines.delete(data.id);
    if (state.selected === data.id) { state.selected = state.pipelines.keys().next().value || null; resetPreview(); }
    renderPipelines(); renderSelected();
  } else if (event === "detections") {
    const record = state.pipelines.get(data.id);
    if (!record || record.run_id !== data.run_id) return;
    record.latest = data.payload;
    record.received = data.received;
    record.detection_history = data.history;
    if (data.id === state.selected) renderSelected();
  } else if (event === "health") {
    state.services = data.services || state.services;
    state.metrics = data.metrics || state.metrics;
    renderHealth(); renderResources();
  }
  element("last-update").textContent = `Updated ${formatTime(Date.now())}`;
}
async function streamUpdates(signal) {
  while (!signal.aborted) {
    try {
      const response = await fetch("/api/events", {signal, cache: "no-store"});
      if (!response.ok) throw new Error("Event stream unavailable");
      state.connected = true;
      renderHealth(); renderPipelines(); renderSelected();
      const reader = response.body.getReader(), decoder = new TextDecoder();
      const feed = eventParser(applyEvent);
      try {
        while (!signal.aborted) {
          const result = await reader.read();
          if (result.done) break;
          feed(decoder.decode(result.value, {stream: true}));
        }
      } finally { await reader.cancel().catch(() => {}); reader.releaseLock(); }
    } catch (error) { if (signal.aborted) return; }
    state.connected = false;
    renderHealth(); renderPipelines(); renderSelected();
    await new Promise(resolve => {
      const timeout = setTimeout(finish, 1500);
      function finish() { clearTimeout(timeout); signal.removeEventListener("abort", finish); resolve(); }
      signal.addEventListener("abort", finish, {once: true});
    });
  }
}
async function lifecycle(id, action) {
  state.pending.add(id);
  renderSelected();
  try {
    const record = await api(`/api/pipelines/${id}/${action}`, {method: "POST"});
    if (action === "remove" || (action === "stop" && record.state === "ABORTED")) applyEvent("removed", {id: record.id});
    else applyEvent("pipeline", record);
    if (action === "start") selectPipeline(record.id);
    notify("");
  } catch (error) { notify(error.message); }
  finally { state.pending.delete(id); renderSelected(); }
}
function updateInputOptions() {
  const form = element("pipeline-form"), input = form.elements.input_type.value;
  const live = ["rtsp", "usb"].includes(input), overlay = form.querySelector('[value="browser-overlay"]');
  element("rtsp-field").hidden = input !== "rtsp";
  form.elements.rtsp_uri.required = input === "rtsp";
  form.elements.input_framerate.disabled = live;
  for (const id of ["usb-device-field", "usb-backend-field", "usb-format-field", "usb-resolution-field", "usb-framerate-field", "usb-mode-status"]) element(id).hidden = input !== "usb";
  form.elements.usb_device.disabled = input !== "usb" || !state.cameras.length;
  form.elements.usb_backend.disabled = input !== "usb";
  if (input === "usb" && form.elements.usb_device.value && state.cameraModeDevice !== form.elements.usb_device.value) {
    void loadCameraModes(form.elements.usb_device.value);
  }
  renderCameraModes();
  overlay.disabled = !["original", "4k"].includes(input);
  if (overlay.disabled && overlay.checked) form.querySelector('[value="split"]').checked = true;
}
function renderCameraModes() {
  const form = element("pipeline-form"), active = form.elements.input_type.value === "usb";
  const format = form.elements.usb_format, resolution = form.elements.usb_resolution, rate = form.elements.usb_framerate;
  const label = {mjpeg: "MJPEG", yuyv: "Raw YUYV", nv12: "Raw NV12"};
  function populate(select, values, names = {}, preferred = "") {
    const previous = select.value;
    const signature = JSON.stringify(values);
    if (select.dataset.signature !== signature) {
      select.replaceChildren(...values.map(value => new Option(names[value] || value, value)));
      if (values.includes(previous)) select.value = previous;
      else if (values.includes(preferred)) select.value = preferred;
      select.dataset.signature = signature;
    }
    select.disabled = !active || !values.length;
  }
  const options = cameraModeOptions(state.cameraModes, format.value, resolution.value);
  populate(format, options.formats, label, "mjpeg");
  const resolutions = cameraModeOptions(state.cameraModes, format.value, resolution.value).resolutions;
  populate(resolution, resolutions, {}, "640x480");
  const rates = cameraModeOptions(state.cameraModes, format.value, resolution.value).rates;
  const rateLabels = Object.fromEntries(rates.map(value => {
    const [numerator, denominator] = value.split("/").map(Number);
    return [value, `${numerator / denominator} fps`];
  }));
  populate(rate, rates, rateLabels, "30/1");
  element("usb-mode-status").textContent = state.cameraModeStatus || (rates.length ? "" : "No supported camera modes");
  form.querySelector('[type="submit"]').disabled = form.dataset.submitting === "true" || !form.elements.device.value || (active && !rates.length);
}
async function loadCameraModes(device) {
  const revision = ++state.cameraModeRevision;
  state.cameraModeDevice = device;
  state.cameraModes = [];
  state.cameraModeStatus = "Loading camera modes";
  renderCameraModes();
  try {
    const result = await api(`/api/cameras/${encodeURIComponent(device.split("/").at(-1))}/modes`);
    if (revision !== state.cameraModeRevision) return;
    state.cameraModes = Array.isArray(result.modes) ? result.modes : [];
    state.cameraModeStatus = "";
  } catch (error) {
    if (revision !== state.cameraModeRevision) return;
    state.cameraModeStatus = "Camera modes unavailable";
  }
  renderCameraModes();
}
function updateCameraOptions() {
  const form = element("pipeline-form"), input = form.elements.input_type;
  const option = input.querySelector('option[value="usb"]'), select = form.elements.usb_device;
  const previous = select.value;
  if (state.cameraModeDevice && !state.cameras.some(camera => camera.id === state.cameraModeDevice)) {
    state.cameraModeRevision += 1;
    state.cameraModeDevice = "";
    state.cameraModes = [];
    state.cameraModeStatus = "";
  }
  option.hidden = state.cameras.length === 0;
  option.disabled = option.hidden;
  const signature = JSON.stringify(state.cameras);
  if (select.dataset.signature !== signature) {
    select.replaceChildren(...state.cameras.map(camera => new Option(`${camera.name} (${camera.id})`, camera.id)));
    if (state.cameras.some(camera => camera.id === previous)) select.value = previous;
    else if (previous && state.cameras.length) {
      select.prepend(new Option("Select a camera", ""));
      select.value = "";
    }
    select.dataset.signature = signature;
  }
  if (option.disabled && input.value === "usb") input.value = "4k";
  updateInputOptions();
}
const helpTooltip = node("div", "field-tooltip");
helpTooltip.id = "field-tooltip";
helpTooltip.setAttribute("popover", "manual");
helpTooltip.setAttribute("role", "tooltip");
element("pipeline-dialog").append(helpTooltip);
let helpTimer, helpTrigger;
function hideFieldHelp() {
  clearTimeout(helpTimer);
  helpTooltip.hidePopover();
  helpTrigger?.removeAttribute("aria-describedby");
  helpTrigger = null;
}
function showFieldHelp(button) {
  hideFieldHelp();
  helpTrigger = button;
  helpTimer = setTimeout(() => {
    helpTooltip.textContent = button.dataset.tooltip;
    helpTooltip.showPopover();
    const anchor = button.getBoundingClientRect(), bubble = helpTooltip.getBoundingClientRect();
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
    const right = left + (viewport?.width || window.innerWidth);
    const bottom = top + (viewport?.height || window.innerHeight);
    const preferredTop = anchor.top - bubble.height - 8;
    helpTooltip.style.left = `${Math.max(left + 8, Math.min(anchor.right - bubble.width, right - bubble.width - 8))}px`;
    helpTooltip.style.top = `${Math.max(top + 8, Math.min(preferredTop >= top + 8 ? preferredTop : anchor.bottom + 8, bottom - bubble.height - 8))}px`;
    button.setAttribute("aria-describedby", helpTooltip.id);
  }, 600);
}
for (const button of document.querySelectorAll(".field-help")) {
  button.addEventListener("pointerenter", () => showFieldHelp(button));
  button.addEventListener("pointerleave", hideFieldHelp);
  button.addEventListener("focus", () => showFieldHelp(button));
  button.addEventListener("blur", hideFieldHelp);
}
element("pipeline-dialog").addEventListener("close", hideFieldHelp);
document.addEventListener("scroll", hideFieldHelp, true);
window.addEventListener("resize", hideFieldHelp);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && helpTooltip.matches(":popover-open")) {
    hideFieldHelp();
    event.preventDefault();
  }
});
for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", () => element(button.dataset.close).close());
element("notification").querySelector("button").addEventListener("click", () => notify(""));
async function connect() {
  try {
    const snapshot = await api("/api/snapshot");
    state.stream?.abort();
    state.stream = new AbortController();
    state.connected = true;
    applyEvent("snapshot", snapshot);
    void streamUpdates(state.stream.signal);
  } catch (error) {
    state.connected = false;
    renderHealth();
    notify(error.message);
  }
}
element("new-pipeline").addEventListener("click", () => {
  if (!state.connected) { void connect(); return; }
  element("pipeline-error").hidden = true;
  updateDeviceOptions();
  updateCameraOptions();
  element("pipeline-dialog").showModal();
});
function updateDeviceOptions() {
  const select = element("pipeline-form").elements.device;
  const submit = element("pipeline-form").querySelector('[type="submit"]');
  const previous = select.value;
  const devices = availableDevices({devices: state.devices});
  select.replaceChildren(...(devices.length ? devices.map(name => new Option(name, name)) : [new Option("Unavailable", "")])) ;
  select.disabled = devices.length === 0;
  submit.disabled = devices.length === 0;
  if (devices.includes(previous)) select.value = previous;
}
updateDeviceOptions();
element("pipeline-form").elements.input_type.addEventListener("change", updateInputOptions);
element("pipeline-form").elements.usb_device.addEventListener("change", updateInputOptions);
element("pipeline-form").elements.usb_format.addEventListener("change", renderCameraModes);
element("pipeline-form").elements.usb_resolution.addEventListener("change", renderCameraModes);
element("pipeline-form").elements.confidence.addEventListener("input", event => { element("confidence-value").textContent = Number(event.target.value).toFixed(2); });
element("pipeline-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget, submit = form.querySelector('[type="submit"]');
  const body = Object.fromEntries(new FormData(form));
  body.confidence = Number(body.confidence);
  if (body.input_type !== "rtsp") body.rtsp_uri = "";
  if (["rtsp", "usb"].includes(body.input_type)) body.input_framerate = "unlimited";
  form.dataset.submitting = "true";
  submit.disabled = true;
  try {
    const record = await api("/api/pipelines", {method: "POST", body: JSON.stringify({config: body})});
    applyEvent("pipeline", record);
    selectPipeline(record.id);
    element("pipeline-dialog").close();
  } catch (error) {
    element("pipeline-error").textContent = error.message;
    element("pipeline-error").hidden = false;
  } finally { form.dataset.submitting = "false"; renderCameraModes(); }
});
const resourceExpand = element("resource-expand");
resourceExpand.addEventListener("click", () => { state.resourcesExpanded = !state.resourcesExpanded; renderResources(); });
setInterval(() => {
  renderResources(true); refreshPreviewStatus();
  if (state.snapshotReceived && !state.latencyExpired && Date.now() - state.snapshotReceived >= 5000) {
    state.latencyExpired = true;
    renderPipelines(); renderSelected();
  }
}, 2000);
window.addEventListener("resize", () => renderResources());
renderHealth(); renderResources(); void connect();