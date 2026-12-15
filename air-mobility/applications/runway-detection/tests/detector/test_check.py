# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Test offline prerequisite and artifact checks.

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("check_prereq", Path(__file__).parents[2] / "detector_scripts" / "check_prereq.py")
check_prereq = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_prereq)


class ArtifactCheckTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        redirect = redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_root_make_check_forwards_configured_artifact_directories(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(["make", "-n", "check", "MODEL_DIR=/tmp/runway-models",
                                "IMAGE_DIR=/tmp/runway-images"], cwd=root,
                               capture_output=True, text=True, check=True)
        self.assertIn('MODEL_DIR="/tmp/runway-models" IMAGE_DIR="/tmp/runway-images"', result.stdout)
        self.assertIn("detector_scripts/check_prereq.py", result.stdout)

    def test_readiness_summary_lists_required_failures_but_not_warnings(self):
        report = check_prereq.Report()
        report.result(False, "Model", "yolo26: missing model.xml, model.bin")
        report.result(False, "Preparation image", "not cached", required=False)
        report.summary()
        output = self.output.getvalue()
        summary = "Readiness: missing required items:"
        self.assertIn(f"{'-' * len(summary)}\n{summary}\n{'-' * len(summary)}", output)
        self.assertIn("  - Model: yolo26: missing model.xml, model.bin", output)
        self.assertNotIn("  - Preparation image", output)

    def test_missing_docker_is_reported_without_running_commands(self):
        with patch.object(check_prereq.shutil, "which", return_value=None), \
             patch.object(check_prereq, "run_command") as run:
            report = check_prereq.Report()
            self.assertFalse(check_prereq.check_docker(report, {}))
            self.assertTrue(report.failed)
        self.assertIn("Docker", self.output.getvalue())
        run.assert_not_called()

    def test_host_package_check_omits_hardware_dependent_packages(self):
        with patch.object(check_prereq, "installed_host_packages", return_value={"ca-certificates", "curl", "python3"}) as packages:
            report = check_prereq.Report()
            check_prereq.check_host_libraries(report)
        self.assertFalse(report.failed)
        self.assertNotIn("Host GPU/NPU package", self.output.getvalue())
        header = "Host prerequisites:"
        separator = "-" * len(header)
        self.assertIn(f"{separator}\n{header}\n{separator}", self.output.getvalue())
        packages.assert_called_once_with(("ca-certificates", "curl", "python3"))

    def test_remote_docker_is_not_contacted(self):
        version = subprocess.CompletedProcess([], 0, stdout="5.1.1\n", stderr="")
        with patch.object(check_prereq.shutil, "which", return_value="/usr/bin/docker"), \
             patch.object(check_prereq, "run_command", return_value=version) as run, \
             patch.object(check_prereq, "docker_command") as docker:
            report = check_prereq.Report()
            self.assertFalse(check_prereq.check_docker(report, {"DOCKER_HOST": "tcp://remote:2375"}))
            self.assertTrue(report.failed)
        self.assertEqual(run.call_count, 1)
        docker.assert_not_called()

    def test_remote_docker_context_takes_precedence_over_local_host(self):
        version = subprocess.CompletedProcess([], 0, stdout="5.1.1\n", stderr="")
        context = subprocess.CompletedProcess([], 0, stdout="ssh://remote\n", stderr="")
        with patch.object(check_prereq.shutil, "which", return_value="/usr/bin/docker"), \
             patch.object(check_prereq, "run_command", side_effect=[version, context]), \
             patch.object(check_prereq, "docker_command") as docker:
            report = check_prereq.Report()
            self.assertFalse(check_prereq.check_docker(report, {"DOCKER_HOST": "unix:///var/run/docker.sock", "DOCKER_CONTEXT": "remote"}))
            self.assertTrue(report.failed)
        docker.assert_not_called()

    def test_only_enabled_runtime_images_are_required(self):
        config = subprocess.CompletedProcess([], 0, stdout=json.dumps({"services": {
            "dlsps": {"image": "dlsps-image"}, "metrics-manager": {"image": "metrics-image"},
            "mosquitto": {"image": "mqtt-image"}, "pipeline-starter": {"image": "starter-image"}
        }}), stderr="")
        available = subprocess.CompletedProcess([], 0, stdout="[]", stderr="")
        with patch.object(check_prereq, "docker_command", side_effect=[config, available, available, available]) as docker:
            report = check_prereq.Report()
            self.assertEqual(check_prereq.check_docker_images(report, {"MQTT_HOST": "external", "METRICS_ENABLED": "false"}),
                             ("dlsps-image", True))
            self.assertFalse(report.failed)
        self.assertEqual(docker.call_count, 4)
        self.assertEqual(docker.call_args_list[1].args[1:], ("image", "inspect", "dlsps-image"))
        self.assertEqual(docker.call_args_list[2].args[1:], ("image", "inspect", "starter-image"))

    def test_preparation_libraries_use_read_only_networkless_container(self):
        output = json.dumps({"packages": {"torch": "1.0"}, "model_system": {"libgl1": "1.0"}, "tools": {
            "git": True, "git-lfs": True, "curl": True, "uv": True, "model export script": True,
            "ffmpeg": True, "ffprobe": True
        }, "media": {"intel-media-va-driver": True}})
        result = subprocess.CompletedProcess([], 0, stdout=output, stderr="")
        with patch.object(check_prereq, "docker_command", return_value=result) as docker, \
             redirect_stdout(io.StringIO()) as text:
            report = check_prereq.Report()
            check_prereq.check_preparation_libraries(report, {}, True)
        self.assertFalse(report.failed)
        model_header = "Model preparation libraries (make prereq):"
        model_separator = "-" * len(model_header)
        self.assertIn(f"{model_separator}\n{model_header}\n{model_separator}", text.getvalue())
        demo_header = "Demo preparation libraries (shared image; no separate installation):"
        demo_separator = "-" * len(demo_header)
        self.assertIn(f"{demo_separator}\n{demo_header}\n{demo_separator}", text.getvalue())
        args = docker.call_args.args[1:]
        self.assertIn("--pull=never", args)
        self.assertIn("--read-only", args)
        self.assertEqual(args[args.index("--network") + 1], "none")

    def test_missing_preparation_image_does_not_start_a_container(self):
        with patch.object(check_prereq, "docker_command") as docker:
            report = check_prereq.Report()
            check_prereq.check_preparation_libraries(report, {}, False)
        self.assertFalse(report.failed)
        self.assertIn("not checked: preparation image unavailable", self.output.getvalue())
        docker.assert_not_called()

    def test_openvino_device_discovery_is_offline_and_checks_selected_device(self):
        result = subprocess.CompletedProcess([], 0, stdout='["CPU"]\n', stderr="")
        with patch.object(check_prereq.Path, "glob", return_value=[]), \
             patch.object(check_prereq.Path, "is_char_device", return_value=False), \
             patch.object(check_prereq, "docker_command", return_value=result) as docker:
            report = check_prereq.Report()
            check_prereq.check_openvino_devices(report, {"DEVICE": "GPU"}, "dlsps-image")
        self.assertTrue(report.failed)
        args = docker.call_args.args[1:]
        self.assertIn("--pull=never", args)
        self.assertIn("--read-only", args)
        self.assertEqual(args[args.index("--network") + 1], "none")

    def test_openvino_device_probe_failure_is_not_reported_ready(self):
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="failure")
        with patch.object(check_prereq.Path, "glob", return_value=[]), \
             patch.object(check_prereq.Path, "is_char_device", return_value=False), \
             patch.object(check_prereq, "docker_command", return_value=result):
            report = check_prereq.Report()
            check_prereq.check_openvino_devices(report, {"DEVICE": "GPU"}, "dlsps-image")
        self.assertTrue(report.failed)

    def test_openvino_device_ordinal_must_match(self):
        result = subprocess.CompletedProcess([], 0, stdout='["CPU", "GPU.0"]\n', stderr="")
        with patch.object(check_prereq.Path, "glob", return_value=[]), \
             patch.object(check_prereq.Path, "is_char_device", return_value=False), \
             patch.object(check_prereq, "docker_command", return_value=result):
            for requested, failed in (("GPU", False), ("GPU.0", False), ("GPU.1", True)):
                with self.subTest(device=requested):
                    report = check_prereq.Report()
                    check_prereq.check_openvino_devices(report, {"DEVICE": requested}, "dlsps-image")
                    self.assertEqual(report.failed, failed)

    def test_selected_gpu_must_have_a_device_node(self):
        with patch.object(check_prereq.Path, "glob", return_value=[]), \
             patch.object(check_prereq.Path, "is_char_device", return_value=False):
            report = check_prereq.Report()
            check_prereq.check_devices(report, {"DEVICE": "GPU"})
            self.assertTrue(report.failed)
            report = check_prereq.Report()
            check_prereq.check_devices(report, {"DEVICE": "CPU"})
            self.assertFalse(report.failed)

    def test_os_requires_supported_ubuntu_on_x86(self):
        with patch.object(check_prereq.platform, "freedesktop_os_release", return_value={"ID": "ubuntu", "VERSION_ID": "26.04"}), \
             patch.object(check_prereq.platform, "system", return_value="Linux"), \
             patch.object(check_prereq.platform, "machine", return_value="x86_64"):
            report = check_prereq.Report()
            check_prereq.check_os(report)
            self.assertFalse(report.failed)
        with patch.object(check_prereq.platform, "freedesktop_os_release", return_value={"ID": "debian", "VERSION_ID": "13"}):
            report = check_prereq.Report()
            check_prereq.check_os(report)
            self.assertTrue(report.failed)

    def test_both_models_are_required_and_report_missing_consistently(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            model = root / "yolo26"
            model.mkdir()
            (model / "model.xml").write_text("model")
            report = check_prereq.Report()
            check_prereq.check_models(report, {"MODEL_DIR": str(root), "MODEL": "yolo26"})
            self.assertTrue(report.failed)
            self.assertIn("[MISSING] Model: yolo26: missing model.bin", self.output.getvalue())
            self.assertIn("[MISSING] Model: yolo11: missing model.xml, model.bin", self.output.getvalue())
            (model / "model.bin").write_bytes(b"model")
            report = check_prereq.Report()
            check_prereq.check_models(report, {"MODEL_DIR": str(root), "MODEL": "yolo26"})
            self.assertTrue(report.failed)
            other_model = root / "yolo11"
            other_model.mkdir()
            (other_model / "model.xml").write_text("model")
            (other_model / "model.bin").write_bytes(b"model")
            report = check_prereq.Report()
            check_prereq.check_models(report, {"MODEL_DIR": str(root), "MODEL": "yolo26"})
            self.assertFalse(report.failed)

    def test_demo_folders_are_checked_without_selecting_airport_or_reading_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            selection = root
            for name in ("original", "4K", "video"):
                (selection / name).mkdir(parents=True)
            env = {"IMAGE_DIR": str(root), "INPUT_TYPE": "4k", "AIRPORT": "KJFK", "SOURCE": "bingmaps"}
            for name in ("original", "4K", "video"):
                report = check_prereq.Report()
                check_prereq.check_images(report, env)
                self.assertTrue(report.failed)
                (selection / name / "sample").write_bytes(b"content")
            report = check_prereq.Report()
            check_prereq.check_images(report, env)
            self.assertFalse(report.failed)
            self.assertFalse((selection / "sequences").exists())

    def test_demo_files_are_checked_directly_under_the_image_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for folder in ("original", "4K", "video"):
                path = root / folder
                path.mkdir(parents=True)
                (path / "sample").write_bytes(b"content")
            report = check_prereq.Report()
            check_prereq.check_images(report, {"IMAGE_DIR": str(root)})
            self.assertFalse(report.failed)

    def test_missing_image_root_and_nested_directories_are_not_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "images"
            report = check_prereq.Report()
            check_prereq.check_images(report, {"IMAGE_DIR": str(root)})
            self.assertTrue(report.failed)
            self.assertIn("missing files in original, 4K, video", self.output.getvalue())
            self.assertNotIn("[Errno 2]", self.output.getvalue())
            for name in ("original", "4K", "video"):
                (root / "dataset" / name / "nested").mkdir(parents=True)
            report = check_prereq.Report()
            check_prereq.check_images(report, {"IMAGE_DIR": str(root)})
            self.assertTrue(report.failed)

    def test_rtsp_does_not_require_demo_images(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = check_prereq.Report()
            check_prereq.check_images(report, {"IMAGE_DIR": temporary, "INPUT_TYPE": "rtsp"})
            self.assertFalse(report.failed)


if __name__ == "__main__":
    unittest.main()