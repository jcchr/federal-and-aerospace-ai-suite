# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import tempfile
from pathlib import Path
import unittest
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

from backend import Controller, create_app
from detector import create_app as detector_app
from contracts import PipelineConfig
from transport import image_path


class ConfigTests(unittest.TestCase):
    def test_ffmpeg_disconnect_releases_stalled_capture(self):
        import importlib.util
        import sys
        import threading
        from unittest.mock import patch
        from urllib.request import ProxyHandler, build_opener
        spec = importlib.util.spec_from_file_location('camera_capture', Path(__file__).resolve().parents[2] / 'detector_runtime/camera_capture.py')
        capture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capture)
        server = capture.CaptureServer(('127.0.0.1', 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        run_id = str(uuid4())
        config = PipelineConfig.parse({'input_type': 'usb', 'usb_backend': 'ffmpeg'})
        self.assertTrue(server.reserve(run_id, config))
        released = threading.Event()
        original_release = server.release
        def release(session_id):
            original_release(session_id)
            released.set()
        opener = build_opener(ProxyHandler({}))
        with patch.object(server, 'release', side_effect=release), \
             patch.object(capture, 'command', return_value=[sys.executable, '-u', '-c', 'import sys,time; sys.stdout.buffer.write(b"x"); sys.stdout.flush(); time.sleep(30)']):
            with opener.open(f'http://127.0.0.1:{server.server_port}/stream/{run_id}', timeout=5) as response:
                self.assertEqual(response.read(1), b'x')
            self.assertTrue(released.wait(5))
        self.assertNotIn(run_id, server.sessions)

    def test_ffmpeg_capture_timeout_reports_failure_and_releases_session(self):
        import importlib.util
        import sys
        import threading
        from unittest.mock import patch
        from urllib.error import HTTPError
        from urllib.request import ProxyHandler, build_opener
        spec = importlib.util.spec_from_file_location('camera_capture', Path(__file__).resolve().parents[2] / 'detector_runtime/camera_capture.py')
        capture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capture)
        server = capture.CaptureServer(('127.0.0.1', 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        run_id = str(uuid4())
        config = PipelineConfig.parse({'input_type': 'usb', 'usb_backend': 'ffmpeg'})
        self.assertTrue(server.reserve(run_id, config))
        opener = build_opener(ProxyHandler({}))
        with patch.object(capture, 'START_TIMEOUT', 0.1), \
             patch.object(capture, 'command', return_value=[sys.executable, '-c', 'import time; time.sleep(30)']):
            with self.assertRaises(HTTPError) as error:
                opener.open(f'http://127.0.0.1:{server.server_port}/stream/{run_id}', timeout=5)
        self.assertEqual(error.exception.code, 504)
        self.assertEqual(error.exception.reason, 'Camera did not produce frames')
        error.exception.close()
        self.assertNotIn(run_id, server.sessions)

    def test_ffmpeg_capture_session_stream_and_cleanup(self):
        import importlib.util
        import json
        import sys
        import threading
        from unittest.mock import patch
        from urllib.request import ProxyHandler, Request, build_opener
        spec = importlib.util.spec_from_file_location('camera_capture', Path(__file__).resolve().parents[2] / 'detector_runtime/camera_capture.py')
        capture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capture)
        server = capture.CaptureServer(('127.0.0.1', 0))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        run_id = str(uuid4())
        base = f'http://127.0.0.1:{server.server_port}'
        opener = build_opener(ProxyHandler({}))
        body = json.dumps({'input_type': 'usb', 'usb_backend': 'ffmpeg'}).encode()
        request = Request(f'{base}/sessions/{run_id}', data=body, method='POST')
        with patch.object(capture.Path, 'is_char_device', return_value=True), \
             patch.object(capture, 'command', return_value=[sys.executable, '-c', 'import sys; sys.stdout.buffer.write(b"frames")']):
            with opener.open(request, timeout=5) as response:
                self.assertEqual(response.status, 201)
            with opener.open(f'{base}/stream/{run_id}', timeout=5) as response:
                self.assertEqual(response.read(), b'frames')
        self.assertNotIn(run_id, server.sessions)

    def test_camera_mode_enumeration(self):
        import struct
        from unittest.mock import patch
        from detector import camera_modes
        def ioctl(descriptor, request, data, mutate):
            index = struct.unpack_from('=I', data)[0]
            if index:
                raise OSError()
            if request == 0xc0405602:
                data[44:48] = b'MJPG'
            elif request == 0xc02c564a:
                struct.pack_into('=III', data, 8, 1, 3840, 2160)
            elif request == 0xc034564b:
                struct.pack_into('=III', data, 16, 1, 1, 5)
        with patch('detector.fcntl.ioctl', side_effect=ioctl):
            self.assertEqual(camera_modes(9), [{'format': 'mjpeg', 'resolution': '3840x2160', 'framerate': '5/1'}])

    def test_usb_camera_discovery_excludes_metadata_nodes(self):
        import struct
        from unittest.mock import patch
        from detector import usb_cameras
        paths = [Path('/dev/video0'), Path('/dev/video1'), Path('/dev/video2')]
        def query(fd, request, capability, mutate):
            capability[16:24] = b'Camera A' if fd == 10 else b'Camera B'
            struct.pack_into('=III', capability, 80, 0, 0x80000000,
                             0x00800000 if fd == 11 else 0x00000001)
        with patch('detector.Path') as device_path, patch('detector.os.open', side_effect=[10, 11, 12]), \
                         patch('detector.os.close') as close, patch('detector.fcntl.ioctl', side_effect=query), \
                         patch('detector.camera_modes', return_value=[{'format': 'mjpeg', 'resolution': '640x480', 'framerate': '30/1'}]):
            device_path.return_value.glob.return_value = paths
            self.assertEqual(usb_cameras(), [{'id': '/dev/video0', 'name': 'Camera A'},
                                              {'id': '/dev/video2', 'name': 'Camera B'}])
            self.assertEqual(close.call_count, 3)

    def test_usb_camera_discovery_excludes_devices_without_modes(self):
        import struct
        from unittest.mock import patch
        from detector import usb_cameras
        paths = [Path('/dev/video0'), Path('/dev/video2')]
        def query(fd, request, capability, mutate):
            capability[16:24] = b'Camera A' if fd == 10 else b'Camera B'
            struct.pack_into('=III', capability, 80, 0, 0x80000000, 0x00000001)
        with patch('detector.Path') as device_path, patch('detector.os.open', side_effect=[10, 12]), \
             patch('detector.os.close') as close, patch('detector.fcntl.ioctl', side_effect=query), \
             patch('detector.camera_modes', side_effect=[[], [{'format': 'mjpeg', 'resolution': '640x480', 'framerate': '30/1'}]]):
            device_path.return_value.glob.return_value = paths
            self.assertEqual(usb_cameras(), [{'id': '/dev/video2', 'name': 'Camera B'}])
            self.assertEqual(close.call_count, 2)

    def test_schema_rejects_raw_pipelines_and_unsupported_combinations(self):
        for body in ({"pipeline": "fakesrc ! fakesink"}, {"confidence": True},
                     {"device": "CPU ! fakesink"}, {"input_framerate": "0/1"},
                     {"input_type": "video", "preview_mode": "browser-overlay"},
                     {"input_type": "usb", "preview_mode": "browser-overlay"},
                     {"input_type": "usb", "usb_device": "/dev/video0 ! fakesink"},
                     {"input_type": "usb", "usb_device": "/dev/null"},
                     {"input_type": "usb", "usb_format": "mjpeg ! fakesink"},
                     {"input_type": "usb", "usb_backend": "ffmpeg ! fakesink"},
                     {"input_type": "usb", "usb_resolution": "640x480 ! fakesink"},
                     {"input_type": "usb", "usb_framerate": "241/1"},
                     {"input_type": "rtsp", "rtsp_uri": "rtsp://user:secret@camera/video"}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                PipelineConfig.parse(body)

    def test_all_preview_modes_validate(self):
        for mode in ("split", "browser-overlay", "none"):
            self.assertEqual(PipelineConfig.parse({"preview_mode": mode}).preview_mode, mode)

    def test_usb_camera_supports_live_preview(self):
        config = PipelineConfig.parse({"input_type": "usb", "preview_mode": "split"})
        self.assertEqual(config.environment()["INPUT_TYPE"], "usb")

    def test_image_endpoint_cannot_escape_its_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "images"
            root.mkdir()
            outside = Path(directory) / "secret.jpg"
            outside.write_bytes(b"not public")
            (root / "escape.jpg").symlink_to(outside)
            for name in ("../secret.jpg", "/secret.jpg", "escape.jpg", "..\\secret.jpg"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    image_path(root, name)


class BuildProxyTests(unittest.TestCase):
    def test_remote_control_does_not_require_the_external_detector_network(self):
        import json
        import subprocess
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run([
            "docker", "compose", "--project-directory", str(root), "--env-file", os.devnull,
            "-f", str(root / "compose/control.yaml"), "config", "--format", "json",
        ], capture_output=True, text=True, check=True)
        payload = json.loads(result.stdout)
        self.assertEqual(set(payload["networks"]), {"default"})
        self.assertNotIn("detector", payload["services"]["control"]["networks"])

    def test_same_host_control_optionally_adds_the_detector_network(self):
        import json
        import subprocess
        root = Path(__file__).resolve().parents[2]
        environment = os.environ.copy()
        environment["DETECTOR_NETWORK"] = "runway-detector_default"
        result = subprocess.run([
            "docker", "compose", "--project-directory", str(root), "--env-file", os.devnull,
            "-f", str(root / "compose/control.yaml"),
            "-f", str(root / "compose/control.detector-network.yaml"),
            "config", "--format", "json",
        ], env=environment, capture_output=True, text=True, check=True)
        payload = json.loads(result.stdout)
        self.assertIn("detector", payload["networks"])
        self.assertEqual(payload["networks"]["detector"]["name"], "runway-detector_default")
        self.assertIn("detector", payload["services"]["control"]["networks"])

    def test_make_forwards_proxy_arguments_without_embedding_values(self):
        import json
        import subprocess
        for settings, expected in (
                ({"http_proxy": "http://proxy.invalid:3128", "no_proxy": "localhost,127.0.0.1"},
                 ["http://proxy.invalid:3128", "http://proxy.invalid:3128", "localhost,127.0.0.1"]),
                ({"HTTP_PROXY": "", "HTTPS_PROXY": "", "http_proxy": "http://proxy.invalid:3128",
                  "https_proxy": "http://secure-proxy.invalid:3128"},
                 ["http://proxy.invalid:3128", "http://secure-proxy.invalid:3128", ""]),
                ({"HTTP_PROXY": "http://upper.invalid:3128", "http_proxy": "http://lower.invalid:3128"},
                 ["http://upper.invalid:3128", "http://upper.invalid:3128", ""])):
            with self.subTest(settings=settings), tempfile.TemporaryDirectory() as directory:
                executable = Path(directory) / "docker"
                executable.write_text("#!/usr/bin/env python3\nimport json, os, sys\n"
                    "print(json.dumps({'args':sys.argv[1:], 'proxy':[os.environ.get(key, '') "
                    "for key in ('HTTP_PROXY','HTTPS_PROXY','NO_PROXY')]}))\n")
                executable.chmod(0o755)
                environment = {key: value for key, value in os.environ.items()
                               if key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}}
                environment.update(settings)
                environment["PATH"] = directory + os.pathsep + environment["PATH"]
                root = Path(__file__).resolve().parents[2]
                result = subprocess.run(["make", "-s", "--no-print-directory", "-C", str(root / "control_app"), "build"],
                                        env=environment, capture_output=True, text=True, check=True)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["args"], ["compose", "--project-name", "control-app",
                                                  "--project-directory", str(root), "--env-file", str(root / ".env") if (root / ".env").exists() else os.devnull,
                                                  "-f", str(root / "compose/control.yaml"), "build", "--build-arg", "HTTP_PROXY",
                                                  "--build-arg", "HTTPS_PROXY", "--build-arg", "NO_PROXY"])
                self.assertEqual(payload["proxy"], expected)


class BackendTests(AioHTTPTestCase):
    async def get_application(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.runs = []
        self.cameras = [{"id": "/dev/video0", "name": "Camera A"}, {"id": "/dev/video2", "name": "Camera B"}]
        self.submissions = []
        self.stop_calls = []
        upstream = web.Application()

        async def runs(request):
            return web.json_response(self.runs)

        async def make_run(config):
            instance_id = str(uuid4())
            pipeline_id, run_id = str(uuid4()), str(uuid4())
            record = {"id": instance_id, "instance_id": instance_id, "pipeline_id": pipeline_id,
                      "run_id": run_id, "source_id": f"runway-control:{pipeline_id}:{run_id}",
                      "config": config, "state": "RUNNING", "desired": "running",
                      "avg_fps": 10, "frame_fps": 10, "frame_count": 1}
            self.runs.append(record)
            return record

        async def start(request):
            body = await request.json()
            self.submissions.append(body)
            return web.json_response(await make_run(body["config"]), status=201)

        async def restart(request):
            old = next(run for run in self.runs if run["id"] == request.match_info["instance_id"])
            return web.json_response(await make_run(old["config"]), status=201)

        async def stop(request):
            instance_id = request.match_info["instance_id"]
            self.stop_calls.append(instance_id)
            for run in self.runs:
                if run["id"] == instance_id:
                    run["state"] = "ABORTED"
                    run["desired"] = "stopped"
            return web.json_response({"instance_id": instance_id})

        async def image(request):
            return web.Response(body=b"jpeg-bytes", content_type="image/jpeg")

        async def preview(request):
            run = next(run for run in self.runs if run["id"] == request.match_info["instance_id"])
            return web.json_response({"pipeline_id": run["pipeline_id"], "run_id": run["run_id"],
                                      "preview_id": f"{run['pipeline_id']}/{run['run_id']}/00000000000000000001.jpg",
                                      "created": 1})

        async def devices(request):
            return web.json_response({"devices": ["CPU", "GPU"], "cameras": self.cameras})

        async def camera_modes(request):
            return web.json_response({'modes': [{'format': 'mjpeg', 'resolution': '3840x2160', 'framerate': '5/1'}]})

        upstream.add_routes([web.get("/api/runs", runs), web.post("/api/runs", start),
            web.post("/api/runs/{instance_id}/start", restart),
            web.delete("/api/runs/{instance_id}", stop),
            web.get("/api/runs/{instance_id}/preview", preview), web.get("/api/devices", devices),
            web.get('/api/cameras/{device}/modes', camera_modes),
            web.get("/api/images/{path:.+}", image),
            web.get("/api/previews/{path:.+}", image)])
        self.upstream = TestClient(TestServer(upstream))
        await self.upstream.start_server()
        return create_app(str(self.upstream.make_url("")), workers=False,
                  removed_path=Path(self.temporary.name) / "removed.json")

    async def tearDownAsync(self):
        await super().tearDownAsync()
        await self.upstream.close()
        self.temporary.cleanup()

    async def call(self, method, path, body=None):
        return await self.client.request(method, path, json=body)

    async def create(self, mode="none"):
        response = await self.call("POST", "/api/pipelines", {"config": {"preview_mode": mode}})
        self.assertEqual(response.status, 201)
        return await response.json()

    async def test_aborted_instance_is_hidden_and_new_submission_creates_instance(self):
        record = await self.create()
        path = "/api/pipelines/" + record["id"]
        self.assertEqual(record["state"], "RUNNING")
        self.assertEqual((await self.call("POST", path + "/start")).status, 409)
        self.assertEqual((await (await self.call("GET", path)).json())["state"], "RUNNING")
        self.assertEqual((await self.call("POST", path + "/stop")).status, 202)
        await self.app["controller"].reconcile()
        self.assertEqual((await self.call("GET", path)).status, 404)
        self.assertEqual(self.runs[0]["state"], "ABORTED")
        response = await self.call("GET", "/api/snapshot")
        self.assertEqual((await response.json())["pipelines"], [])
        response = await self.call("POST", "/api/pipelines", {"config": record["config"]})
        self.assertEqual(response.status, 201)
        restarted = await response.json()
        self.assertNotEqual(restarted["id"], record["id"])
        self.assertEqual(restarted["state"], "RUNNING")
        self.assertEqual(len(self.stop_calls), 1)

    async def test_terminal_pipeline_restart_keeps_the_existing_ui_id(self):
        record = await self.create()
        old_id = record["id"]
        for run in self.runs:
            if run["id"] == old_id:
                run["state"] = "COMPLETED"
                run["desired"] = "stopped"
        await self.app["controller"].reconcile()
        response = await self.call("POST", f"/api/pipelines/{old_id}/start")
        self.assertEqual(response.status, 202)
        restarted = await response.json()
        self.assertEqual(restarted["id"], old_id)
        snapshot = await (await self.call("GET", "/api/snapshot")).json()
        ids = [item["id"] for item in snapshot["pipelines"]]
        self.assertIn(old_id, ids)
        self.assertEqual(len(ids), 1)

    async def test_remove_failed_pipeline_persists_without_stopping_or_hiding_running(self):
        failed = await self.create()
        running = await self.create()
        for run in self.runs:
            if run["id"] == failed["id"]:
                run["state"] = "ERROR"
        await self.app["controller"].reconcile()
        self.assertEqual((await self.call("POST", f"/api/pipelines/{running['id']}/remove")).status, 409)
        response = await self.call("POST", f"/api/pipelines/{failed['id']}/remove")
        self.assertEqual(response.status, 200)
        self.assertEqual(self.stop_calls, [])
        await self.app["controller"].reconcile()
        snapshot = await (await self.call("GET", "/api/snapshot")).json()
        self.assertEqual([item["id"] for item in snapshot["pipelines"]], [running["id"]])
        self.assertTrue(any(run["id"] == failed["id"] for run in self.runs))
        restored = Controller(str(self.upstream.make_url("")), Path(self.temporary.name) / "removed.json")
        restored.session = self.app["controller"].session
        await restored.reconcile()
        self.assertEqual([item["id"] for item in restored.snapshot()["pipelines"]], [running["id"]])
        next(run for run in self.runs if run["id"] == failed["id"])["state"] = "RUNNING"
        await restored.reconcile()
        self.assertIn(failed["id"], [item["id"] for item in restored.snapshot()["pipelines"]])

    async def test_snapshot_lists_available_cameras(self):
        await self.app["controller"].reconcile()
        snapshot = await (await self.call("GET", "/api/snapshot")).json()
        self.assertEqual(snapshot["cameras"], self.cameras)
        self.cameras = []
        await self.app["controller"].reconcile()
        snapshot = await (await self.call("GET", "/api/snapshot")).json()
        self.assertEqual(snapshot["cameras"], [])

    async def test_camera_modes_are_proxied(self):
        response = await self.call('GET', '/api/cameras/video0/modes')
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())['modes'][0]['resolution'], '3840x2160')
        self.assertEqual((await self.call('GET', '/api/cameras/invalid/modes')).status, 404)

    async def test_mqtt_run_filter_empty_results_order_and_proxy(self):
        import json
        record = await self.create("browser-overlay")
        controller = self.app["controller"]
        path = "/api/pipelines/" + record["id"]
        payload = {"tags": {"pipeline_id": record["pipeline_id"], "run_id": record["run_id"]},
                   "timestamp": 0, "image_id": "4K/example.jpg"}
        self.assertTrue(controller.ingest(json.dumps(payload)))
        self.assertEqual(controller.snapshot()["pipelines"][0]["latest"]["objects"], [])
        self.assertFalse(controller.ingest(json.dumps(payload)))
        payload["tags"]["run_id"] = str(uuid4())
        payload["timestamp"] = 1
        self.assertFalse(controller.ingest(json.dumps(payload)))
        response = await self.call("GET", path + "/image")
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"jpeg-bytes")
        self.assertEqual((await self.call("GET", path + "/image?image_id=../secret.jpg")).status, 404)

    async def test_detection_history_includes_throttled_inferences(self):
        import json
        from unittest.mock import patch
        record = await self.create()
        controller = self.app["controller"]
        payload = {"tags": {"pipeline_id": record["pipeline_id"], "run_id": record["run_id"]}}
        events = []
        with patch.object(controller, "emit", side_effect=lambda event, data: events.append((event, data))):
            with patch("backend.time.time", return_value=100):
                for timestamp in range(12):
                    payload.update(timestamp=timestamp, objects=[{"x": timestamp}])
                    self.assertTrue(controller.ingest(json.dumps(payload)))
            with patch("backend.time.time", return_value=101):
                payload.update(timestamp=12, objects=[])
                self.assertTrue(controller.ingest(json.dumps(payload)))
        history = controller.snapshot()["pipelines"][0]["detection_history"]
        self.assertEqual([item["timestamp"] for item in history], list(range(12, 2, -1)))
        self.assertEqual(history[0]["objects"], [])
        self.assertEqual(events[-1][1]["history"], history)
        self.assertEqual(len(events), 2)

    async def test_latency_is_aggregated_per_run_and_expires(self):
        import json
        from unittest.mock import patch
        first = await self.create()
        second = await self.create()
        controller = self.app["controller"]
        payload = {"tags": {"pipeline_id": first["pipeline_id"], "run_id": first["run_id"]},
                   "timestamp": 0, "latency_ms": 0}
        with patch("backend.time.monotonic", return_value=100):
            self.assertTrue(controller.ingest(json.dumps(payload)))
            payload.update(timestamp=1, latency_ms=40)
            self.assertTrue(controller.ingest(json.dumps(payload)))
            payload.update(timestamp=2, latency_ms=-1)
            self.assertTrue(controller.ingest(json.dumps(payload)))
            payload.update(timestamp=3, latency_ms=10 ** 400)
            self.assertTrue(controller.ingest(json.dumps(payload)))
            payload.update(timestamp=4, latency_ms=True)
            self.assertTrue(controller.ingest(json.dumps(payload)))
            items = {item["id"]: item for item in controller.snapshot()["pipelines"]}
            self.assertEqual(items[first["id"]]["stats"]["latency_ms"], 20)
            self.assertEqual(items[first["id"]]["stats"]["latency_p95_ms"], 40)
            self.assertNotIn("latency_ms", items[second["id"]].get("stats", {}))
        with patch("backend.time.monotonic", return_value=106):
            item = next(item for item in controller.snapshot()["pipelines"] if item["id"] == first["id"])
            self.assertNotIn("latency_ms", item.get("stats", {}))

    async def test_unmanaged_pipeline_latency_uses_unique_source(self):
        import json
        record = await self.create()
        controller = self.app["controller"]
        record.update(pipeline_id=None, run_id=record["id"], source_id="runway-detector-4k")
        controller.pipelines[record["id"]] = record
        payload = {"source": "runway-detector-4k", "timestamp": 0, "latency_ms": 32}
        self.assertTrue(controller.ingest(json.dumps(payload)))
        self.assertEqual(controller.view(record)["stats"]["latency_ms"], 32)
        other = {**record, "id": str(uuid4())}
        controller.pipelines[other["id"]] = other
        payload["timestamp"] = 1
        self.assertFalse(controller.ingest(json.dumps(payload)))

    async def test_latency_and_frame_order_reset_on_restart(self):
        import json
        record = await self.create()
        controller = self.app["controller"]
        payload = {"tags": {"pipeline_id": record["pipeline_id"], "run_id": record["run_id"]},
                   "timestamp": 100, "latency_ms": 50}
        self.assertTrue(controller.ingest(json.dumps(payload)))
        self.runs[0]["state"] = "COMPLETED"
        await controller.reconcile()
        response = await self.call("POST", f"/api/pipelines/{record['id']}/start")
        self.assertEqual(response.status, 202)
        restarted = await response.json()
        self.assertNotIn("latency_ms", restarted.get("stats", {}))
        payload["timestamp"] = 101
        self.assertFalse(controller.ingest(json.dumps(payload)))
        payload.update(tags={"pipeline_id": restarted["pipeline_id"], "run_id": restarted["run_id"]},
                       timestamp=0, latency_ms=20)
        self.assertTrue(controller.ingest(json.dumps(payload)))
        self.assertEqual(controller.view(controller.pipelines[record["id"]])["stats"]["latency_ms"], 20)

    async def test_no_display_does_not_proxy(self):
        record = await self.create()
        self.assertEqual((await self.call("GET", "/api/pipelines/" + record["id"] + "/image")).status, 404)
        self.assertEqual((await self.client.get("/api/snapshot")).status, 200)
        response = await self.client.post("/api/pipelines", json={}, headers={
            "Origin": "https://untrusted.example"})
        self.assertEqual(response.status, 403)

    async def test_ui_shell_and_api_are_public(self):
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        html = await response.text()
        self.assertIn("RUNWAY CONTROL", html)
        self.assertNotIn('name="airport"', html)
        self.assertNotIn('name="source"', html)
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertEqual((await self.client.get("/api/snapshot")).status, 200)
        self.assertEqual((await self.client.post("/")).status, 405)
        response = await self.client.get("/static/core.mjs")
        self.assertEqual(response.status, 200)
        self.assertIn("resourceView", await response.text())

    async def test_split_preview_selection_is_scoped_to_current_run(self):
        record = await self.create("split")
        path = "/api/pipelines/" + record["id"]
        preview_id = f"{record['pipeline_id']}/{record['run_id']}/00000000000000000001.jpg"
        response = await self.call("GET", path + "/image?preview_id=" + preview_id)
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"jpeg-bytes")
        stale = f"{record['id']}/{uuid4()}/00000000000000000001.jpg"
        self.assertEqual((await self.call("GET", path + "/image?preview_id=" + stale)).status, 404)
        self.assertEqual((await self.call("GET", path + "/image?preview_id=../secret.jpg")).status, 404)

    async def test_sse_starts_with_snapshot_and_emits_updates(self):
        response = await self.call("GET", "/api/events")
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.content.readline(), b"event: snapshot\n")
        self.assertTrue((await response.content.readline()).startswith(b"data: "))
        await response.content.readline()
        await self.create()
        self.assertTrue((await response.content.readline()).startswith(b"id: "))
        self.assertEqual(await response.content.readline(), b"event: pipeline\n")
        response.close()

    async def test_uncertain_submission_is_not_persisted_outside_dlsps(self):
        from unittest.mock import AsyncMock, patch
        controller = self.app["controller"]
        with patch.object(controller, "remote", AsyncMock(side_effect=TimeoutError)):
            self.assertEqual((await self.call("POST", "/api/pipelines", {"config": {}})).status, 503)
        self.assertEqual(controller.snapshot()["pipelines"], [])

    async def test_slow_sse_reader_gets_fresh_snapshot(self):
        import asyncio
        controller = self.app["controller"]
        channel = asyncio.Queue(maxsize=1)
        controller.queues.add(channel)
        try:
            controller.emit("old", {})
            await self.create()
            serial, event, payload = channel.get_nowait()
            self.assertEqual(event, "snapshot")
            self.assertEqual(len(payload["pipelines"]), 1)
        finally:
            controller.queues.discard(channel)

    async def test_failed_stop_leaves_dlsps_inventory_unchanged(self):
        from unittest.mock import AsyncMock, patch
        record = await self.create()
        path = "/api/pipelines/" + record["id"]
        controller = self.app["controller"]
        with patch.object(controller, "remote", AsyncMock(side_effect=web.HTTPServiceUnavailable)):
            self.assertEqual((await self.call("POST", path + "/stop")).status, 503)
        self.assertEqual(controller.pipelines[record["id"]]["state"], "RUNNING")
        await controller.reconcile()
        self.assertEqual(self.stop_calls, [])

 
class DetectorTests(AioHTTPTestCase):
    async def get_application(self):
        import json
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        selection = self.root / "images"
        (selection / "original").mkdir(parents=True)
        (selection / "4K").mkdir()
        (selection / "original" / "KATL-test.jpg").write_bytes(b"source-jpeg")
        (selection / "4K" / "KATL-test.jpg").write_bytes(b"source-jpeg")
        (selection / "manifest.json").write_text(json.dumps({"images": ["KATL-test.jpg"]}))
        self.instances = {}
        self.commands = []
        self.submissions = []
        self.capture_sessions = {}
        self.fail_submission = False
        upstream = web.Application()

        async def statuses(request):
            return web.json_response([{"id": key, **{k: v for k, v in row.items() if k != "launch_command"}}
                                      for key, row in self.instances.items()])

        async def details(request):
            return web.json_response(self.instances[request.match_info["instance_id"]])

        async def create(request):
            body = await request.json()
            self.commands.append(body["pipeline"])
            self.submissions.append(body)
            if self.fail_submission:
                return web.json_response({}, status=500)
            instance_id = str(uuid4())
            self.instances[instance_id] = {"state": "RUNNING", "avg_fps": 10, "frame_fps": 10,
                                           "frame_count": 1, "launch_command": body["pipeline"]}
            return web.json_response({"instance_id": instance_id})

        async def stop(request):
            self.instances[request.match_info["instance_id"]]["state"] = "ABORTED"
            return web.json_response({"instance_id": request.match_info["instance_id"]})

        async def reserve_capture(request):
            self.capture_sessions[request.match_info['run_id']] = await request.json()
            return web.json_response({}, status=201)

        async def release_capture(request):
            self.capture_sessions.pop(request.match_info['run_id'], None)
            return web.json_response({})

        upstream.add_routes([web.get("/pipelines/status", statuses), web.post("/pipelines", create),
                            web.get("/pipelines/{instance_id}", details),
                            web.delete("/pipelines/{instance_id}", stop),
                            web.post('/sessions/{run_id}', reserve_capture),
                            web.delete('/sessions/{run_id}', release_capture)])
        self.upstream = TestClient(TestServer(upstream))
        await self.upstream.start_server()
        runtime = Path(__file__).resolve().parents[2] / "detector_runtime"
        return detector_app(self.root / "images", self.root / "previews", runtime,
                    str(self.upstream.make_url("")), str(self.upstream.make_url("")),
                    capture_url=str(self.upstream.make_url("")))

    async def tearDownAsync(self):
        await super().tearDownAsync()
        await self.upstream.close()
        self.temporary.cleanup()

    async def call(self, method, path, body=None):
        return await self.client.request(method, path, json=body)

    async def test_create_modes_are_dlsps_instances_and_stop_is_instance_scoped(self):
        records = []
        for mode in ("none", "browser-overlay", "split"):
            response = await self.call("POST", "/api/runs", {"config": {"preview_mode": mode}})
            self.assertEqual(response.status, 201)
            record = await response.json()
            records.append(record)
            pipeline = self.commands[-1]
            self.assertIn(record["run_id"], pipeline)
            self.assertEqual("tee name=preview" in pipeline, mode == "split")
            self.assertEqual("PreviewWriter" in pipeline, mode == "split")
            self.assertIn("runway_config", pipeline)
            if mode == "split":
                self.assertIn("leaky=downstream max-size-buffers=1", pipeline)
        self.assertEqual(len(self.commands), 3)
        self.assertEqual(len(await (await self.call("GET", "/api/runs")).json()), 3)
        response = await self.call("DELETE", f"/api/runs/{records[1]['id']}")
        self.assertEqual(response.status, 202)
        self.assertEqual(sum(row["state"] == "ABORTED" for row in self.instances.values()), 1)

    async def test_restart_assigns_new_run_identity(self):
        response = await self.call("POST", "/api/runs", {"config": {"preview_mode": "none"}})
        original = await response.json()
        self.instances[original["id"]]["state"] = "COMPLETED"
        response = await self.call("POST", f"/api/runs/{original['id']}/start")
        self.assertEqual(response.status, 201)
        restarted = await response.json()
        self.assertEqual(restarted["pipeline_id"], original["pipeline_id"])
        self.assertNotEqual(restarted["run_id"], original["run_id"])
        self.assertIn(restarted["run_id"], self.commands[-1])

    async def test_usb_pipeline_is_submitted_and_recognized(self):
        from unittest.mock import patch
        with patch("detector.usb_cameras", return_value=[{"id": "/dev/video2", "name": "Camera"}]):
            missing = await self.call("POST", "/api/runs", {"config": {"input_type": "usb", "usb_device": "/dev/video0"}})
            self.assertEqual(missing.status, 409)
            response = await self.call("POST", "/api/runs", {"config": {"input_type": "usb", "usb_device": "/dev/video2", "preview_mode": "split"}})
        self.assertEqual(response.status, 201)
        record = await response.json()
        self.assertEqual(record["config"]["input_type"], "usb")
        self.assertIn("v4l2src device=/dev/video2", self.commands[-1])
        self.assertIn("tee name=preview", self.commands[-1])
        self.assertFalse(self.submissions[-1]["validate_pipeline"])
        instance_id = str(uuid4())
        self.instances[instance_id] = {"state": "RUNNING", "launch_command":
            'v4l2src device=/dev/video2 ! video/x-raw,width=1280,height=720,framerate=15/1 ! gvadetect device=CPU ! gvametaconvert source="runway-detector-usb"'}
        records = await (await self.call("GET", "/api/runs")).json()
        config = next(item for item in records if item["id"] == instance_id)["config"]
        self.assertEqual((config["input_type"], config["usb_device"], config["usb_format"], config["usb_resolution"], config["usb_framerate"]),
                 ("usb", "/dev/video2", "raw", "1280x720", "15/1"))

    async def test_ffmpeg_capture_is_reserved_and_released(self):
        from unittest.mock import patch
        with patch('detector.usb_cameras', return_value=[{'id': '/dev/video0', 'name': 'Camera'}]):
            response = await self.call('POST', '/api/runs', {'config': {
                'input_type': 'usb', 'usb_backend': 'ffmpeg', 'preview_mode': 'split'}})
        self.assertEqual(response.status, 201)
        record = await response.json()
        self.assertIn(record['run_id'], self.capture_sessions)
        self.assertIn(f"souphttpsrc location=\"http://camera-capture:8000/stream/{record['run_id']}\"", self.commands[-1])
        self.assertIn('matroskademux ! jpegdec', self.commands[-1])
        response = await self.call('DELETE', f"/api/runs/{record['id']}")
        self.assertEqual(response.status, 202)
        self.assertNotIn(record['run_id'], self.capture_sessions)

    async def test_ffmpeg_capture_is_released_when_submission_fails(self):
        from unittest.mock import patch
        self.fail_submission = True
        with patch('detector.usb_cameras', return_value=[{'id': '/dev/video0', 'name': 'Camera'}]):
            response = await self.call('POST', '/api/runs', {'config': {
                'input_type': 'usb', 'usb_backend': 'ffmpeg', 'preview_mode': 'none'}})
        self.assertEqual(response.status, 502)
        self.assertEqual(self.capture_sessions, {})

    async def test_pipeline_creation_uses_prerequisite_dataset_selection(self):
        import json
        selection = self.root / "images"
        (selection / "original" / "KJFK-test.jpg").write_bytes(b"source-jpeg")
        (selection / "4K" / "KJFK-test.jpg").write_bytes(b"source-jpeg")
        (selection / "manifest.json").write_text(json.dumps({"images": ["KJFK-test.jpg"]}))
        runtime = Path(__file__).resolve().parents[2] / "detector_runtime"
        adapter = detector_app(self.root / "images", self.root / "previews", runtime,
                               str(self.upstream.make_url("")), str(self.upstream.make_url("")),
                               airport="KJFK", source="bingmaps")
        client = TestClient(TestServer(adapter))
        await client.start_server()
        try:
            response = await client.post("/api/runs", json={"config": {
                "airport": "KLAX", "source": "flsim", "preview_mode": "none"}})
            self.assertEqual(response.status, 201)
            record = await response.json()
            self.assertEqual(record["config"]["airport"], "KJFK")
            self.assertEqual(record["config"]["source"], "bingmaps")
            self.assertIn("/sequences/4k/", self.commands[-1])
        finally:
            await client.close()

    async def test_unmanaged_dlsps_instance_is_not_filtered_out(self):
        instance_id = str(uuid4())
        self.instances[instance_id] = {"state": "RUNNING", "launch_command":
            'videotestsrc ! gvadetect name=detection model="/home/pipeline-server/resources/models/runway/yolo26/model.xml" device=GPU threshold=0.25 ! fakesink'}
        response = await self.call("GET", "/api/runs")
        records = await response.json()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["id"], instance_id)
        self.assertEqual(records[0]["config"]["device"], "GPU")

    async def test_sources_previews_and_path_boundaries(self):
        import json
        response = await self.call("GET", "/api/images/4K/KATL-test.jpg")
        self.assertEqual(await response.read(), b"source-jpeg")
        pipeline_id, run_id, instance_id = str(uuid4()), str(uuid4()), str(uuid4())
        directory = self.root / "previews" / pipeline_id / run_id
        directory.mkdir(parents=True)
        (directory / "frame.jpg").write_bytes(b"preview-jpeg")
        (directory / "latest.json").write_text(json.dumps({"preview_id": f"{pipeline_id}/{run_id}/00000000000000000001.jpg",
                                                             "pipeline_id": pipeline_id, "run_id": run_id, "created": 1}))
        self.instances[instance_id] = {"state": "RUNNING", "launch_command":
            f'videotestsrc ! gvametaconvert source="runway-control:{pipeline_id}:{run_id}" tags="{{\\"pipeline_id\\": \\"{pipeline_id}\\", \\"run_id\\": \\"{run_id}\\", \\"runway_config\\": \\"{{\\\\\\"name\\\\\\":\\\\\\"Runway\\\\\\",\\\\\\"model\\\\\\":\\\\\\"yolo26\\\\\\",\\\\\\"device\\\\\\":\\\\\\"GPU\\\\\\",\\\\\\"airport\\\\\\":\\\\\\"KATL\\\\\\",\\\\\\"source\\\\\\":\\\\\\"arcgis\\\\\\",\\\\\\"input_type\\\\\\":\\\\\\"4k\\\\\\",\\\\\\"input_framerate\\\\\\":\\\\\\"unlimited\\\\\\",\\\\\\"confidence\\\\\\":0.25,\\\\\\"rtsp_uri\\\\\\":\\\\\\"\\\\\\",\\\\\\"preview_mode\\\\\\":\\\\\\"split\\\\\\"}}\\"}}"'}
        self.assertEqual((await self.call("GET", f"/api/runs/{instance_id}/preview")).status, 200)
        response = await self.call("GET", f"/api/previews/{pipeline_id}/{run_id}/frame.jpg")
        self.assertEqual(await response.read(), b"preview-jpeg")
        (self.root / "images" / "escape.jpg").symlink_to(directory / "frame.jpg")
        self.assertEqual((await self.call("GET", "/api/images/escape.jpg")).status, 400)
        self.assertEqual((await self.call("GET", "/api/images/missing.jpg")).status, 404)
        self.assertEqual((await self.client.get("/api/runs")).status, 200)

    async def test_control_to_adapter_lifecycle_and_remote_image_proxy(self):
        import json
        control = TestClient(TestServer(create_app(str(self.server.make_url("")), workers=False)))
        await control.start_server()
        headers = {}
        try:
            response = await control.post("/api/pipelines", json={"config": {"preview_mode": "browser-overlay"}}, headers=headers)
            record = await response.json()
            path = "/api/pipelines/" + record["id"]
            self.assertEqual(record["state"], "QUEUED")
            controller = control.server.app["controller"]
            controller.ingest(json.dumps({"tags": {"pipeline_id": record["pipeline_id"], "run_id": record["run_id"]},
                "timestamp": 0, "image_id": "4K/KATL-test.jpg"}))
            response = await control.get(path + "/image", headers=headers)
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.read(), b"source-jpeg")
            response = await control.post(path + "/stop", headers=headers)
            self.assertEqual(response.status, 202)
            self.assertTrue(all(row["state"] == "ABORTED" for row in self.instances.values()))
        finally:
            await control.close()


class EntrypointTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_process_sse_shutdown_without_database(self):
        import asyncio
        import sys
        from aiohttp import ClientSession
        from aiohttp.test_utils import unused_port

        with tempfile.TemporaryDirectory() as directory:
            port = unused_port()
            environment = {**os.environ,
                "DETECTOR_URL": "http://127.0.0.1:1",
                "MQTT_ADDRESS": "tcp://127.0.0.1:" + os.environ.get("RUNWAY_TEST_MQTT_PORT", "1883"),
                "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(Path(__file__).parents[2] / "control_service" / "main.py"), "control", "--port", str(port),
                env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                async with asyncio.timeout(10):
                    while True:
                        line = await process.stdout.readline()
                        self.assertTrue(line, "Backend exited before startup")
                        if b"Running on" in line:
                            break
                async with ClientSession() as session:
                    base = f"http://127.0.0.1:{port}"
                    async with session.get(base + "/health") as response:
                        self.assertEqual(response.status, 200)
                    async with session.get(base + "/api/snapshot") as response:
                        self.assertEqual(response.status, 200)
                    headers = {}
                    async with session.post(base + "/api/pipelines", json={"config": {"name": "CLI smoke"}}, headers=headers) as response:
                        self.assertEqual(response.status, 503)
                    async with session.get(base + "/api/events", headers=headers) as response:
                        self.assertEqual(await response.content.readline(), b"event: snapshot\n")
            finally:
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    process.kill()
                    await process.wait()
            self.assertEqual(process.returncode, 0)


if __name__ == "__main__":
    unittest.main()