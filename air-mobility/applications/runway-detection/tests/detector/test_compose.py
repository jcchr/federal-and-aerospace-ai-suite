# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Test Compose configuration, overlays, and launcher commands.

import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("docker"), "Docker Compose is required")
class ComposeTests(unittest.TestCase):
    def test_detector_network_is_shared_and_supports_custom_name(self):
        command = ["docker", "compose", "--project-directory", str(ROOT), "--env-file", os.devnull,
                   "-f", str(ROOT / "compose/detector.yaml"), "config", "--format", "json"]
        environment = {**os.environ, "DETECTOR_NETWORK": "custom-detector-network"}
        result = subprocess.run(command, env=environment, check=True, capture_output=True, text=True)
        network = json.loads(result.stdout)["networks"]["default"]
        self.assertEqual(network["name"], "custom-detector-network")
        self.assertTrue(network["external"])

    def config(self, *files, overrides=None):
        """Resolve Compose files without starting services and return their configuration."""
        command = ["docker", "compose", "--project-directory", ".", "--env-file", os.devnull]
        for file in files:
            command.extend(["-f", str(Path("compose") / file)])
        settings = {"DEVICE", "GST_TRACERS", "GST_DEBUG", "NO_PROXY", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                "http_proxy", "https_proxy", "DLSPS_PORT", "MODEL_DIR", "IMAGE_DIR",
                    "METRICS_MANAGER_HOSTNAME", "METRICS_API_PORT", "METRICS_PROMETHEUS_PORT", "MQTT_PORT",
                    "AIRPORT", "SOURCE", "INPUT_TYPE", "INPUT_FRAMERATE", "RTSP_URI", "MODEL", "CONFIDENCE",
                    "MQTT_TOPIC", "MQTT_HOST", "METRICS_WSL_LD_LIBRARY_PATH",
                    "DETECTOR_BIND", "DETECTOR_CONTROL_PORT", "MQTT_PUBLISH_ADDRESS"}
        env = {name: value for name, value in os.environ.items()
               if name not in settings and not name.startswith("COMPOSE_")}
        env.update(GPU_GID="123", NPU_GID="456", WSL_LD_LIBRARY_PATH="/usr/lib/wsl/lib:/existing",
                   HOST_UID="1000", HOST_GID="1000")
        if overrides:
            env.update(overrides)
        result = subprocess.run(command + ["config", "--format", "json"], cwd=ROOT, env=env,
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)["services"]

    def test_base_services_are_pinned_offline_and_expose_ports(self):
        services = self.config("detector.yaml")
        self.assertEqual(services["dlsps"]["entrypoint"], ["/bin/bash", "-c"])
        self.assertIn("unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy", services["dlsps"]["command"][0])
        self.assertIn("exec ./run.sh", services["dlsps"]["command"][0])
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            self.assertNotIn(name, services["dlsps"]["environment"])
        self.assertEqual(set(services), {"dlsps", "metrics-manager", "mosquitto", "pipeline-starter"})
        for service in services.values():
            self.assertRegex(service["image"], r"@sha256:[0-9a-f]{64}$")
            self.assertEqual(service["pull_policy"], "never")
            self.assertNotIn("build", service)
            self.assertTrue(all(port.get("host_ip", "0.0.0.0") == "0.0.0.0" for port in service.get("ports", [])))
        self.assertEqual({port["target"] for port in services["dlsps"]["ports"]}, {8080})
        self.assertEqual(services["dlsps"]["environment"]["DEVICE"], "CPU")
        self.assertEqual({port["target"] for port in services["metrics-manager"]["ports"]}, {9090, 9273})
        self.assertEqual({port["target"] for port in services["mosquitto"]["ports"]}, {1883})
        mounts = {mount["target"]: mount for mount in services["dlsps"]["volumes"]}
        for folder in ("models", "images"):
            self.assertTrue(mounts[f"/home/pipeline-server/resources/{folder}/runway"]["read_only"])
            self.assertEqual(mounts[f"/home/pipeline-server/resources/{folder}/runway"]["source"], str(ROOT / "data" / folder))
        self.assertEqual(mounts["/home/pipeline-server/resources/config"]["source"], str(ROOT / "detector_config"))
        self.assertEqual(mounts["/home/pipeline-server/resources/runtime"]["source"], str(ROOT / "detector_runtime"))
        self.assertTrue(mounts["/home/pipeline-server/resources/runtime"]["read_only"])
        starter = services["pipeline-starter"]
        self.assertEqual(starter["environment"]["INPUT_TYPE"], "4k")
        self.assertEqual(starter["environment"]["INPUT_FRAMERATE"], "unlimited")
        self.assertEqual(starter["environment"]["DEVICE"], "CPU")
        self.assertEqual(starter["environment"]["RTSP_URI"], "")
        self.assertIn("2026.3.0-ubuntu24-2.0-rc3@sha256:", starter["image"])
        self.assertEqual(starter["user"], "1000:1000")
        self.assertEqual(starter["depends_on"]["dlsps"]["condition"], "service_healthy")
        self.assertEqual(starter["depends_on"]["mosquitto"]["condition"], "service_healthy")
        self.assertFalse(next(volume for volume in starter["volumes"] if volume["target"] == "/images").get("read_only", False))

    def test_rtsp_settings_reach_starter(self):
        starter = self.config("detector.yaml", overrides={
            "INPUT_TYPE": "rtsp", "RTSP_URI": "rtsp://camera:8554/runway"
        })["pipeline-starter"]
        self.assertEqual(starter["environment"]["INPUT_TYPE"], "rtsp")
        self.assertEqual(starter["environment"]["RTSP_URI"], "rtsp://camera:8554/runway")

    def test_device_override_reaches_dlsps_and_standalone_pipeline(self):
        services = self.config("detector.yaml", overrides={"DEVICE": "GPU"})
        self.assertEqual(services["dlsps"]["environment"]["DEVICE"], "GPU")
        self.assertEqual(services["pipeline-starter"]["environment"]["DEVICE"], "GPU")

    def test_usb_overlay_exposes_only_the_selected_camera_to_dlsps(self):
        spec = importlib.util.spec_from_file_location("usb_devices", ROOT / "detector_scripts/usb_devices.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        camera = MagicMock()
        camera.name = "video2"
        camera.is_symlink.return_value = False
        camera.stat.return_value.st_mode = 0o20660
        camera.stat.return_value.st_rdev = os.makedev(81, 2)
        camera.stat.return_value.st_gid = 44
        second = MagicMock()
        second.name = "video0"
        second.is_symlink.return_value = False
        second.stat.return_value.st_mode = 0o20660
        second.stat.return_value.st_rdev = os.makedev(81, 0)
        second.stat.return_value.st_gid = 45
        unrelated = MagicMock()
        unrelated.name = "video3"
        unrelated.is_symlink.return_value = False
        unrelated.stat.return_value.st_mode = 0o20660
        unrelated.stat.return_value.st_rdev = os.makedev(1, 3)
        directory = MagicMock()
        directory.glob.return_value = [camera, second, unrelated]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json") as overlay:
            json.dump(module.camera_overlay(directory), overlay)
            overlay.flush()
            services = self.config("detector.yaml", "detector.control-adapter.yaml", overlay.name,
                                   overrides={"INPUT_TYPE": "usb", "USB_DEVICE": "/dev/video2"})
        self.assertEqual(services["pipeline-starter"]["environment"]["INPUT_TYPE"], "usb")
        self.assertEqual([device["source"] for device in services["dlsps"]["devices"]], ["/dev/video0", "/dev/video2"])
        self.assertEqual(services["dlsps"]["devices"][1]["target"], "/dev/video2")
        self.assertIn("44", services["dlsps"]["group_add"])
        self.assertIn("45", services["dlsps"]["group_add"])
        self.assertEqual(services["control-adapter"]["devices"][1]["target"], "/dev/video2")
        self.assertEqual(services["camera-capture"]["devices"][1]["target"], "/dev/video2")
        self.assertIn("44", services["camera-capture"]["group_add"])
        self.assertNotIn("devices", services["pipeline-starter"])
        directory.glob.return_value = [unrelated]
        self.assertEqual(module.camera_overlay(directory), {})

    def test_external_mqtt_overlay_exposes_host_gateway(self):
        services = self.config("detector.yaml", "detector.mqtt-external.yaml",
                              overrides={"MQTT_HOST": "tcp://host.docker.internal:1883"})
        for name in ("dlsps", "pipeline-starter"):
            self.assertIn("host.docker.internal=host-gateway", services[name]["extra_hosts"])
        self.assertEqual(services["pipeline-starter"]["environment"]["MQTT_HOST"],
                         "tcp://host.docker.internal:1883")

    def test_control_overlay_adds_only_optional_adapter_and_preview_mount(self):
        services = self.config("detector.yaml", "detector.control-adapter.yaml")
        self.assertIn("control-adapter", services)
        adapter = services["control-adapter"]
        self.assertEqual(adapter["user"], "1000:1000")
        self.assertTrue(adapter["read_only"])
        self.assertEqual(adapter["cap_drop"], ["ALL"])
        self.assertEqual(adapter["ports"][0]["host_ip"], "127.0.0.1")
        self.assertEqual(adapter["build"]["context"], str(ROOT))
        self.assertEqual(adapter["environment"]["DLSPS_URL"], "http://dlsps:8080")
        self.assertEqual(adapter["environment"]["AIRPORT"], "KATL")
        self.assertEqual(adapter["environment"]["SOURCE"], "arcgis")
        mounts = {mount["target"]: mount for mount in adapter["volumes"]}
        self.assertTrue(mounts["/preview"]["read_only"])
        self.assertEqual(mounts["/images"]["source"], str(ROOT / "data" / "images"))
        self.assertIn("/preview", [mount["target"] for mount in services["dlsps"]["volumes"]])

    def test_prepared_dataset_selection_reaches_control_adapter(self):
        adapter = self.config("detector.yaml", "detector.control-adapter.yaml",
                              overrides={"AIRPORT": "KJFK", "SOURCE": "bingmaps"})["control-adapter"]
        self.assertEqual(adapter["environment"]["AIRPORT"], "KJFK")
        self.assertEqual(adapter["environment"]["SOURCE"], "bingmaps")

    def test_defaults_ignore_user_environment(self):
        with patch.dict(os.environ, {"INPUT_TYPE": "video", "INPUT_FRAMERATE": "1/1", "DEVICE": "GPU",
                                     "IMAGE_DIR": "/tmp/unrelated-images", "RTSP_URI": "rtsp://camera/stream"}):
            starter = self.config("detector.yaml")["pipeline-starter"]
        self.assertEqual(starter["environment"]["INPUT_TYPE"], "4k")
        self.assertEqual(starter["environment"]["INPUT_FRAMERATE"], "unlimited")
        self.assertEqual(starter["environment"]["DEVICE"], "CPU")
        self.assertEqual(starter["environment"]["RTSP_URI"], "")
        self.assertEqual(next(volume for volume in starter["volumes"] if volume["target"] == "/images")["source"],
                         str(ROOT / "data" / "images"))

    def test_accelerator_overlays_merge(self):
        gpu_only = self.config("detector.yaml", "detector.gpu.yaml")
        gpu_metrics = gpu_only["metrics-manager"]
        self.assertIn("/dev/dri", [device["source"] for device in gpu_metrics["devices"]])
        self.assertIn("123", gpu_metrics["group_add"])
        self.assertIn("SYS_PTRACE", gpu_metrics["cap_add"])
        npu_only = self.config("detector.yaml", "detector.npu.yaml")
        npu_metrics = npu_only["metrics-manager"]
        self.assertIn("/dev/accel", [device["source"] for device in npu_metrics["devices"]])
        self.assertTrue(npu_metrics["privileged"])

        services = self.config("detector.yaml", "detector.gpu.yaml", "detector.npu.yaml", "detector.wsl.yaml")
        dlsps = services["dlsps"]
        self.assertEqual({device["source"] for device in dlsps["devices"]}, {"/dev/dri", "/dev/accel", "/dev/dxg"})
        self.assertEqual(set(dlsps["group_add"]), {"123", "456"})
        self.assertEqual(dlsps["environment"]["LD_LIBRARY_PATH"], "/usr/lib/wsl/lib:/existing")
        self.assertTrue(any(mount["target"] == "/usr/lib/wsl/lib" and mount["read_only"] for mount in dlsps["volumes"]))
        self.assertTrue(any(mount["target"] == "/usr/lib/wsl/drivers" and mount["read_only"] for mount in dlsps["volumes"]))
        metrics = services["metrics-manager"]
        self.assertIn("/dev/dxg", [device["source"] for device in metrics["devices"]])
        self.assertIn("SYS_PTRACE", metrics["cap_add"])
        self.assertEqual(metrics["environment"]["LD_LIBRARY_PATH"], "/usr/lib/wsl/lib")
        self.assertTrue(any(mount["target"] == "/usr/lib/wsl/drivers" and mount["read_only"] for mount in metrics["volumes"]))
        shared = self.config("detector.yaml", "detector.gpu.yaml", "detector.npu.shared.yaml")
        self.assertEqual(shared["dlsps"]["group_add"], ["123"])

    def test_external_mqtt_overlay_removes_local_broker_dependency(self):
        services = self.config("detector.yaml", "detector.mqtt-external.yaml", overrides={
            "MQTT_HOST": "broker.example:1884"
        })
        starter = services["pipeline-starter"]
        self.assertEqual(set(starter["depends_on"]), {"dlsps"})
        self.assertEqual(starter["environment"]["MQTT_HOST"], "broker.example:1884")
        self.assertNotIn("MQTT_PASSWORD_FILE", starter["environment"])

class LauncherTests(unittest.TestCase):
    def test_control_and_detector_reuse_shared_network_in_either_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text(
                "#!/usr/bin/env bash\n"
                "printf '%s\\n' \"$*\" >> \"$TEST_LOG\"\n"
                "if [[ $1 == network && $2 == inspect ]]; then [[ -f $TEST_NETWORK ]]; exit; fi\n"
                "if [[ $1 == network && $2 == create ]]; then touch \"$TEST_NETWORK\"; exit; fi\n"
                "if [[ $* == *'config --format json'* ]]; then "
                "printf '{\"networks\":{\"default\":{\"name\":\"%s\"},\"detector\":{\"name\":\"%s\"}}}\\n' \"$DETECTOR_NETWORK\" \"$DETECTOR_NETWORK\"; fi\n"
                "if [[ $* == *'config --images'* ]]; then printf 'example/image\\n'; fi\n"
                "if [[ $1 == image && $2 == inspect ]]; then printf 'LD_LIBRARY_PATH=/existing\\n'; fi\n")
            docker.chmod(0o755)
            environment = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_LOG": str(root / "log"),
                           "TEST_NETWORK": str(root / "network"), "DETECTOR_NETWORK": "custom-detector-network",
                           "ENV_FILE": os.devnull, "MODEL_DIR": str(root / "models"), "IMAGE_DIR": str(root / "images"),
                           "INPUT_TYPE": "4k", "USB_CAMERA_DEVICE": "", "METRICS_ENABLED": "false"}
            for name in ("DETECTOR_URL", "MQTT_HOST", "MQTT_USERNAME", "MQTT_PASSWORD_FILE", "MQTT_CONFIG_FILE"):
                environment.pop(name, None)
            control = ["make", "-s", "-C", str(ROOT / "control_app"), "run"]
            detector = ["bash", str(ROOT / "detector_scripts/compose.sh"), "adapter"]
            for first, second in ((control, detector), (detector, control)):
                (root / "network").unlink(missing_ok=True)
                (root / "log").unlink(missing_ok=True)
                subprocess.run(first, env=environment, check=True, capture_output=True, text=True)
                subprocess.run(second, env=environment, check=True, capture_output=True, text=True)
                log = (root / "log").read_text()
                self.assertEqual(log.count("network create custom-detector-network"), 1)
                self.assertGreaterEqual(log.count("network inspect custom-detector-network"), 2)

    def test_docker_wrapper_refreshes_stale_group_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text("#!/usr/bin/env bash\n"
                              "if [[ $1 == info ]]; then [[ ${TEST_DOCKER_READY:-} == yes || ${TEST_REFRESHED:-} == yes ]]; exit; fi\n"
                              "printf '%s\\n' \"$@\" > \"$TEST_LOG\"\n"
                              "if [[ $* == *'config --images'* ]]; then printf 'example/image\\n'; fi\n"
                              "if [[ $* == *'config --format json'* ]]; then printf '%s\\n' '{\"networks\":{\"default\":{\"name\":\"runway-detector_default\"}}}'; fi\n"
                              "if [[ $1 == image && $2 == inspect ]]; then printf 'LD_LIBRARY_PATH=/existing\\n'; fi\n")
            docker.chmod(0o755)
            identity = root / "id"
            identity.write_text("#!/usr/bin/env bash\n"
                                "if [[ $1 == -un ]]; then echo tester; "
                                "elif [[ $1 == -u || $1 == -g ]]; then echo 1000; "
                                "elif [[ $# == 1 ]]; then echo tester; else echo tester docker; fi\n")
            identity.chmod(0o755)
            group = root / "sg"
            group.write_text("#!/usr/bin/env bash\n"
                             "[[ $1 == docker && $2 == -c ]] || exit 1\n"
                             "printf 'refreshed' > \"$TEST_SG\"\n"
                             "export TEST_REFRESHED=yes\n"
                             "exec /bin/sh -c \"$3\"\n")
            group.chmod(0o755)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_LOG": str(root / "log"),
                   "TEST_SG": str(root / "sg-log")}
            env.pop("TEST_DOCKER_READY", None)
            env.pop("TEST_REFRESHED", None)
            args = ["compose", "value with spaces", "single'quote", "$(touch injected)"]
            command = ["bash", str(ROOT / "detector_scripts" / "docker.sh"), *args]
            subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, text=True)
            self.assertEqual((root / "log").read_text().splitlines(), args)
            self.assertTrue((root / "sg-log").exists())
            self.assertFalse((root / "injected").exists())
            (root / "sg-log").unlink()
            subprocess.run(["make", "-C", str(ROOT / "detector_app"), "pull-images"], cwd=root, env=env, check=True, capture_output=True, text=True)
            self.assertTrue((root / "sg-log").exists())
            self.assertIn("--policy", (root / "log").read_text().splitlines())
            (root / "sg-log").unlink()
            env.update(MODEL_DIR=str(root / "models"), IMAGE_DIR=str(root / "images"))
            for name in ("MQTT_HOST", "MQTT_USERNAME", "MQTT_PASSWORD_FILE", "MQTT_CONFIG_FILE",
                         "METRICS_ENABLED", "MOSQUITTO_ENABLED"):
                env.pop(name, None)
            for target, expected in (("init-image", "build"), ("run", "up"), ("stop", "down")):
                subprocess.run(["make", "-C", str(ROOT / "detector_app"), target], cwd=root, env=env, check=True, capture_output=True, text=True)
                self.assertTrue((root / "sg-log").exists())
                self.assertIn(expected, (root / "log").read_text().splitlines())
                (root / "sg-log").unlink()
            env["TEST_DOCKER_READY"] = "yes"
            subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, text=True)
            self.assertFalse((root / "sg-log").exists())

    def test_explicit_prefetch_overrides_offline_pull_policy(self):
        result = subprocess.run(["make", "-C", str(ROOT / "detector_app"), "-n", "pull-images"], cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertIn("-f", result.stdout)
        self.assertIn("compose/detector.yaml", result.stdout)
        self.assertIn("pull --policy always", result.stdout)

    def test_detector_start_builds_control_image_before_compose_up(self):
        result = subprocess.run(["make", "-C", str(ROOT / "detector_app"), "-n", "run"],
                                cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertIn('detector_scripts/docker.sh" compose --project-name control-app', result.stdout)
        self.assertIn("build --build-arg HTTP_PROXY", result.stdout)
        self.assertIn("bash", result.stdout)
        self.assertIn("detector_scripts/compose.sh\" run", result.stdout)
        self.assertLess(result.stdout.index(" build --build-arg HTTP_PROXY"),
                        result.stdout.index("detector_scripts/compose.sh\" run"))

    def test_control_prereq_runs_shared_host_setup_before_image_build(self):
        result = subprocess.run(["make", "-C", str(ROOT / "control_app"), "-n", "prereq"],
                                cwd=ROOT, check=True, capture_output=True, text=True)
        self.assertIn("detector_scripts/host_prereq.sh", result.stdout)
        self.assertIn("build --build-arg HTTP_PROXY", result.stdout)
        self.assertLess(result.stdout.index("detector_scripts/host_prereq.sh"),
                        result.stdout.index("build --build-arg HTTP_PROXY"))

    def test_optional_services_and_offline_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text("#!/usr/bin/env bash\nprintf '%s|%s\\n' \"$*\" \"${WSL_LD_LIBRARY_PATH:-}\" >> \"$TEST_LOG\"\n"
                              "if [[ $* == *'config --images dlsps'* ]]; then printf 'example/image\\n'; fi\n"
                              "if [[ $* == *'config --format json'* ]]; then printf '%s\\n' '{\"networks\":{\"default\":{\"name\":\"runway-detector_default\"}}}'; fi\n"
                              "if [[ $1 == image && $2 == inspect ]]; then printf 'LD_LIBRARY_PATH=/existing\\n'; fi\n")
            docker.chmod(0o755)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_LOG": str(root / "log"),
                     "MODEL_DIR": str(root / "models"), "IMAGE_DIR": str(root / "images"), "ENV_FILE": os.devnull}
            for name in ("METRICS_ENABLED", "MOSQUITTO_ENABLED", "USB_CAMERA_DEVICE", "INPUT_TYPE",
                                                 "MQTT_HOST", "MQTT_USERNAME", "MQTT_PASSWORD_FILE", "MQTT_CONFIG_FILE"):
                env.pop(name, None)
            command = ["bash", str(ROOT / "detector_scripts" / "compose.sh"), "run"]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            log = (root / "log").read_text()
            self.assertIn("compose --project-name runway-detector --project-directory . --env-file /dev/null -f compose/detector.yaml -f compose/detector.control-adapter.yaml", log)
            self.assertIn("up -d --no-build --pull never --remove-orphans dlsps control-adapter camera-capture metrics-manager mosquitto pipeline-starter", log)
            if (Path("/dev/dxg").is_char_device() and Path("/usr/lib/wsl/lib").is_dir() and
                    Path("/usr/lib/wsl/drivers").is_dir() and "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()):
                self.assertIn("detector.wsl.yaml", log)
                self.assertIn("/usr/lib/wsl/lib:/existing", log)
            (root / "log").unlink()
            env.update(METRICS_ENABLED="false", MOSQUITTO_ENABLED="false")
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            log = (root / "log").read_text()
            self.assertIn("stop metrics-manager mosquitto pipeline-starter", log)
            self.assertIn("up -d --no-build --pull never --remove-orphans dlsps control-adapter camera-capture|", log)
            self.assertNotIn("pull\n", log)
            env["METRICS_ENABLED"] = "invalid"
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)

    def test_usb_device_path_must_be_a_video_device(self):
        env = {**os.environ, "USB_CAMERA_DEVICE": "/dev/null", "ENV_FILE": os.devnull}
        result = subprocess.run(["bash", str(ROOT / "detector_scripts" / "compose.sh"), "run"],
                                env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("USB_CAMERA_DEVICE must identify", result.stderr)

    def test_external_mqtt_runs_starter_without_local_broker(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            docker = root / "docker"
            docker.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$TEST_LOG\"\n"
                              "if [[ $* == *'config --images dlsps'* ]]; then printf 'example/image\\n'; fi\n"
                              "if [[ $* == *'config --format json'* ]]; then printf '%s\\n' '{\"networks\":{\"default\":{\"name\":\"runway-detector_default\"}}}'; fi\n"
                              "if [[ $1 == image && $2 == inspect ]]; then printf 'LD_LIBRARY_PATH=/existing\\n'; fi\n")
            docker.chmod(0o755)
            env = {**os.environ, "PATH": f"{root}:{os.environ['PATH']}", "TEST_LOG": str(root / "log"),
                   "MODEL_DIR": str(root / "models"), "IMAGE_DIR": str(root / "images"),
                   "MQTT_HOST": "broker.example", "METRICS_ENABLED": "false"}
            for name in ("MQTT_USERNAME", "MQTT_PASSWORD_FILE", "MQTT_CONFIG_FILE"):
                env.pop(name, None)
            command = ["bash", str(ROOT / "detector_scripts" / "compose.sh"), "run"]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            log = (root / "log").read_text()
            self.assertIn("detector.mqtt-external.yaml", log)
            self.assertIn("stop metrics-manager mosquitto", log)
            self.assertIn("up -d --no-build --pull never --remove-orphans dlsps control-adapter camera-capture pipeline-starter", log)
            subprocess.run(["bash", str(ROOT / "detector_scripts" / "compose.sh"), "stop"], env=env,
                           check=True, capture_output=True, text=True)
            self.assertIn("down --remove-orphans", (root / "log").read_text())
            env["MQTT_USERNAME"] = "operator"
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("authentication is not supported", result.stderr)
            env.pop("MQTT_USERNAME")
            env["MQTT_CONFIG_FILE"] = str(root / "mqtt.json")
            for host in ("broker.example", ""):
                env["MQTT_HOST"] = host
                (root / "log").unlink(missing_ok=True)
                result = subprocess.run(command, env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("MQTT_CONFIG_FILE is no longer supported", result.stderr)
                self.assertFalse((root / "log").exists())


if __name__ == "__main__":
    unittest.main()