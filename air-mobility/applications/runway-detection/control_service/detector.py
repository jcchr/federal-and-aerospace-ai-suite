# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Detector-side pipeline adapter and read-only image endpoints."""

import asyncio
from contextlib import suppress
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
from uuid import uuid4

from aiohttp import ClientError, ClientSession, web

from contracts import PipelineConfig, identifier
from transport import boundary, image_path, remote_json


def camera_modes(descriptor):
    modes = []
    formats = {b'MJPG': 'mjpeg', b'YUYV': 'yuyv', b'NV12': 'nv12'}
    for format_index in range(64):
        description = bytearray(64)
        struct.pack_into('=II', description, 0, format_index, 1)
        try:
            fcntl.ioctl(descriptor, 0xc0405602, description, True)
        except OSError:
            break
        fourcc = bytes(description[44:48])
        if fourcc not in formats:
            continue
        pixel_format = int.from_bytes(fourcc, 'little')
        for size_index in range(256):
            size = bytearray(44)
            struct.pack_into('=II', size, 0, size_index, pixel_format)
            try:
                fcntl.ioctl(descriptor, 0xc02c564a, size, True)
            except OSError:
                break
            size_type, width, height = struct.unpack_from('=III', size, 8)
            if size_type != 1 or not (0 < width <= 9999 and 0 < height <= 9999):
                continue
            for interval_index in range(128):
                interval = bytearray(52)
                struct.pack_into('=IIIII', interval, 0, interval_index, pixel_format, width, height, 0)
                try:
                    fcntl.ioctl(descriptor, 0xc034564b, interval, True)
                except OSError:
                    break
                interval_type, numerator, denominator = struct.unpack_from('=III', interval, 16)
                if interval_type == 1 and 0 < numerator <= 999999 and 0 < denominator <= 999999 and denominator <= 240 * numerator:
                    modes.append({'format': formats[fourcc], 'resolution': f'{width}x{height}',
                                  'framerate': f'{denominator}/{numerator}'})
    return modes


def usb_cameras():
    cameras = []
    for path in Path('/dev').glob('video*'):
        if not re.fullmatch(r'video(?:0|[1-9][0-9]{0,3})', path.name):
            continue
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                capability = bytearray(104)
                fcntl.ioctl(descriptor, 0x80685600, capability, True)
                _, flags, device_flags = struct.unpack_from('=III', capability, 80)
                flags = device_flags if flags & 0x80000000 else flags
                if not flags & (0x00000001 | 0x00001000) or not camera_modes(descriptor):
                    continue
            finally:
                os.close(descriptor)
            name = capability[16:48].split(b'\0', 1)[0].decode('utf-8', errors='replace')
            name = ''.join(character for character in name if character.isprintable()).strip()
            cameras.append({'id': str(path), 'name': name or path.name})
        except OSError:
            continue
    return sorted(cameras, key=lambda camera: int(camera['id'].removeprefix('/dev/video')))


def load_builder(runtime):
    spec = importlib.util.spec_from_file_location("runway_pipeline", Path(runtime) / "start_pipeline.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def launch_tags(command):
    match = re.search(r'\btags=("(?:\\.|[^"\\])*")', command or "")
    if not match:
        return {}
    try:
        value = json.loads(match.group(1))
        tags = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return {}
    return tags if isinstance(tags, dict) else {}


def describe_run(status, detail):
    command = detail.get("launch_command") or ""
    tags = launch_tags(command)
    raw_config = tags.get("runway_config")
    try:
        if isinstance(raw_config, str):
            raw_config = json.loads(raw_config)
        config = PipelineConfig.parse(raw_config).json() if isinstance(raw_config, dict) else None
    except (TypeError, ValueError):
        config = None
    model = re.search(r"/models/runway/(yolo11|yolo26)/model\.xml", command)
    device = re.search(r"\bgvadetect\b[^!]*?\bdevice=([^\s]+)", command)
    selection = re.search(r"/images/runway/([A-Z0-9]{4})_([a-z0-9]+)", command)
    sequence = re.search(r"/sequences/(original|4k)/", command)
    uri = re.search(r'\buridecodebin\s+uri="([^" ]+)', command)
    camera = re.search(r'\bv4l2src\s+device=(/dev/video(?:0|[1-9][0-9]{0,3}))\s*!\s*(image/jpeg|video/x-raw),width=([0-9]+),height=([0-9]+),framerate=([0-9]+/[0-9]+)', command)
    if config is None:
        input_type = sequence.group(1) if sequence else "video"
        rtsp_uri = ""
        if uri and uri.group(1).startswith(("rtsp://", "rtsps://")):
            input_type, rtsp_uri = "rtsp", uri.group(1)
        elif re.search(r"\bv4l2src\b", command):
            input_type = "usb"
        elif not sequence and not uri:
            input_type = "4k"
        source_id = re.search(r'\bsource="([^"]+)"', command)
        name = f"Runway {status['id'][:8]}"
        if source_id and source_id.group(1).startswith("runway-detector-"):
            name = f"Runway detector ({source_id.group(1).removeprefix('runway-detector-')})"
        config = PipelineConfig(
            name=name,
            model=model.group(1) if model else "yolo26",
            device=device.group(1) if device else "CPU",
            airport=selection.group(1) if selection else "KATL",
            source=selection.group(2) if selection else "arcgis",
            input_type=input_type,
            confidence=float((re.search(r"\bthreshold=([0-9.]+)", command) or [None, "0.25"])[1]),
            rtsp_uri=rtsp_uri,
            usb_device=camera.group(1) if camera else "/dev/video0",
            usb_format="mjpeg" if not camera or camera.group(2) == "image/jpeg" else "raw",
            usb_resolution=f"{camera.group(3)}x{camera.group(4)}" if camera else "640x480",
            usb_framerate=camera.group(5) if camera else "30/1",
            preview_mode="split" if "tee name=preview" in command else
                          "browser-overlay" if input_type in {"original", "4k"} else "none",
        ).json()
    pipeline_id, run_id = tags.get("pipeline_id"), tags.get("run_id")
    return {
        **status,
        "id": status["id"],
        "instance_id": status["id"],
        "pipeline_id": pipeline_id if isinstance(pipeline_id, str) else None,
        "run_id": run_id if isinstance(run_id, str) else status["id"],
        "source_id": (re.search(r'\bsource="([^"]+)"', command) or [None, None])[1],
        "config": config,
        "desired": "stopped" if status["state"] in {"ABORTED", "COMPLETED", "ERROR", "FAILED", "STOPPED"} else "running",
    }


def create_app(image_root, preview_root, runtime, dlsps_url, metrics_url, mqtt_address="mosquitto:1883",
               airport="KATL", source="arcgis", capture_url="http://camera-capture:8000"):
    dataset = PipelineConfig.parse({"airport": airport, "source": source})
    app = web.Application(middlewares=[boundary], client_max_size=16_384)
    app.update(images=Path(image_root), previews=Path(preview_root),
               builder=load_builder(runtime), dlsps=dlsps_url.rstrip("/"),
               metrics=metrics_url.rstrip("/"), mqtt=mqtt_address,
               capture=capture_url.rstrip('/'), cleaned_captures=set(),
               airport=dataset.airport, source=dataset.source, lock=asyncio.Lock())

    async def resources(application):
        async with ClientSession(trust_env=False) as session:
            application["session"] = session
            yield

    app.cleanup_ctx.append(resources)

    async def request(method, path, body=None):
        return await remote_json(app["session"], method, app["dlsps"] + path, body=body)

    async def release_capture(run):
        run_id = run.get('run_id')
        config = run.get('config', {})
        if run_id and config.get('input_type') == 'usb' and config.get('usb_backend') == 'ffmpeg':
            with suppress(KeyError, ClientError, web.HTTPException, OSError, TimeoutError):
                await remote_json(app['session'], 'DELETE', f"{app['capture']}/sessions/{run_id}")

    async def runs(request_http):
        statuses = await request("GET", "/pipelines/status")
        result = []
        for status in statuses:
            detail = await request("GET", "/pipelines/" + status["id"])
            run = describe_run(status, detail)
            if status.get('state') in {'ABORTED', 'COMPLETED', 'ERROR', 'FAILED', 'STOPPED'} and status['id'] not in app['cleaned_captures']:
                await release_capture(run)
                app['cleaned_captures'].add(status['id'])
            result.append(run)
        app['cleaned_captures'].intersection_update(status['id'] for status in statuses)
        return web.json_response(result)

    async def submit(config, pipeline_id=None, run_id=None):
        settings = PipelineConfig.parse(config).json()
        settings.update(airport=app["airport"], source=app["source"])
        config = PipelineConfig.parse(settings)
        if config.input_type == 'usb':
            cameras = await asyncio.to_thread(usb_cameras)
            if config.usb_device not in {camera['id'] for camera in cameras}:
                raise web.HTTPConflict(text="Selected USB camera is unavailable")
        environment = config.environment()
        environment["MQTT_HOST"] = app["mqtt"]
        managed = {"pipeline_id": pipeline_id or str(uuid4()), "run_id": run_id or str(uuid4()),
                   "preview_mode": config.preview_mode, "config": config.json()}
        capture_reserved = False
        try:
            pipeline = await asyncio.to_thread(app["builder"].build_pipeline, environment, app["images"], managed)
            if config.input_type == 'usb' and config.usb_backend == 'ffmpeg':
                await remote_json(app['session'], 'POST', f"{app['capture']}/sessions/{managed['run_id']}", config.json())
                capture_reserved = True
            external_mqtt = app["mqtt"] not in {"mosquitto:1883", "tcp://mosquitto:1883", "ssl://mosquitto:1883"}
            validate_pipeline = config.input_type not in {"rtsp", "usb"} and not external_mqtt
            result = await request("POST", "/pipelines", app["builder"].submission_body(
                pipeline, config.input_type, validate_pipeline))
            instance_id = identifier(result["instance_id"])
        except (FileNotFoundError, NotADirectoryError):
            raise web.HTTPConflict(text="Dataset is not prepared") from None
        except BaseException:
            if capture_reserved:
                with suppress(Exception):
                    await asyncio.shield(release_capture({'run_id': managed['run_id'], 'config': config.json()}))
            raise
        return {"id": instance_id, "instance_id": instance_id, "pipeline_id": managed["pipeline_id"],
            "run_id": managed["run_id"], "source_id": f"runway-control:{managed['pipeline_id']}:{managed['run_id']}",
            "config": config.json(), "state": "QUEUED", "desired": "running",
            "avg_fps": None, "frame_fps": None, "frame_count": 0, "elapsed_time": None}

    async def start(request_http):
        body = await request_http.json()
        if not isinstance(body, dict) or set(body) != {"config"}:
            raise ValueError("Invalid run request")
        async with app["lock"]:
            record = await submit(body["config"])
        return web.json_response(record, status=201)

    async def restart(request_http):
        instance_id = identifier(request_http.match_info["instance_id"])
        async with app["lock"]:
            detail = await request("GET", "/pipelines/" + instance_id)
            run = describe_run({"id": instance_id, "state": detail.get("state", "STOPPED")}, detail)
            if run["desired"] == "running":
                raise web.HTTPConflict(text="Pipeline is already active")
            record = await submit(run["config"], pipeline_id=run.get("pipeline_id"))
        return web.json_response(record, status=201)

    async def stop(request_http):
        instance_id = identifier(request_http.match_info["instance_id"])
        async with app["lock"]:
            detail = await request("GET", "/pipelines/" + instance_id)
            run = describe_run({"id": instance_id, "state": detail.get("state", "RUNNING")}, detail)
            try:
                result = await request("DELETE", "/pipelines/" + instance_id)
            except web.HTTPConflict:
                result = {"instance_id": instance_id}
            await release_capture(run)
        return web.json_response(result, status=202)

    async def images(request_http):
        root = app["images"] if request_http.match_info["kind"] == "images" else app["previews"]
        response = web.FileResponse(image_path(root, request_http.match_info["image"]))
        response.headers["Cache-Control"] = "private, max-age=60"
        return response

    async def latest(request_http):
        instance_id = identifier(request_http.match_info["instance_id"])
        statuses = await request("GET", "/pipelines/status")
        status = next((item for item in statuses if item["id"] == instance_id), None)
        if status is None:
            raise KeyError(instance_id)
        detail = await request("GET", "/pipelines/" + instance_id)
        run = describe_run(status, detail)
        pipeline_id, run_id = run.get("pipeline_id"), run.get("run_id")
        if not pipeline_id or not run_id:
            raise KeyError("Preview is unavailable for this pipeline")
        path = app["previews"] / pipeline_id / run_id / "latest.json"
        try:
            result = json.loads(await asyncio.to_thread(path.read_text))
        except FileNotFoundError:
            raise KeyError("Preview not ready") from None
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def devices(request_http):
        try:
            rows = await request("GET", "/devices")
        except (KeyError, web.HTTPException, OSError):
            raise web.HTTPServiceUnavailable(text="OpenVINO devices unavailable") from None
        names = []
        for row in rows if isinstance(rows, list) else []:
            name = row.get("name") if isinstance(row, dict) else None
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", name) and name not in names:
                names.append(name)
        names.sort(key=lambda name: (name != "CPU", name))
        cameras = await asyncio.to_thread(usb_cameras)
        return web.json_response({"devices": names, "cameras": cameras})

    async def modes(request_http):
        name = request_http.match_info['device']
        path = f'/dev/{name}'
        if not re.fullmatch(r'video(?:0|[1-9][0-9]{0,3})', name):
            raise web.HTTPNotFound(text='Camera unavailable')
        cameras = await asyncio.to_thread(usb_cameras)
        if path not in {item['id'] for item in cameras}:
            raise web.HTTPNotFound(text='Camera unavailable')
        def enumerate_modes():
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                return camera_modes(descriptor)
            finally:
                os.close(descriptor)
        try:
            result = await asyncio.to_thread(enumerate_modes)
        except OSError:
            raise web.HTTPServiceUnavailable(text='Camera modes unavailable') from None
        return web.json_response({'modes': result})

    async def telemetry(request_http):
        result = await remote_json(app["session"], "GET", app["metrics"] + "/api/v1/metrics/latest")
        return web.json_response(result)

    async def health(request_http):
        return web.json_response({"service": "runway-detector-adapter", "status": "ok"})

    app.add_routes([web.get("/health", health), web.get("/api/devices", devices), web.get("/api/cameras/{device}/modes", modes), web.get("/api/runs", runs), web.post("/api/runs", start),
                    web.post("/api/runs/{instance_id}/start", restart),
                    web.delete("/api/runs/{instance_id}", stop),
                    web.get("/api/runs/{instance_id}/preview", latest),
                    web.get("/api/{kind:images|previews}/{image:.+}", images),
                    web.get("/api/metrics", telemetry)])
    return app