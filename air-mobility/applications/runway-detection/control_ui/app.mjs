// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import {actionsFor, availableDevices, bbox, eventParser, fpsForPipeline, resourceView, formatReading} from "./core.mjs?v=24";
import {icon} from "./icons.mjs?v=18";

const element = id => document.getElementById(id);
const state = {pipelines: new Map(), selected: null, connected: false, pending: new Set(),
  services: {}, metrics: null, host: "", revision: 0, stream: null, previewAbort: null,
  previewBusy: false, previewPending: null, previewKey: null, shownPayload: null,
  listSignature: null, actionSignature: null, previewProblem: null, shownSample: null,
  devices: [],
  resourcesExpanded: false};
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
  if (state.listSignature === signature) return;
  state.listSignature = signature;
  element("pipeline-count").textContent = String(items.length);
  const buttons = items.map(record => {
    const button = node("button", "pipeline-item");
    button.type = "button";
    button.setAttribute("aria-pressed", String(record.id === state.selected));
    button.title = record.config.name;
    button.append(node("strong", "", record.config.name));
    const status = node("small", "", `${record.state} / ${record.config.device}`);
    status.dataset.live = String(record.state === "RUNNING");
    button.append(status);
    button.addEventListener("click", () => selectPipeline(record.id));
    return button;
  });
  element("pipeline-list").replaceChildren(...(buttons.length ? buttons : [node("p", "muted", "No pipelines")]));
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
  const names = {start: ["play", "Start"], stop: ["square", "Stop"]};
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
  const values = record ? [record.config.model.toUpperCase(), record.config.input_type === "rtsp" ? "RTSP" : record.config.input_type.toUpperCase(), record.config.device,
    fps === null ? "\u2014" : fps.toFixed(1)] : ["\u2014", "\u2014", "\u2014", "\u2014"];
  element("pipeline-parameters").querySelectorAll("dd").forEach((item, index) => { item.textContent = values[index]; });
  if (!record) { resetPreview("Select a pipeline"); return; }
  if (record.error) notify(record.error);
  if (record.config.preview_mode === "none") {
    if (!element("preview").hidden || element("preview-empty").querySelector("strong").textContent !== "Preview disabled") resetPreview("Preview disabled");
    renderDetections(record.latest, "Latest MQTT");
    return;
  }
  if (!state.shownPayload && !state.previewBusy) {
    element("preview-empty").querySelector("strong").textContent = record.state === "STOPPED" ? "Pipeline stopped" : "Waiting for image";
  }
  if (record.config.preview_mode === "split") renderDetections(record.latest, "Latest MQTT");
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
function renderDetections(payload, source = "Displayed frame") {
  const objects = Array.isArray(payload?.objects) ? payload.objects : [];
  element("detection-count").textContent = String(objects.length);
  element("detection-source").textContent = source;
  element("detection-time").textContent = payload?.system_timestamp ? formatTime(payload.system_timestamp) : payload ? "Received" : "No results";
  element("raw-message").textContent = payload ? JSON.stringify(payload, null, 2) : "{}";
  const cards = objects.map((object, index) => {
    const row = node("article", "detection");
    const heading = node("div", "detection-title");
    heading.append(node("strong", "", object.detection?.label || object.roi_type || `Object ${index + 1}`));
    const confidence = object.detection?.confidence;
    heading.append(node("span", "", typeof confidence === "number" ? `${(confidence * 100).toFixed(1)}%` : "\u2014"));
    row.append(heading);
    const coordinates = node("dl", "coordinates");
    const box = bbox(object, payload.resolution);
    const values = box ? [box[0] * payload.resolution.width, box[1] * payload.resolution.height, box[2] * payload.resolution.width, box[3] * payload.resolution.height] : [];
    ["X", "Y", "W", "H"].forEach((label, position) => {
      const item = node("div");
      item.append(node("dt", "", label), node("dd", "", Number.isFinite(values[position]) ? String(Math.round(values[position])) : "\u2014"));
      coordinates.append(item);
    });
    row.append(coordinates);
    return row;
  });
  element("detections").replaceChildren(...(cards.length ? cards : [node("p", "muted", payload ? "No objects detected" : "No detections")]));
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
      renderDetections(job.payload);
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
function renderResources() {
  const resources = resourceView(state.metrics, state.host);
  state.host = resources.host;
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

  const primary = [
    resourceTile("CPU", cpuLoad, "", ""),
    resourceTile("GPU", gpuUsage, "", ""),
    resourceTile("NPU", npuUsage, "", ""),
    resourceTile("System memory", memoryUsed, memoryTotal?.value !== null && memoryTotal?.value !== undefined
      ? `of ${formatReading(memoryTotal)}${memoryAvailable?.value !== null && memoryAvailable?.value !== undefined ? ` · ${formatReading(memoryAvailable)} available` : ""}`
      : "", ""),
    resourceTile("Power", power, "", "")
  ];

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
}
function applyEvent(event, data) {
  if (event === "snapshot") {
    const previous = selected();
    state.pipelines = new Map((data.pipelines || []).map(record => [record.id, record]));
    if (!state.pipelines.has(state.selected)) {
      state.selected = state.pipelines.keys().next().value || null;
      resetPreview();
    } else if (previous?.run_id !== selected()?.run_id) resetPreview();
    state.services = data.services || {};
    state.devices = availableDevices(data);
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
      renderHealth(); renderSelected();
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
    renderHealth(); renderSelected();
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
    if (action === "stop" && record.state === "ABORTED") applyEvent("removed", {id: record.id});
    else applyEvent("pipeline", record);
    if (action === "start") selectPipeline(record.id);
    notify("");
  } catch (error) { notify(error.message); }
  finally { state.pending.delete(id); renderSelected(); }
}
function updateInputOptions() {
  const form = element("pipeline-form"), input = form.elements.input_type.value;
  const live = input === "rtsp", overlay = form.querySelector('[value="browser-overlay"]');
  element("rtsp-field").hidden = !live;
  form.elements.rtsp_uri.required = live;
  form.elements.input_framerate.disabled = live;
  overlay.disabled = !["original", "4k"].includes(input);
  if (overlay.disabled && overlay.checked) form.querySelector('[value="split"]').checked = true;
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
  updateInputOptions();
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
element("pipeline-form").elements.confidence.addEventListener("input", event => { element("confidence-value").textContent = Number(event.target.value).toFixed(2); });
element("pipeline-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget, submit = form.querySelector('[type="submit"]');
  const body = Object.fromEntries(new FormData(form));
  body.confidence = Number(body.confidence);
  if (body.input_type !== "rtsp") body.rtsp_uri = "";
  else body.input_framerate = "unlimited";
  submit.disabled = true;
  try {
    const record = await api("/api/pipelines", {method: "POST", body: JSON.stringify({config: body})});
    applyEvent("pipeline", record);
    selectPipeline(record.id);
    element("pipeline-dialog").close();
  } catch (error) {
    element("pipeline-error").textContent = error.message;
    element("pipeline-error").hidden = false;
  } finally { submit.disabled = false; }
});
const resourceExpand = element("resource-expand");
resourceExpand.addEventListener("click", () => { state.resourcesExpanded = !state.resourcesExpanded; renderResources(); });
setInterval(() => { renderResources(); refreshPreviewStatus(); }, 2000);
renderHealth(); renderResources(); void connect();