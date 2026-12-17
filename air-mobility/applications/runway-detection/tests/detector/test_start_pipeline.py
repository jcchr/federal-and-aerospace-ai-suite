# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Test pipeline inputs, MQTT configuration, and DLSPS lifecycle handling.

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener


SPEC = importlib.util.spec_from_file_location(
    "start_pipeline", Path(__file__).parents[2] / "detector_runtime" / "start_pipeline.py")
start_pipeline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(start_pipeline)

METADATA_SPEC = importlib.util.spec_from_file_location(
    "image_metadata", Path(__file__).parents[2] / "detector_runtime" / "image_metadata.py")
image_metadata = importlib.util.module_from_spec(METADATA_SPEC)
METADATA_SPEC.loader.exec_module(image_metadata)

LATENCY_SPEC = importlib.util.spec_from_file_location(
    "latency", Path(__file__).parents[2] / "detector_runtime" / "latency.py")
latency = importlib.util.module_from_spec(LATENCY_SPEC)
LATENCY_SPEC.loader.exec_module(latency)


class LatencyTests(unittest.TestCase):
    def test_marker_is_attached_and_result_contains_elapsed_milliseconds(self):
        class Frame:
            def __init__(self):
                self.content = ['{"timestamp": 0}']

            def messages(self):
                return list(self.content)

            def remove_message(self, message):
                self.content.remove(message)

            def add_message(self, message):
                self.content.append(message)

        frame = Frame()
        with patch.object(latency.time, "monotonic_ns", side_effect=[1_000_000_000, 1_042_000_000]):
            self.assertTrue(latency.LatencyStart().process(frame))
            self.assertTrue(latency.LatencyFinish().process(frame))
        self.assertEqual(json.loads(frame.content[0]), {"timestamp": 0, "latency_ms": 42.0})

    @unittest.skipUnless(os.environ.get("RUN_DLSPS_LATENCY_TEST") == "1",
                         "Run in the pinned DLSPS image with a mounted YOLO11 model")
    def test_latency_survives_real_inference_without_creating_detections(self):
        import gc
        gi = importlib.import_module("gi")
        gi.require_version("Gst", "1.0")
        Gst = importlib.import_module("gi.repository.Gst")
        VideoFrame = importlib.import_module("gstgva").VideoFrame
        Gst.init(None)
        module = start_pipeline.quoted(str(Path(__file__).parents[2] / "detector_runtime" / "latency.py"))
        model = start_pipeline.quoted(os.environ.get("RUNWAY_LATENCY_TEST_MODEL", "/models/yolo11/model.xml"))
        description = ("videotestsrc num-buffers=3 pattern=black ! "
                       "video/x-raw,format=BGR,width=640,height=360,framerate=10/1 ! "
                       f"gvapython module={module} class=LatencyStart function=process ! "
                       f"gvadetect model={model} device=CPU nireq=0 threshold=1 ! queue ! "
                       "gvametaconvert add-empty-results=true ! "
                       f"gvapython module={module} class=LatencyFinish function=process ! "
                       "identity name=observed ! fakesink sync=false")
        pipeline = Gst.parse_launch(description)
        received = []

        def observe(pad, info):
            frame = VideoFrame(info.get_buffer(), caps=pad.get_current_caps())
            received.extend(json.loads(message) for message in frame.messages())
            return Gst.PadProbeReturn.OK

        pipeline.get_by_name("observed").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, observe)
        try:
            pipeline.set_state(Gst.State.PLAYING)
            message = pipeline.get_bus().timed_pop_filtered(30 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
            self.assertIsNotNone(message, "GStreamer pipeline timed out")
            if message.type == Gst.MessageType.ERROR:
                self.fail(str(message.parse_error()))
        finally:
            pipeline.set_state(Gst.State.NULL)
            pipeline = None
            gc.collect()
        self.assertEqual(len(received), 3)
        self.assertEqual([item["timestamp"] for item in received], [0, 100_000_000, 200_000_000])
        for item in received:
            self.assertGreaterEqual(item["latency_ms"], 0)
            self.assertNotIn(latency.MARKER, item)
            self.assertFalse(item.get("objects"))


class ImageMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        selection = Path(self.temporary.name)
        self.manifest = selection / "manifest.json"
        self.names = ["KATL-first.jpg", "KATL-second.jpg", "KATL-third.jpg"]
        self.manifest.write_text(json.dumps({"images": self.names}))

    def result(self, processor, payload):
        class Frame:
            def __init__(self):
                self.content = [json.dumps(payload)]

            def messages(self):
                return list(self.content)

            def remove_message(self, message):
                self.content.remove(message)

            def add_message(self, message):
                self.content.append(message)

        frame = Frame()
        self.assertTrue(processor.process(frame))
        self.assertEqual(len(frame.content), 1)
        return json.loads(frame.content[0])

    def test_image_identity_survives_missing_results_loops_and_restart(self):
        for input_type, folder in (("original", "original"), ("4k", "4K")):
            processor = image_metadata.ImageMetadata(self.manifest, input_type, "2/1")
            for sequence in (0, 2, 3, 7, 0):
                with self.subTest(input_type=input_type, sequence=sequence):
                    payload = {"timestamp": sequence * 500_000_000, "objects": [{"x": 12}]}
                    result = self.result(processor, payload)
                    self.assertEqual(result["image_id"],
                                     f"{folder}/{self.names[sequence % 3]}")
                    self.assertEqual(result["objects"], payload["objects"])

    def test_fractional_rate_and_empty_detections(self):
        processor = image_metadata.ImageMetadata(self.manifest, "4k", "30000/1001")
        for sequence in (0, 1, 2, 100_001):
            result = self.result(processor, {"timestamp": sequence * (1_000_000_000 * 1001 // 30000)})
            self.assertEqual(result["image_id"], f"4K/{self.names[sequence % 3]}")
            self.assertNotIn("objects", result)

    def test_invalid_source_timing_is_rejected(self):
        processor = image_metadata.ImageMetadata(self.manifest)
        for timestamp in (None, -1, True, 0.5, 3281467):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                self.result(processor, {"timestamp": timestamp})

    def test_manifest_paths_and_invalid_configuration_are_rejected(self):
        for names in ([], ["../escape.jpg"], ["/absolute.jpg"], [".."], ["bad\\name.jpg"], [None]):
            self.manifest.write_text(json.dumps({"images": names}))
            with self.subTest(names=names), self.assertRaises(ValueError):
                image_metadata.ImageMetadata(self.manifest)
        self.manifest.write_text(json.dumps({"images": self.names}))
        for settings in ({"input_type": "video"}, {"framerate": "0/1"}, {"framerate": "-1/1"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                image_metadata.ImageMetadata(self.manifest, **settings)


class PipelineInputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.selection = self.root
        (self.selection / "original").mkdir()
        (self.selection / "4K").mkdir()
        (self.selection / "video").mkdir()
        self.names = ["KATL-runway_000_ArcGIS.jpg", "KATL-runway_001_ArcGIS.jpg"]
        for name in self.names:
            (self.selection / "original" / name).write_bytes(b"original")
            (self.selection / "4K" / (Path(name).stem + ".jpg")).write_bytes(b"4k")
        (self.selection / "video" / "runway.mp4").write_bytes(b"video")
        (self.selection / "manifest.json").write_text(json.dumps({"images": self.names}))

    def tearDown(self):
        self.temporary.cleanup()

    def test_default_input_is_a_looping_4k_image_sequence(self):
        pipeline = start_pipeline.build_pipeline({}, self.root)
        self.assertIn("/sequences/4k/%06d.jpg", pipeline)
        self.assertIn("multifilesrc", pipeline)
        self.assertIn("loop=true", pipeline)
        self.assertIn("identity sync=false", pipeline)
        self.assertIn("fakesink sync=false", pipeline)
        self.assertIn('source="runway-detector-4k"', pipeline)
        self.assertIn('model-instance-id="runway-detector-4k"', pipeline)
        self.assertIn("device=CPU", pipeline)

    def test_usb_input_does_not_require_a_dataset(self):
        pipeline = start_pipeline.build_pipeline({"INPUT_TYPE": "usb"}, self.root / "missing")
        self.assertIn("v4l2src device=/dev/video0 ! image/jpeg,width=640,height=480,framerate=30/1 ! jpegdec ! videoconvert", pipeline)
        self.assertIn("queue leaky=downstream max-size-buffers=1", pipeline)
        self.assertIn('source="runway-detector-usb"', pipeline)
        self.assertNotIn("image_metadata.py", pipeline)

        managed = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": "none"}
        ffmpeg = start_pipeline.build_pipeline({"INPUT_TYPE": "usb", "USB_BACKEND": "ffmpeg"}, self.root, managed)
        self.assertIn(f"http://camera-capture:8000/stream/{managed['run_id']}", ffmpeg)
        self.assertIn("timeout=15 retries=0", ffmpeg)
        self.assertIn("matroskademux ! jpegdec", ffmpeg)
        with self.assertRaises(ValueError):
            start_pipeline.build_pipeline({"INPUT_TYPE": "usb", "USB_BACKEND": "ffmpeg"}, self.root)

        selected = start_pipeline.build_pipeline({"INPUT_TYPE": "usb", "USB_DEVICE": "/dev/video2"}, self.root)
        self.assertIn("v4l2src device=/dev/video2", selected)

        raw = start_pipeline.build_pipeline({"INPUT_TYPE": "usb", "USB_FORMAT": "raw",
                             "USB_RESOLUTION": "1280x720", "USB_FRAMERATE": "15/1"}, self.root)
        self.assertIn("video/x-raw,width=1280,height=720,framerate=15/1 ! videoconvert", raw)
        for settings in ({"USB_DEVICE": "/dev/video0 ! fakesink"}, {"USB_DEVICE": "/dev/null"},
                 {"USB_FORMAT": "mjpeg ! fakesink"}, {"USB_RESOLUTION": "640x480 ! fakesink"},
                 {"USB_FRAMERATE": "0/1"}, {"USB_FRAMERATE": "241/1"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                start_pipeline.build_pipeline({"INPUT_TYPE": "usb", **settings}, self.root)

    def test_model_instance_id_is_unique_per_managed_run(self):
        first = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": "none"}
        second = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": "none"}
        first_pipeline = start_pipeline.build_pipeline({}, self.root, first)
        second_pipeline = start_pipeline.build_pipeline({}, self.root, second)
        first_id = f"runway-control:{first['pipeline_id']}:{first['run_id']}"
        second_id = f"runway-control:{second['pipeline_id']}:{second['run_id']}"
        self.assertIn(f'model-instance-id="{first_id}"', first_pipeline)
        self.assertIn(f'model-instance-id="{second_id}"', second_pipeline)
        self.assertNotEqual(first_id, second_id)

    def test_latency_surrounds_inference_and_metadata_conversion(self):
        managed = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": "none"}
        for config in (None, managed):
            with self.subTest(managed=config is not None):
                pipeline = start_pipeline.build_pipeline({}, self.root, config)
                self.assertLess(pipeline.index("class=LatencyStart"), pipeline.index("gvadetect"))
                self.assertLess(pipeline.index("gvametaconvert"), pipeline.index("class=LatencyFinish"))
                self.assertLess(pipeline.index("class=LatencyFinish"), pipeline.index("gvametapublish"))

    def test_device_selects_the_requested_pipeline_target(self):
        standalone = start_pipeline.build_pipeline({"DEVICE": "GPU"}, self.root)
        self.assertIn("device=GPU", standalone)
        npu_pipeline = start_pipeline.build_pipeline({"DEVICE": "NPU"}, self.root)
        self.assertIn("device=NPU", npu_pipeline)

    def test_image_metadata_runs_after_conversion_and_before_publication(self):
        for input_type in ("original", "4k"):
            with self.subTest(input_type=input_type):
                pipeline = start_pipeline.build_pipeline({"INPUT_TYPE": input_type}, self.root)
                self.assertIn("do-timestamp=false", pipeline)
                self.assertIn("/manifest.json", pipeline)
                self.assertNotIn("KATL_arcgis/manifest.json", pipeline)
                self.assertIn("/runtime/image_metadata.py", pipeline)
                self.assertIn("class=ImageMetadata function=process kwarg=", pipeline)
                self.assertLess(pipeline.index("gvametaconvert"), pipeline.index("class=ImageMetadata"))
                self.assertLess(pipeline.index("class=ImageMetadata"), pipeline.index("gvametapublish"))

    def test_split_preview_converts_before_watermark(self):
        managed = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": "split"}
        pipeline = start_pipeline.build_pipeline({"INPUT_FRAMERATE": "2/1"}, self.root, managed)
        split = pipeline.index("preview. ! queue leaky=downstream")
        conversion = pipeline.index("video/x-raw,format=BGR", split)
        watermark = pipeline.index("! gvawatermark", split)
        self.assertLess(conversion, watermark)
        self.assertIn("preview. ! queue leaky=downstream", pipeline)

    def test_preview_writer_limits_output_to_twenty_frames_per_second(self):
        spec = importlib.util.spec_from_file_location(
            "preview_writer", Path(__file__).parents[2] / "detector_runtime" / "preview.py")
        preview = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preview)
        cv2 = MagicMock()
        encoded = MagicMock()
        encoded.tobytes.return_value = b"jpeg"
        cv2.imencode.return_value = (True, encoded)
        frame = MagicMock()
        frame.data.return_value.__enter__.return_value.shape = (360, 640, 3)
        with patch.object(preview.importlib, "import_module", return_value=cv2):
            writer = preview.PreviewWriter(self.root / "previews", str(uuid4()), str(uuid4()))
        with patch.object(preview.time, "monotonic", side_effect=[0, 0.049, 0.05, 0.099, 0.101]):
            for expected in (1, 1, 2, 2, 3):
                self.assertTrue(writer.process(frame))
                self.assertEqual(writer.sequence, expected)
        self.assertEqual(cv2.imencode.call_count, 3)

    def test_live_and_video_inputs_do_not_claim_image_identity(self):
        for settings in ({"INPUT_TYPE": "video"},
                         {"INPUT_TYPE": "rtsp", "RTSP_URI": "rtsp://camera/stream"}):
            with self.subTest(settings=settings):
                pipeline = start_pipeline.build_pipeline(settings, self.root)
                self.assertNotIn("image_metadata.py", pipeline)

    @unittest.skipUnless(os.environ.get("RUN_DLSPS_METADATA_TEST") == "1",
                         "Run in the pinned DLSPS image with RUN_DLSPS_METADATA_TEST=1")
    def test_managed_modes_run_and_split_writes_bounded_jpegs(self):
        gi = importlib.import_module("gi")
        gi.require_version("Gst", "1.0")
        Gst = importlib.import_module("gi.repository.Gst")
        VideoFrame = importlib.import_module("gstgva").VideoFrame
        Gst.init(None)
        for mode in ("none", "browser-overlay", "split"):
            with self.subTest(mode=mode):
                managed = {"pipeline_id": str(uuid4()), "run_id": str(uuid4()), "preview_mode": mode}
                with patch.object(start_pipeline, "DLSPS_IMAGES", self.root):
                    description = start_pipeline.build_pipeline({"INPUT_FRAMERATE": "8/1"}, self.root, managed)
                tail = description.split(" ! queue ! gvametaconvert", 1)[1]
                metadata, preview = tail.split(" ! fakesink sync=false", 1)
                metadata = metadata.split(" ! gvametapublish", 1)[0]
                description = ("videotestsrc num-buffers=12 ! "
                    "video/x-raw,format=BGR,width=640,height=360,framerate=8/1 ! identity sync=true" +
                    (" ! tee name=preview preview." if mode == "split" else "") +
                    " ! queue ! gvametaconvert" + metadata +
                    " ! identity name=observed ! fakesink sync=false" + preview)
                original = {"root": "/preview", "pipeline_id": managed["pipeline_id"], "run_id": managed["run_id"]}
                replacement = {**original, "root": str(self.root / "previews")}
                description = description.replace(start_pipeline.quoted(json.dumps(original)),
                                                  start_pipeline.quoted(json.dumps(replacement)))
                pipeline = Gst.parse_launch(description)
                received = []

                def observe(pad, info):
                    frame = VideoFrame(info.get_buffer(), caps=pad.get_current_caps())
                    received.extend(json.loads(message) for message in frame.messages())
                    return Gst.PadProbeReturn.OK

                pipeline.get_by_name("observed").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, observe)
                try:
                    pipeline.set_state(Gst.State.PLAYING)
                    message = pipeline.get_bus().timed_pop_filtered(
                        20 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
                    self.assertIsNotNone(message)
                    if message.type == Gst.MessageType.ERROR:
                        self.fail(str(message.parse_error()))
                finally:
                    pipeline.set_state(Gst.State.NULL)
                self.assertEqual(len(received), 12)
                self.assertEqual(received[0]["tags"], {key: managed[key] for key in ("pipeline_id", "run_id")})
                directory = self.root / "previews" / managed["pipeline_id"] / managed["run_id"]
                if mode == "split":
                    self.assertTrue((directory / "latest.json").is_file())
                    files = list(directory.glob("*.jpg"))
                    self.assertTrue(1 <= len(files) <= 12)
                    cv2 = importlib.import_module("cv2")
                    self.assertIsNotNone(cv2.imread(str(files[0])))
                    spec = importlib.util.spec_from_file_location(
                        "preview_writer", Path(__file__).parents[2] / "detector_runtime" / "preview.py")
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    writer = module.PreviewWriter(self.root / "previews", managed["pipeline_id"], managed["run_id"])
                    fixture_pixels = cv2.imread(str(files[0]))

                    class Frame:
                        def data(self):
                            from contextlib import nullcontext
                            return nullcontext(fixture_pixels)

                    for index in range(25):
                        writer.last = float("-inf")
                        writer.process(Frame())
                    self.assertLessEqual(len(list(directory.glob("*.jpg"))), 20)
                    restarted = module.PreviewWriter(self.root / "previews", managed["pipeline_id"], str(uuid4()))
                    pixels = cv2.imread(str(sorted(directory.glob("*.jpg"))[-1]))

                    class RestartFrame:
                        def data(self):
                            from contextlib import nullcontext
                            return nullcontext(pixels)

                    restarted.process(RestartFrame())
                    self.assertFalse(directory.exists())
                else:
                    self.assertFalse(directory.exists())

    @unittest.skipUnless(os.environ.get("RUN_DLSPS_METADATA_TEST") == "1",
                         "Run in the pinned DLSPS image with RUN_DLSPS_METADATA_TEST=1")
    def test_decoded_pixels_match_image_ids_across_loops_and_restart(self):
        gi = importlib.import_module("gi")
        gi.require_version("Gst", "1.0")
        Gst = importlib.import_module("gi.repository.Gst")
        VideoFrame = importlib.import_module("gstgva").VideoFrame

        Gst.init(None)

        def execute(description, observe=None):
            pipeline = Gst.parse_launch(description)
            if observe is not None:
                pipeline.get_by_name("observed").get_static_pad("src").add_probe(
                    Gst.PadProbeType.BUFFER, observe)
            try:
                pipeline.set_state(Gst.State.PLAYING)
                message = pipeline.get_bus().timed_pop_filtered(
                    20 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
                self.assertIsNotNone(message, "GStreamer pipeline timed out")
                if message.type == Gst.MessageType.ERROR:
                    self.fail(str(message.parse_error()))
            finally:
                pipeline.set_state(Gst.State.NULL)

        for index, color in enumerate(("red", "blue")):
            for folder in ("original", "4K"):
                destination = self.selection / folder / self.names[index]
                execute(f"videotestsrc num-buffers=1 pattern={color} ! "
                        "video/x-raw,width=64,height=36 ! jpegenc ! "
                        f"filesink location={start_pipeline.quoted(str(destination))}")

        for input_type in ("original", "4k"):
            for rate in ("unlimited", "2/1", "30000/1001"):
                for restart in range(2):
                    with self.subTest(input_type=input_type, rate=rate, restart=restart):
                        received = []
                        errors = []

                        def observe(pad, info):
                            try:
                                frame = VideoFrame(info.get_buffer(), caps=pad.get_current_caps())
                                with frame.data() as pixels:
                                    index = 0 if int(pixels[0, 0, 2]) > int(pixels[0, 0, 0]) else 1
                                payloads = [json.loads(message) for message in frame.messages()]
                                self.assertEqual(len(payloads), 1)
                                folder = "original" if input_type == "original" else "4K"
                                self.assertEqual(payloads[0]["image_id"],
                                                 f"{folder}/{self.names[index]}")
                                received.append(payloads[0])
                            except Exception as error:
                                errors.append(error)
                            return Gst.PadProbeReturn.OK

                        with patch.object(start_pipeline, "DLSPS_IMAGES", self.root):
                            pipeline = start_pipeline.build_pipeline({
                                "INPUT_TYPE": input_type, "INPUT_FRAMERATE": rate,
                            }, self.root)
                        source = pipeline.split(" ! timecodestamper", 1)[0]
                        source = source.replace("multifilesrc ", "multifilesrc num-buffers=8 ", 1)
                        metadata = " ! queue ! gvametaconvert" + pipeline.split(
                            " ! queue ! gvametaconvert", 1)[1].split(" ! gvametapublish", 1)[0]
                        execute(source + " ! video/x-raw,format=BGR" + metadata +
                                " ! identity name=observed ! fakesink sync=false", observe)
                        self.assertEqual(errors, [])
                        self.assertEqual(len(received), 8)

    def test_starter_submits_once_and_exits(self):
        with patch.dict(start_pipeline.os.environ, {"IMAGE_ROOT": str(self.root)}, clear=True), \
             patch.object(start_pipeline, "find_existing", return_value=None), \
             patch.object(start_pipeline, "request", return_value={"instance_id": "new"}) as request:
            start_pipeline.main()
        request.assert_called_once()
        self.assertEqual(request.call_args.args[2], "/pipelines")
        self.assertIn("loop=true", request.call_args.args[3]["pipeline"])

    def test_starter_reuses_existing_pipeline_and_exits(self):
        with patch.dict(start_pipeline.os.environ, {"IMAGE_ROOT": str(self.root)}, clear=True), \
             patch.object(start_pipeline, "find_existing", return_value="existing"), \
             patch.object(start_pipeline, "request") as request:
            start_pipeline.main()
        request.assert_not_called()

    def test_starter_reports_submission_errors(self):
        failures = ((URLError("offline"), "DLSPS unavailable"),
                    (HTTPError("http://dlsps/pipelines", 503, "unavailable", {}, None), "HTTP 503"))
        for error, message in failures:
            with self.subTest(message=message), \
                 patch.dict(start_pipeline.os.environ, {"IMAGE_ROOT": str(self.root)}, clear=True), \
                 patch.object(start_pipeline, "find_existing", return_value=None), \
                 patch.object(start_pipeline, "request", side_effect=error), \
                 self.assertRaisesRegex(RuntimeError, message):
                start_pipeline.main()

    def test_original_and_4k_use_relative_sequential_links(self):
        for input_type, expected_dir in (("original", "original"), ("4k", "4K")):
            with self.subTest(input_type=input_type):
                pipeline = start_pipeline.build_pipeline({"INPUT_TYPE": input_type, "INPUT_FRAMERATE": "2/1"}, self.root)
                sequence = self.selection / "sequences" / input_type
                self.assertIn(f"/home/pipeline-server/resources/images/runway/sequences/{input_type}/%06d.jpg", pipeline)
                self.assertIn("framerate=2/1", pipeline)
                self.assertIn("identity sync=true", pipeline)
                for index, name in enumerate(self.names):
                    link = sequence / f"{index:06d}.jpg"
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(link.resolve(), (self.selection / expected_dir / (name if expected_dir == "original" else Path(name).stem + ".jpg")).resolve())
                    self.assertFalse(link.readlink().is_absolute())

    def test_video_uses_local_mp4_uri(self):
        pipeline = start_pipeline.build_pipeline({"INPUT_TYPE": "video", "INPUT_FRAMERATE": "1/1"}, self.root)
        self.assertIn("uridecodebin uri=", pipeline)
        self.assertIn("file:///home/pipeline-server/resources/images/runway/video/runway.mp4", pipeline)
        self.assertIn("identity sync=true", pipeline)
        self.assertNotIn("multifilesrc", pipeline)

    def test_rtsp_uses_live_uri_without_demo_artifacts(self):
        pipeline = start_pipeline.build_pipeline({
            "INPUT_TYPE": "rtsp", "RTSP_URI": "rtsp://camera.example:8554/runway?profile=main",
            "AIRPORT": "ignored", "SOURCE": "ignored", "INPUT_FRAMERATE": "ignored", "DEVICE": "GPU",
        }, self.root / "missing-images")
        self.assertIn('uridecodebin uri="rtsp://camera.example:8554/runway?profile=main" '
                  '! queue leaky=downstream max-size-buffers=1 max-size-bytes=0 max-size-time=0 '
                  '! videoconvert', pipeline)
        self.assertIn("device=GPU", pipeline)
        self.assertIn('source="runway-detector-rtsp"', pipeline)
        self.assertIn('topic="runway/detections"', pipeline)
        self.assertIn("timestamp-utc=true", pipeline)
        self.assertNotIn("multifilesrc", pipeline)
        self.assertIn('uri="rtsps://camera.example/stream"', start_pipeline.build_pipeline({
            "INPUT_TYPE": "rtsp", "RTSP_URI": "rtsps://camera.example/stream"
        }, self.root / "missing-images"))

    @unittest.skipUnless(os.environ.get("RUN_DLSPS_RTSP_QUEUE_TEST") == "1",
                         "Run in the pinned DLSPS image with RUN_DLSPS_RTSP_QUEUE_TEST=1")
    def test_rtsp_queue_drops_old_frames_when_processing_is_slow(self):
        import gc
        import time
        gi = importlib.import_module("gi")
        gi.require_version("Gst", "1.0")
        Gst = importlib.import_module("gi.repository.Gst")
        Gst.init([])
        source = start_pipeline.rtsp_input("rtsp://camera.example/stream")
        queue = source.split(" ! ", 1)[1]
        pipeline = Gst.parse_launch("videotestsrc is-live=true num-buffers=60 ! "
            "video/x-raw,framerate=30/1,width=320,height=240 ! " + queue +
            " ! identity name=slow sleep-time=100000 ! fakesink sync=false")
        count = []
        pipeline.get_by_name("slow").get_static_pad("src").add_probe(
            Gst.PadProbeType.BUFFER, lambda pad, info: count.append(1) or Gst.PadProbeReturn.OK)
        started = time.monotonic()
        try:
            pipeline.set_state(Gst.State.PLAYING)
            message = pipeline.get_bus().timed_pop_filtered(10 * Gst.SECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS)
            self.assertIsNotNone(message, "GStreamer pipeline timed out")
            if message.type == Gst.MessageType.ERROR:
                self.fail(str(message.parse_error()))
            self.assertLess(len(count), 50)
            self.assertGreater(len(count), 1)
            self.assertLess(time.monotonic() - started, 5)
        finally:
            pipeline.set_state(Gst.State.NULL)
            pipeline = None
            gc.collect()

    def test_rtsp_rejects_missing_invalid_and_credentialed_uris(self):
        for uri in ("", "http://camera/stream", "rtsp:///stream", "rtsp://user:password@camera/stream",
                    "rtsp://camera:invalid/stream", "rtsp://camera:0/stream", "rtsp://camera/stream#fragment",
                    "rtsp://camera/space here", "rtsp://camera/stream\nnext"):
            with self.subTest(uri=uri), self.assertRaisesRegex(ValueError, "RTSP_URI"):
                start_pipeline.build_pipeline({"INPUT_TYPE": "rtsp", "RTSP_URI": uri}, self.root / "missing-images")

    def test_rtsp_submission_enables_bounded_retries(self):
        body = start_pipeline.submission_body("pipeline", "rtsp")
        self.assertEqual(body["pipeline"], "pipeline")
        self.assertFalse(body["validate_pipeline"])
        self.assertEqual(body["restart_config"], {"enabled": True, "max_attempts": 5, "backoff_seconds": 10})
        video = start_pipeline.submission_body("pipeline", "video")
        self.assertTrue(video["validate_pipeline"])
        self.assertNotIn("restart_config", video)
        external = start_pipeline.submission_body("pipeline", "4k", False)
        self.assertFalse(external["validate_pipeline"])
        self.assertNotIn("restart_config", external)

    def test_legacy_mqtt_config_is_rejected(self):
        for settings in ({"MQTT_CONFIG_FILE": "/tmp/mqtt.json"},
                         {"MQTT_CONFIG_FILE": "/tmp/mqtt.json", "MQTT_HOST": "broker"}):
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, "MQTT_CONFIG_FILE.*no longer supported"):
                start_pipeline.build_pipeline(settings, self.root)

    def test_external_mqtt_connects_directly_without_credentials(self):
        pipeline = start_pipeline.build_pipeline({
            "MQTT_HOST": "broker.example:1884",
            "MQTT_TOPIC": "test/runway"
        }, self.root)
        self.assertIn('address="tcp://broker.example:1884"', pipeline)
        self.assertNotIn("username=", pipeline)
        self.assertNotIn("password=", pipeline)
        self.assertIn('topic="test/runway"', pipeline)
        self.assertEqual(start_pipeline.mqtt_settings({}), "tcp://mosquitto:1883")
        self.assertEqual(start_pipeline.mqtt_settings({"MQTT_HOST": "broker.example"}), "tcp://broker.example:1883")
        self.assertEqual(start_pipeline.mqtt_settings({"MQTT_HOST": "tcp://broker.example:2883"}), "tcp://broker.example:2883")
        self.assertEqual(start_pipeline.mqtt_settings({"MQTT_HOST": "tcp://[::1]"}), "tcp://[::1]:1883")
        tls_pipeline = start_pipeline.build_pipeline({"MQTT_HOST": "ssl://broker.example"}, self.root)
        self.assertIn('address="ssl://broker.example:8883"', tls_pipeline)
        self.assertIn('mqtt-config="/home/pipeline-server/resources/config/mqtt-tls.json"', tls_pipeline)
        self.assertNotIn("username=", tls_pipeline)
        self.assertNotIn("password=", tls_pipeline)

    def test_invalid_external_mqtt_settings_are_rejected(self):
        for settings in ({"MQTT_USERNAME": "user"}, {"MQTT_PASSWORD_FILE": "/tmp/password"}, {"MQTT_HOST": "  "},
                         {"MQTT_HOST": "http://broker:8883"},
                         {"MQTT_HOST": "tcp://user:pass@broker:1883"}, {"MQTT_HOST": "broker", "MQTT_TOPIC": "topic/#"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                start_pipeline.mqtt_settings(settings)

    def test_unlimited_mode_disables_clock_sync(self):
        for input_type in ("original", "4k", "video"):
            with self.subTest(input_type=input_type):
                pipeline = start_pipeline.build_pipeline({
                    "INPUT_TYPE": input_type, "INPUT_FRAMERATE": "unlimited"
                }, self.root)
                self.assertIn("identity sync=false", pipeline)
                if input_type != "video":
                    self.assertIn("caps=\"image/jpeg,framerate=1/1\"", pipeline)
        with self.assertRaisesRegex(ValueError, "INPUT_FRAMERATE"):
            start_pipeline.build_pipeline({"INPUT_FRAMERATE": "0/1"}, self.root)

    def test_existing_pipeline_reuses_match_and_removes_stale_runway_pipeline(self):
        calls = []

        class FakeOpener:
            def open(self, request, timeout):
                calls.append((request.full_url, request.get_method()))
                if request.full_url.endswith("/pipelines/status"):
                    return _Response([{"id": "old", "state": "RUNNING"},
                                      {"id": "same", "state": "RUNNING"}])
                if request.full_url.endswith("/pipelines/old"):
                    return _Response({"launch_command": '...source="runway-detector-original"...'})
                return _Response({"launch_command": "matching"})

        result = start_pipeline.find_existing(FakeOpener(), "http://dlsps:8080", "matching")
        self.assertEqual(result, "same")
        self.assertIn(("http://dlsps:8080/pipelines/old", "DELETE"), calls)

    def test_pipeline_uses_requested_model_device_topic_and_timestamps(self):
        pipeline = start_pipeline.build_pipeline({
            "INPUT_TYPE": "video", "MODEL": "yolo26", "DEVICE": "GPU", "MQTT_TOPIC": "test/runway"
        }, self.root)
        self.assertIn("device=GPU", pipeline)
        self.assertIn("model-proc=", pipeline)
        self.assertIn("timestamp-utc=true", pipeline)
        self.assertIn('topic="test/runway"', pipeline)
        with self.assertRaisesRegex(ValueError, "INPUT_TYPE"):
            start_pipeline.build_pipeline({"INPUT_TYPE": "avi"}, self.root)


class _Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.value).encode()

    def __iter__(self):
        return iter(self.value)

    def __getitem__(self, key):
        return self.value[key]

    def __getattr__(self, name):
        return getattr(self.value, name)

if __name__ == "__main__":
    unittest.main()