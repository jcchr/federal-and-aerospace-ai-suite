# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Report offline readiness of the runway detector and its preparation tools.

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PREPARATION_IMAGE = "runway-init:local"


def print_section(title):
    separator = "-" * len(title)
    print(separator)
    print(title)
    print(separator)


PREPARATION_PROBE = r'''
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess

model_packages = ("torch", "torchvision", "ultralytics", "openvino", "nncf", "huggingface-hub")
packages = {}
for name in model_packages:
    try:
        packages[name] = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        packages[name] = None
tools = {name: bool(shutil.which(name)) for name in ("git", "git-lfs", "curl", "uv", "ffmpeg", "ffprobe")}
tools["model export script"] = Path("/opt/download_ultralytics_models.py").is_file()
model_system = ("ca-certificates", "libgl1", "libglib2.0-0", "libglib2.0-0t64")
media = ("intel-media-va-driver", "libva2", "libigdgmm12")
result = subprocess.run(["dpkg-query", "-W", "-f=${Package}\\t${Status}\\t${Version}\\n", *model_system, *media],
                        capture_output=True, text=True, check=False)
installed = {}
for line in result.stdout.splitlines():
    parts = line.split("\t")
    if len(parts) == 3 and parts[1] == "install ok installed":
        installed[parts[0]] = parts[2]
print(json.dumps({"packages": packages, "tools": tools,
                  "model_system": {"ca-certificates": installed.get("ca-certificates"),
                                   "libgl1": installed.get("libgl1"),
                                   "libglib2.0": installed.get("libglib2.0-0t64") or installed.get("libglib2.0-0")},
                  "media": {name: installed.get(name) for name in media}}))
'''


class Report:
    def __init__(self):
        self.failed = False
        self.missing = []

    def result(self, available, label, detail, required=True):
        status = "OK" if available else "MISSING" if required else "WARNING"
        print(f"[{status}] {label}: {detail}")
        self.failed |= not available and required
        if not available and required:
            self.missing.append(f"{label}: {detail}")

    def summary(self):
        if self.missing:
            print_section("Readiness: missing required items:")
            for item in self.missing:
                print(f"  - {item}")
        else:
            print_section("Readiness: all required items are present")


def check_os(report):
    try:
        release = platform.freedesktop_os_release()
    except OSError as error:
        report.result(False, "Operating system", f"cannot read os-release: {error}")
        return
    system = release.get("ID", "")
    version = release.get("VERSION_ID", "")
    machine = platform.machine()
    supported = platform.system() == "Linux" and system == "ubuntu" and version in {"24.04", "26.04"} and machine == "x86_64"
    report.result(supported, "Operating system", f"{system or 'unknown'} {version or 'unknown'} ({machine}); supported: Ubuntu 24.04/26.04 x86-64")


def check_devices(report, env):
    selected = env.get("DEVICE", "CPU").upper().split(".", 1)[0]
    gpu = sorted(path for path in Path("/dev/dri").glob("renderD*") if path.is_char_device())
    npu = sorted(path for path in Path("/dev/accel").glob("accel*") if path.is_char_device())
    dxg = Path("/dev/dxg").is_char_device() and "microsoft" in platform.release().lower()
    wsl_libraries = all(Path(path).is_dir() for path in ("/usr/lib/wsl/lib", "/usr/lib/wsl/drivers"))
    gpu_available = bool(gpu) or (dxg and wsl_libraries)
    report.result(True, "CPU", "available")
    gpu_detail = ", ".join(map(str, gpu)) if gpu else "/dev/dxg with WSL libraries" if dxg and wsl_libraries else "no supported device configuration detected"
    npu_detail = ", ".join(map(str, npu)) if npu else "no accelerator device detected"
    report.result(gpu_available, "GPU", gpu_detail, required=selected == "GPU")
    report.result(bool(npu), "NPU", npu_detail, required=selected == "NPU")
    if selected not in {"CPU", "GPU", "NPU"}:
        report.result(False, "Device", f"cannot verify DEVICE={env.get('DEVICE')}; use an OpenVINO device query", required=False)


def installed_host_packages(packages):
    if not shutil.which("dpkg-query"):
        return set()
    try:
        result = subprocess.run(["dpkg-query", "-W", "-f=${Package}\\t${Status}\\n", *packages],
                                capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    installed = set()
    for line in result.stdout.splitlines():
        name, separator, status = line.partition("\t")
        if separator and status == "install ok installed":
            installed.add(name)
    return installed


def check_host_libraries(report):
    packages = ("ca-certificates", "curl", "python3")
    installed = installed_host_packages(packages)
    print_section("Host prerequisites:")
    for name in packages:
        report.result(name in installed, "Host package", f"{name}" + ("" if name in installed else "; run make prereq"))


def run_command(command, env):
    try:
        return subprocess.run(command, cwd=ROOT, env=dict(env), capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def docker_command(env, *args):
    return run_command(["bash", str(ROOT / "detector_scripts" / "docker.sh"), *args], env)


def succeeded(result):
    return result is not None and result.returncode == 0


def check_docker(report, env):
    if not shutil.which("docker"):
        report.result(False, "Docker", "CLI not found; run make prereq")
        return False
    report.result(True, "Docker CLI", "available")
    compose = run_command(["docker", "compose", "version", "--short"], env)
    report.result(succeeded(compose), "Docker Compose", compose.stdout.strip() if succeeded(compose) else "unavailable; run make prereq")
    endpoint = env.get("DOCKER_HOST", "") if not env.get("DOCKER_CONTEXT") else ""
    if not endpoint:
        context = run_command(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], env)
        endpoint = context.stdout.strip() if succeeded(context) else ""
    if not endpoint.startswith("unix://"):
        report.result(False, "Docker daemon", "local Unix socket not configured; remote daemon checks are disabled offline")
        return False
    daemon = docker_command(env, "info", "--format", "{{.ServerVersion}}")
    report.result(succeeded(daemon), "Docker daemon", daemon.stdout.strip() if succeeded(daemon) else "unavailable; check Docker service and permissions")
    return succeeded(compose) and succeeded(daemon)


def check_docker_images(report, env):
    env_file = env.get("ENV_FILE") or (str(ROOT / ".env") if (ROOT / ".env").is_file() else os.devnull)
    config = docker_command(env, "compose", "--project-name", "runway-detector", "--project-directory", str(ROOT),
                            "--env-file", env_file, "-f", str(ROOT / "compose" / "detector.yaml"),
                            "config", "--format", "json")
    if not succeeded(config):
        report.result(False, "Runtime images", "cannot resolve Compose configuration")
        return None, False
    dlsps_image = None
    try:
        services = json.loads(config.stdout)["services"]
        required = ["dlsps"]
        if env.get("METRICS_ENABLED", "true") == "true":
            required.append("metrics-manager")
        local_broker = not env.get("MQTT_HOST") and env.get("MOSQUITTO_ENABLED", "true") == "true"
        if local_broker:
            required.append("mosquitto")
        if local_broker or env.get("MQTT_HOST"):
            required.append("pipeline-starter")
        for service in required:
            image = services[service]["image"]
            found = succeeded(docker_command(env, "image", "inspect", image))
            report.result(found, "Runtime image", f"{service}: " + ("available locally" if found else "not cached; run make pull-images"))
            if service == "dlsps" and found:
                dlsps_image = image
    except (ValueError, KeyError, TypeError) as error:
        report.result(False, "Runtime images", f"invalid Compose configuration: {error}")
    preparation = succeeded(docker_command(env, "image", "inspect", env.get("INIT_IMAGE", PREPARATION_IMAGE)))
    report.result(preparation, "Preparation image", "available locally" if preparation else "not cached; run make prereq to prepare models and demo data", required=False)
    return dlsps_image, preparation


def check_openvino_devices(report, env, image):
    if not image:
        report.result(False, "OpenVINO devices", "not checked: DLSPS image unavailable", required=False)
        return
    args = ["run", "--rm", "--pull=never", "--network", "none", "--read-only",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "-e", "HOME=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1"]
    selected = env.get("DEVICE", "CPU").upper().split(".", 1)[0]
    required = selected in {"CPU", "GPU", "NPU"}
    groups = set()
    for directory, pattern in ((Path("/dev/dri"), "renderD*"), (Path("/dev/accel"), "accel*")):
        nodes = [node for node in directory.glob(pattern) if node.is_char_device()]
        if nodes:
            args.extend(("--device", str(directory)))
            groups.update(str(node.stat().st_gid) for node in nodes)
    for group in sorted(groups):
        args.extend(("--group-add", group))
    if ("microsoft" in platform.release().lower() and Path("/dev/dxg").is_char_device() and
            all(Path(path).is_dir() for path in ("/usr/lib/wsl/lib", "/usr/lib/wsl/drivers"))):
        image_config = docker_command(env, "image", "inspect", "--format", "{{json .Config.Env}}", image)
        try:
            if not succeeded(image_config):
                raise ValueError("image inspection failed")
            image_env = json.loads(image_config.stdout) or []
            library_path = next((entry.partition("=")[2] for entry in image_env if entry.startswith("LD_LIBRARY_PATH=")), "")
        except (ValueError, TypeError):
            report.result(False, "OpenVINO devices", "cannot inspect DLSPS library path for WSL", required=required)
            return
        wsl_path = "/usr/lib/wsl/lib" + (f":{library_path}" if library_path else "")
        args.extend(("--device", "/dev/dxg", "-v", "/usr/lib/wsl/lib:/usr/lib/wsl/lib:ro",
                     "-v", "/usr/lib/wsl/drivers:/usr/lib/wsl/drivers:ro", "-e", f"LD_LIBRARY_PATH={wsl_path}"))
    args.extend(("--entrypoint", "python3", image, "-c",
                 "import json, openvino as ov; print(json.dumps(ov.Core().available_devices))"))
    result = docker_command(env, *args)
    if not succeeded(result):
        report.result(False, "OpenVINO devices", "could not verify devices offline", required=required)
        return
    try:
        devices = json.loads(result.stdout.strip().splitlines()[-1])
        if not isinstance(devices, list) or not all(isinstance(device, str) for device in devices):
            raise ValueError("unexpected device list")
    except (ValueError, IndexError, TypeError) as error:
        report.result(False, "OpenVINO devices", f"invalid discovery result: {error}", required=required)
        return
    requested = env.get("DEVICE", "CPU").upper()
    detected = {device.upper() for device in devices}
    available = (requested in detected or
        ("." not in requested and any(device.split(".", 1)[0] == requested for device in detected)) or
        (requested == "GPU.0" and "GPU" in detected))
    report.result(available, "OpenVINO devices", f"{', '.join(devices) or 'none'}; selected: {requested}",
                  required=required)


def check_preparation_libraries(report, env, image_available):
    print_section("Model preparation libraries (make prereq):")
    if not image_available:
        report.result(False, "Model preparation", "not checked: preparation image unavailable", required=False)
        print_section("Demo preparation libraries (shared image; no separate installation):")
        report.result(False, "Demo preparation", "not checked: preparation image unavailable", required=False)
        return
    result = docker_command(env, "run", "--rm", "--pull=never", "--network", "none", "--read-only",
                            "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3", env.get("INIT_IMAGE", PREPARATION_IMAGE),
                            "-c", PREPARATION_PROBE)
    if not succeeded(result):
        report.result(False, "Model preparation", "could not inspect the preparation image offline", required=False)
        print_section("Demo preparation libraries (shared image; no separate installation):")
        report.result(False, "Demo preparation", "could not inspect the preparation image offline", required=False)
        return
    try:
        details = json.loads(result.stdout)
        for name, version in details["packages"].items():
            report.result(bool(version), "Model preparation package", f"{name}: {version or 'missing'}", required=False)
        for name, version in details["model_system"].items():
            report.result(bool(version), "Model preparation system package", f"{name}: {version or 'missing'}", required=False)
        for name in ("git", "git-lfs", "curl", "uv", "model export script"):
            report.result(details["tools"][name], "Model preparation tool", name + ("" if details["tools"][name] else ": missing"), required=False)
        print_section("Demo preparation libraries (shared image; no separate installation):")
        for name in ("ffmpeg", "ffprobe"):
            report.result(details["tools"][name], "Demo preparation tool", name + ("" if details["tools"][name] else ": missing"), required=False)
        for name, version in details["media"].items():
            report.result(bool(version), "Demo media package", f"{name}: {version or 'missing (GPU acceleration optional)'}", required=False)
    except (ValueError, KeyError, TypeError) as error:
        report.result(False, "Preparation libraries", f"invalid offline inspection result: {error}", required=False)


def check_models(report, env):
    selected = env.get("MODEL", "yolo26")
    model_root = Path(env.get("MODEL_DIR", ROOT / "models"))
    if selected not in {"yolo11", "yolo26"}:
        report.result(False, "Model", f"unsupported MODEL={selected}")
        return
    for model in (selected, "yolo11" if selected == "yolo26" else "yolo26"):
        missing = [name for name in ("model.xml", "model.bin") if not (model_root / model / name).is_file()]
        detail = f"{model}: " + (f"missing {', '.join(missing)}; run make prereq" if missing else "XML and BIN present")
        report.result(not missing, "Model", detail)


def check_images(report, env):
    """Check that the flat demo image root has files in generated media folders."""
    input_type = env.get("INPUT_TYPE", "4k").lower()
    image_root = Path(env.get("IMAGE_DIR", ROOT / "data" / "images"))
    if input_type == "rtsp":
        report.result(image_root.is_dir(), "Demo images", f"{image_root} (not required for RTSP input)", required=False)
        return
    if input_type not in {"original", "4k", "video"}:
        report.result(False, "Input", f"unsupported INPUT_TYPE={input_type}")
        return
    missing = []
    for folder in ("original", "4K", "video"):
        try:
            if not any(path.is_file() for path in (image_root / folder).iterdir()):
                missing.append(folder)
        except OSError:
            missing.append(folder)
    if not missing:
        report.result(True, "Demo images", f"{image_root}: original, 4K, and video folders contain files")
    else:
        report.result(False, "Demo images", f"missing files in {', '.join(missing)}; run make demo-prereq")


def main():
    report = Report()
    env = os.environ
    check_os(report)
    check_host_libraries(report)
    check_devices(report, env)
    check_models(report, env)
    check_images(report, env)
    docker_ready = check_docker(report, env)
    dlsps_image, preparation_available = check_docker_images(report, env) if docker_ready else (None, False)
    check_openvino_devices(report, env, dlsps_image)
    check_preparation_libraries(report, env, preparation_available)
    report.summary()
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())