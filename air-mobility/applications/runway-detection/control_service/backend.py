# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""DLSPS-backed control API, bounded telemetry ingestion, SSE and image proxy."""

import asyncio
from collections import deque
from contextlib import suppress
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import quote, urlsplit

from aiohttp import ClientSession, ClientTimeout, web
import paho.mqtt.client as mqtt

from contracts import PipelineConfig, identifier
from transport import MAX_IMAGE, boundary, remote_json


TERMINAL = {"ABORTED", "COMPLETED", "ERROR", "FAILED", "STOPPED"}
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", Path(__file__).resolve().parents[1] / "control_ui"))


class Controller:
    def __init__(self, detector_url, removed_path=None):
        self.url = detector_url.rstrip("/")
        self.session = None
        self.lock = asyncio.Lock()
        self.pipelines = {}
        self.views = {}
        self.queues = set()
        self.closed = False
        self.services = {"detector": "connecting", "mqtt": "connecting"}
        self.devices = []
        self.cameras = []
        self.metrics = {"state": "unavailable", "sampled": None, "payload": None}
        self.serial = 0
        self.instance_aliases = {}
        self.logical_instances = {}
        self.removed_path = Path(removed_path) if removed_path else None
        self.removed = set()
        if self.removed_path and self.removed_path.exists():
            data = json.loads(self.removed_path.read_text())
            if not isinstance(data, list) or len(data) > 4096:
                raise ValueError("Invalid removed pipeline state")
            self.removed = {identifier(value) for value in data}

    def save_removed(self, removed):
        if len(removed) > 4096:
            raise web.HTTPInsufficientStorage(text="Too many removed pipelines")
        if self.removed_path:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=self.removed_path.parent, delete=False) as output:
                    temporary = output.name
                    json.dump(sorted(removed), output)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.removed_path)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
        self.removed = removed

    async def remote(self, method, path, body=None):
        return await remote_json(self.session, method, self.url + path, body)

    def view(self, record):
        view = self.views.get(record["id"], {})
        result = {**record, **{key: value for key, value in view.items()
                               if key not in {"history", "detection_history", "latency_samples", "latency_run_id"}}}
        result["detection_history"] = list(reversed(view.get("detection_history", ())))
        samples = view.get("latency_samples")
        if samples:
            now = time.monotonic()
            while samples and now - samples[0][0] > 10:
                samples.popleft()
            if samples and now - samples[-1][0] <= 5 and record.get("state") == "RUNNING":
                values = sorted(value for _, value in samples)
                result["stats"] = {**result.get("stats", {}), "latency_ms": sum(values) / len(values),
                                   "latency_p95_ms": values[(95 * len(values) + 99) // 100 - 1]}
        return result

    def snapshot(self):
        metrics = self.metrics.copy()
        if metrics["sampled"] and time.time() - metrics["sampled"] > 5:
            metrics["state"] = "stale"
        return {"pipelines": [self.view(record) for record in self.pipelines.values()],
                "services": self.services.copy(), "metrics": metrics, "devices": self.devices.copy(),
                "cameras": self.cameras.copy()}

    def emit(self, event, data):
        self.serial += 1
        for channel in self.queues:
            if channel.full():
                while not channel.empty():
                    channel.get_nowait()
                channel.put_nowait((self.serial, "snapshot", self.snapshot()))
            else:
                channel.put_nowait((self.serial, event, data))

    async def create(self, config):
        async with self.lock:
            config = PipelineConfig.parse(config).json()
            record = await self.remote("POST", "/api/runs", {"config": config})
            instance_id = identifier(record["instance_id"])
            record.update(id=instance_id, instance_id=instance_id)
            self.pipelines[instance_id] = record
            self.emit("pipeline", self.view(record))
            return self.view(record)

    async def action(self, instance_id, action):
        instance_id = identifier(instance_id)
        async with self.lock:
            if action == "remove":
                await self.reconcile_locked()
            current = self.pipelines.get(instance_id)
            if current is None:
                await self.reconcile_locked()
                current = self.pipelines.get(instance_id)
            if current is None:
                raise KeyError(instance_id)
            logical_id = instance_id
            real_id = self.logical_instances.get(logical_id, logical_id)
            if action == "remove":
                if current["state"] not in {"ERROR", "FAILED"}:
                    raise web.HTTPConflict(text="Only failed pipelines can be removed")
                self.save_removed(self.removed | {real_id})
                self.pipelines.pop(logical_id, None)
                self.views.pop(logical_id, None)
                self.instance_aliases.pop(real_id, None)
                self.logical_instances.pop(logical_id, None)
                self.emit("removed", {"id": logical_id})
                return {"id": logical_id, "state": "REMOVED"}
            if action == "stop":
                if current["state"] in TERMINAL:
                    raise web.HTTPConflict(text="Pipeline is already stopped")
                await self.remote("DELETE", f"/api/runs/{real_id}")
            elif action == "start":
                if current["state"] not in TERMINAL:
                    raise web.HTTPConflict(text="Stop the active pipeline before restarting")
                result = await self.remote("POST", f"/api/runs/{real_id}/start")
                new_real_id = identifier(result["instance_id"])
                self.instance_aliases[new_real_id] = logical_id
                self.logical_instances[logical_id] = new_real_id
                instance_id = logical_id
            else:
                raise ValueError("Invalid pipeline action")
            await self.reconcile_locked()
            record = self.pipelines.get(instance_id)
            if record is None:
                if action == "stop":
                    self.emit("removed", {"id": instance_id})
                    return {"id": instance_id, "instance_id": instance_id, "state": "ABORTED"}
                record = result if action == "start" else None
                if record is not None:
                    record.update(id=instance_id, instance_id=instance_id)
                    self.pipelines[instance_id] = record
            if record is None:
                raise web.HTTPBadGateway(text="DLSPS did not report the pipeline instance")
            self.emit("pipeline", self.view(record))
            return self.view(record)

    async def reconcile(self):
        async with self.lock:
            await self.reconcile_locked()

    async def reconcile_locked(self):
        runs = await self.remote("GET", "/api/runs")
        remaining_removed = self.removed.intersection(run["id"] for run in runs)
        if remaining_removed != self.removed:
            self.save_removed(remaining_removed)
        try:
            device_payload = await self.remote("GET", "/api/devices")
            devices = device_payload.get("devices") if isinstance(device_payload, dict) else None
            self.devices = [name for name in devices if isinstance(name, str)] if isinstance(devices, list) else []
            cameras = device_payload.get("cameras") if isinstance(device_payload, dict) else None
            self.cameras = [{"id": camera["id"], "name": camera["name"]} for camera in cameras[:64]
                            if isinstance(camera, dict) and isinstance(camera.get("id"), str) and
                            re.fullmatch(r"/dev/video(?:0|[1-9][0-9]{0,3})", camera["id"]) and
                            isinstance(camera.get("name"), str) and len(camera["name"]) <= 64] if isinstance(cameras, list) else []
        except (web.HTTPException, OSError, ValueError, KeyError, TimeoutError):
            self.devices = []
            self.cameras = []
        self.services["detector"] = "connected"
        previous = self.pipelines
        current = {}
        for run in runs:
            real_id = identifier(run["id"])
            if real_id in self.removed and run["state"] in {"ERROR", "FAILED"}:
                continue
            if run["state"] == "ABORTED":
                logical_id = self.instance_aliases.pop(real_id, None)
                if logical_id:
                    self.logical_instances.pop(logical_id, None)
                continue

            logical_id = self.instance_aliases.get(real_id)
            if logical_id is None:
                for candidate in previous.values():
                    if (candidate.get("pipeline_id") and candidate.get("pipeline_id") == run.get("pipeline_id") and
                            candidate.get("run_id") == run.get("run_id")):
                        logical_id = candidate["id"]
                        break
            if logical_id is None:
                logical_id = real_id

            self.instance_aliases[real_id] = logical_id
            self.logical_instances[logical_id] = real_id
            record = {**run, "id": logical_id, "instance_id": real_id,
                      "desired": "stopped" if run["state"] in TERMINAL else "running"}
            current[logical_id] = record
            previous_run = previous.get(logical_id)
            if previous_run and (previous_run.get("run_id") != run.get("run_id") or
                                 previous_run.get("instance_id") != real_id):
                self.views.pop(logical_id, None)
            self.views.setdefault(logical_id, {})["stats"] = {key: run.get(key) for key in (
                "avg_fps", "frame_fps", "frame_count", "elapsed_time", "start_time", "stop_time")}
            if record["config"].get("preview_mode") == "split" and record.get("pipeline_id") and record.get("run_id"):
                try:
                    preview = await self.remote("GET", f"/api/runs/{real_id}/preview")
                    if preview.get("pipeline_id") == record["pipeline_id"] and preview.get("run_id") == record["run_id"]:
                        preview["state"] = "ok" if time.time() - preview.get("created", 0) < 3 else "stale"
                        self.views.setdefault(logical_id, {})["preview"] = preview
                except KeyError:
                    pass
        self.pipelines = current
        self.views = {instance_id: view for instance_id, view in self.views.items() if instance_id in current}
        self.emit("snapshot", self.snapshot())

    async def poll(self):
        while not self.closed:
            try:
                await self.reconcile()
            except (web.HTTPException, OSError, ValueError, KeyError, TimeoutError):
                self.services["detector"] = "unavailable"
                self.cameras = []
            except Exception:
                self.services["detector"] = "unavailable"
                self.cameras = []
            try:
                payload = await self.remote("GET", "/api/metrics")
                self.metrics = {"state": "ok", "sampled": time.time(), "payload": payload}
            except Exception:
                self.metrics = {**self.metrics, "state": "stale" if self.metrics["payload"] else "unavailable"}
            self.emit("health", {"services": self.services.copy(), "metrics": self.metrics})
            await asyncio.sleep(1)

    def ingest(self, raw):
        if len(raw) > 65_536:
            return False
        try:
            payload = json.loads(raw)
            json.dumps(payload, allow_nan=False)
            if not isinstance(payload, dict):
                return False
            tags = payload.get("tags", {})
            if not isinstance(tags, dict):
                return False
            pipeline_id = tags.get("pipeline_id")
            run_id = tags.get("run_id")
            record = next((item for item in self.pipelines.values()
                           if pipeline_id and run_id and item.get("pipeline_id") == pipeline_id and
                           item.get("run_id") == run_id and item["state"] not in TERMINAL), None)
            matched_run = record is not None
            if record is None:
                source = payload.get("source") or payload.get("source_id") or tags.get("source")
                candidates = [item for item in self.pipelines.values()
                              if source and item.get("source_id") == source and item["state"] not in TERMINAL]
                record = candidates[0] if len(candidates) == 1 else None
            if record is None:
                return False
            instance_id = record["id"]
            objects = payload.get("objects", [])
            timestamp = payload.get("timestamp")
            if (not isinstance(objects, list) or len(objects) > 1024 or
                    any(not isinstance(obj, dict) for obj in objects) or
                    type(timestamp) is not int or timestamp < 0):
                return False
            if "image_id" in payload:
                image_id = payload["image_id"]
                if (not isinstance(image_id, str) or len(image_id) > 512 or image_id.startswith("/") or
                        ".." in image_id.split("/") or "\\" in image_id or
                        any(ord(char) < 32 for char in image_id)):
                    return False
            view = self.views.setdefault(instance_id, {})
            if view.get("latest", {}).get("timestamp", -1) >= timestamp:
                return False
            payload["objects"] = objects
            view["latest"] = payload
            view["received"] = time.time()
            view.setdefault("detection_history", deque(maxlen=10)).append(payload)
            latency = payload.get("latency_ms")
            matched_unmanaged = not record.get("pipeline_id") and pipeline_id is None and run_id is None
            if (type(latency) in (int, float) and 0 <= latency <= 3_600_000 and math.isfinite(latency) and
                    (matched_run or matched_unmanaged)):
                sample_run = record.get("run_id") or instance_id
                if view.get("latency_run_id") != sample_run:
                    view["latency_run_id"] = sample_run
                    view["latency_samples"] = deque(maxlen=2048)
                samples = view["latency_samples"]
                now = time.monotonic()
                while samples and now - samples[0][0] > 10:
                    samples.popleft()
                samples.append((now, latency))
            view.setdefault("history", deque(maxlen=50)).append({"image_id": payload.get("image_id")})
            if view["received"] - view.get("emitted", 0) >= 0.2:
                view["emitted"] = view["received"]
                self.emit("detections", {"id": instance_id, "run_id": record.get("run_id"),
                                          "received": view["received"], "payload": payload,
                                          "history": list(reversed(view["detection_history"]))})
            return True
        except (ValueError, KeyError, TypeError, RecursionError):
            return False

    def mqtt_connect(self, address, topic, username=None, password=None):
        parsed = urlsplit(address)
        if parsed.scheme not in {"tcp", "ssl"} or not parsed.hostname:
            raise ValueError("MQTT_ADDRESS requires tcp:// or ssl://")
        loop = asyncio.get_running_loop()
        slots = threading.BoundedSemaphore(128)
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if username:
            client.username_pw_set(username, password)
        if parsed.scheme == "ssl":
            client.tls_set()

        def connection(connected):
            self.services["mqtt"] = "connected" if connected else "disconnected"
            self.emit("health", {"services": self.services.copy(), "metrics": self.metrics})

        def on_connect(client, userdata, flags, reason, properties):
            if not reason.is_failure:
                client.subscribe(topic)
            else:
                loop.call_soon_threadsafe(connection, False)

        def deliver(raw):
            try:
                if not self.closed:
                    self.ingest(raw)
            finally:
                slots.release()

        def on_message(client, userdata, message):
            if len(message.payload) <= 65_536 and slots.acquire(blocking=False):
                loop.call_soon_threadsafe(deliver, message.payload)

        client.on_connect = on_connect
        client.on_subscribe = lambda client, userdata, mid, reasons, properties: loop.call_soon_threadsafe(
            connection, not any(reason.is_failure for reason in reasons))
        client.on_disconnect = lambda *args: loop.call_soon_threadsafe(connection, False)
        client.on_message = on_message
        client.connect_async(parsed.hostname, parsed.port or (8883 if parsed.scheme == "ssl" else 1883), 30)
        client.loop_start()
        return client


def create_app(detector_url, workers=True,
               mqtt_address="tcp://localhost:1883", mqtt_topic="runway/detections",
               mqtt_username=None, mqtt_password=None, removed_path=None):
    app = web.Application(middlewares=[boundary], client_max_size=16_384)
    controller = Controller(detector_url, removed_path)
    app.update(controller=controller)

    async def resources(application):
        async with ClientSession(trust_env=False) as session:
            controller.session = session
            task = asyncio.create_task(controller.poll()) if workers else None
            client = controller.mqtt_connect(mqtt_address, mqtt_topic, mqtt_username, mqtt_password) if workers else None
            try:
                yield
            finally:
                controller.closed = True
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                if client:
                    client.disconnect()
                    await asyncio.to_thread(client.loop_stop)

    async def shutdown(application):
        controller.closed = True
        for channel in controller.queues:
            while not channel.empty():
                channel.get_nowait()
            channel.put_nowait((0, "shutdown", {}))

    app.cleanup_ctx.append(resources)
    app.on_shutdown.append(shutdown)

    async def health(request):
        return web.json_response({"service": "runway-control", "status": "ok", "upstreams": controller.services})

    async def snapshot(request):
        return web.json_response(controller.snapshot())

    async def camera_modes(request):
        name = request.match_info['device']
        if not re.fullmatch(r'video(?:0|[1-9][0-9]{0,3})', name):
            raise web.HTTPNotFound()
        return web.json_response(await controller.remote('GET', f'/api/cameras/{name}/modes'))

    async def create(request):
        if len(controller.pipelines) >= 128:
            raise web.HTTPConflict()
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"config"}:
            raise ValueError("Invalid pipeline request")
        record = await controller.create(body["config"])
        return web.json_response(record, status=201)

    async def detail(request):
        instance_id = identifier(request.match_info["pipeline_id"])
        record = controller.pipelines.get(instance_id)
        if record is None:
            await controller.reconcile()
            record = controller.pipelines.get(instance_id)
        if record is None:
            raise KeyError(instance_id)
        return web.json_response(controller.view(record))

    async def start(request):
        return web.json_response(await controller.action(identifier(request.match_info["pipeline_id"]), "start"), status=202)

    async def stop(request):
        return web.json_response(await controller.action(identifier(request.match_info["pipeline_id"]), "stop"), status=202)

    async def remove(request):
        return web.json_response(await controller.action(identifier(request.match_info["pipeline_id"]), "remove"))

    async def events(request):
        if len(controller.queues) >= 16:
            raise web.HTTPServiceUnavailable()
        channel = asyncio.Queue(maxsize=8)
        controller.queues.add(channel)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache",
                                               "X-Accel-Buffering": "no"})
        try:
            await response.prepare(request)
            await response.write(f"event: snapshot\ndata: {json.dumps(controller.snapshot())}\n\n".encode())
            while not controller.closed:
                try:
                    serial, event, payload = await asyncio.wait_for(channel.get(), 15)
                    if event == "shutdown":
                        break
                    data = f"id: {serial}\nevent: {event}\ndata: {json.dumps(payload)}\n\n".encode()
                except TimeoutError:
                    data = b": heartbeat\n\n"
                await asyncio.wait_for(response.write(data), 5)
        except (ConnectionError, TimeoutError):
            pass
        finally:
            controller.queues.discard(channel)
        return response

    async def image(request):
        instance_id = identifier(request.match_info["pipeline_id"])
        record = controller.pipelines.get(instance_id)
        if record is None:
            raise KeyError(instance_id)
        mode = record["config"].get("preview_mode", "none")
        view = controller.views.get(instance_id, {})
        if mode == "none":
            raise web.HTTPNotFound()
        if mode == "browser-overlay":
            image_id = request.query.get("image_id", view.get("latest", {}).get("image_id"))
            permitted = {item.get("image_id") for item in view.get("history", [])}
            if not image_id or image_id not in permitted:
                raise web.HTTPNotFound()
            kind = "images"
        else:
            image_id = request.query.get("preview_id", view.get("preview", {}).get("preview_id"))
            pipeline_id, run_id = record.get("pipeline_id"), record.get("run_id")
            pattern = (rf"{re.escape(pipeline_id)}/{re.escape(str(run_id))}/[0-9]{{20}}\.jpg"
                       if pipeline_id and run_id else r"(?!)")
            if not image_id or not re.fullmatch(pattern, image_id):
                raise web.HTTPNotFound()
            kind = "previews"
        url = controller.url + "/api/" + kind + "/" + quote(image_id, safe="/")
        async with controller.session.get(url, allow_redirects=False,
                                          timeout=ClientTimeout(total=15)) as upstream:
            if upstream.status == 404:
                raise web.HTTPNotFound()
            if (upstream.status != 200 or upstream.content_length is None or
                    upstream.content_length > MAX_IMAGE or upstream.content_type not in {"image/jpeg", "image/png"}):
                raise web.HTTPBadGateway()
            response = web.StreamResponse(headers={"Content-Type": upstream.content_type,
                "Content-Length": str(upstream.content_length), "Cache-Control": "private, max-age=1"})
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(65_536):
                await asyncio.wait_for(response.write(chunk), 5)
            await response.write_eof()
            return response

    async def index(request):
        return web.FileResponse(STATIC_ROOT / "index.html", headers={
            "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob:; "
                "script-src 'self'; style-src 'self'; connect-src 'self'; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})

    app.add_routes([web.get("/", index), web.get("/health", health), web.get("/api/snapshot", snapshot), web.get("/api/cameras/{device}/modes", camera_modes),
                    web.get("/api/events", events), web.get("/api/pipelines", snapshot),
                    web.post("/api/pipelines", create), web.get("/api/pipelines/{pipeline_id}", detail),
                    web.post("/api/pipelines/{pipeline_id}/start", start),
                    web.post("/api/pipelines/{pipeline_id}/stop", stop),
                    web.post("/api/pipelines/{pipeline_id}/remove", remove),
                    web.get("/api/pipelines/{pipeline_id}/image", image)])
    app.router.add_static("/static/", STATIC_ROOT, show_index=False, follow_symlinks=False)
    return app