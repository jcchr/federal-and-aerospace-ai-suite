# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Build and submit the runway detection pipeline to DLSPS.

import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener


DLSPS_IMAGES = Path("/home/pipeline-server/resources/images/runway")


def quoted(value):
    if any(char in value for char in "\r\n\x00"):
        raise ValueError("Pipeline values cannot contain control characters")
    return json.dumps(value, ensure_ascii=True)


def mqtt_address(host):
    address = host if "://" in host else "tcp://" + host
    parsed = urlsplit(address)
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("Invalid MQTT_HOST port") from error
    if (parsed.scheme not in {"tcp", "ssl"} or not parsed.hostname or parsed.username is not None or
            parsed.password is not None or parsed.path or parsed.query or parsed.fragment or
            any(char.isspace() for char in address) or port == 0):
        raise ValueError("MQTT_HOST must be a hostname or tcp:// or ssl:// address without credentials")
    return address if port is not None else address + (":8883" if parsed.scheme == "ssl" else ":1883")


def mqtt_settings(env):
    raw_host = env.get("MQTT_HOST", "")
    host = raw_host.strip()
    if env.get("MQTT_CONFIG_FILE"):
        raise ValueError("MQTT_CONFIG_FILE is no longer supported; use MQTT_HOST without authentication")
    if env.get("MQTT_USERNAME") or env.get("MQTT_PASSWORD_FILE"):
        raise ValueError("MQTT authentication is not supported")
    if raw_host and not host:
        raise ValueError("MQTT_HOST cannot be blank")
    if not host:
        return "tcp://mosquitto:1883"
    topic = env.get("MQTT_TOPIC", "runway/detections")
    if not topic or any(char.isspace() or ord(char) < 32 or char in "+#" for char in topic):
        raise ValueError("MQTT_TOPIC cannot contain whitespace, control characters, or wildcards")
    return mqtt_address(host)


def rtsp_input(uri):
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError as error:
        raise ValueError("Invalid RTSP_URI") from error
    if (parsed.scheme not in {"rtsp", "rtsps"} or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or parsed.fragment or
            any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in uri) or port == 0):
        raise ValueError("RTSP_URI must be a credential-free rtsp:// or rtsps:// URL")
    return (f"uridecodebin uri={quoted(uri)} "
            "! queue leaky=downstream max-size-buffers=1 max-size-bytes=0 max-size-time=0 "
            "! videoconvert")


def prepare_input(image_root, airport, source, input_type, framerate):
    """Prepare a video source or a numbered image sequence visible to DLSPS."""
    selection = image_root
    dlsps_selection = DLSPS_IMAGES
    unlimited = framerate == "unlimited"
    sync = "false" if unlimited else "true"
    manifest = json.loads((selection / "manifest.json").read_text())
    names = manifest["images"]
    if not isinstance(names, list) or not names:
        raise ValueError("Image manifest must contain at least one image")
    if input_type == "video":
        video = selection / "video" / "runway.mp4"
        if not video.is_file():
            raise FileNotFoundError(video)
        dlsps_video = dlsps_selection / "video" / "runway.mp4"
        return f"uridecodebin uri={quoted(dlsps_video.as_uri())} ! videoconvert ! identity sync={sync}"

    sequence = selection / "sequences" / input_type
    if sequence.is_symlink():
        raise ValueError(f"Sequence directory must not be a symlink: {sequence}")
    sequence.mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(names):
        filename = Path(name).name
        if filename != name or not filename.upper().startswith(airport):
            raise ValueError(f"Invalid image filename in manifest: {name}")
        original = selection / "original" / filename
        frame = selection / "4K" / (Path(filename).stem + ".jpg")
        image = original if input_type == "original" else frame
        if not image.is_file():
            raise FileNotFoundError(image)
        link = sequence / f"{index:06d}.jpg"
        # Relative targets remain valid inside both containers' shared image mount.
        relative_target = os.path.relpath(image, sequence)
        if link.is_symlink():
            if link.resolve() != image.resolve():
                link.unlink()
        elif link.exists():
            raise ValueError(f"Refusing to overwrite non-symlink sequence frame: {link}")
        if not link.exists():
            link.symlink_to(relative_target)
    location = dlsps_selection / "sequences" / input_type / "%06d.jpg"
    count = len(names)
    # Image decoders need a valid framerate in caps; sync=false disables pacing.
    caps_framerate = "1/1" if unlimited else framerate
    return (f"multifilesrc location={quoted(str(location))} index=0 stop-index={count - 1} "
            f"loop=true do-timestamp=false caps=\"image/jpeg,framerate={caps_framerate}\" "
            f"! decodebin3 ! videoconvert ! identity sync={sync}")


def build_pipeline(env, image_root, managed=None):
    """Validate settings and assemble the selected source, detector, and MQTT output."""
    airport = env.get("AIRPORT", "KATL").upper()
    source = env.get("SOURCE", "arcgis").lower()
    input_type = env.get("INPUT_TYPE", "4k").lower()
    model = env.get("MODEL", "yolo26")
    device = env.get("DEVICE", "CPU")
    confidence = float(env.get("CONFIDENCE", "0.25"))
    framerate = env.get("INPUT_FRAMERATE", "unlimited")
    mqtt_address = mqtt_settings(env)
    if managed is not None:
        for key in ("pipeline_id", "run_id"):
            if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", managed.get(key, "")):
                raise ValueError(f"Invalid managed {key}")
        if managed.get("preview_mode") not in {"none", "browser-overlay", "split"}:
            raise ValueError("Invalid preview mode")
        if managed["preview_mode"] == "browser-overlay" and input_type not in {"original", "4k"}:
            raise ValueError("Browser overlay requires an image sequence")
    if input_type not in {"original", "4k", "video", "rtsp", "usb"}:
        raise ValueError("INPUT_TYPE must be original, 4k, video, rtsp, or usb")
    if model not in {"yolo11", "yolo26"}:
        raise ValueError("MODEL must be yolo11 or yolo26")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", device):
        raise ValueError("Invalid OpenVINO device")
    if not 0 <= confidence <= 1:
        raise ValueError("CONFIDENCE must be between 0 and 1")
    resource = "/home/pipeline-server/resources"
    if input_type == "rtsp":
        input_source = rtsp_input(env.get("RTSP_URI", ""))
    elif input_type == "usb":
        camera_device = env.get("USB_DEVICE", "/dev/video0")
        if not re.fullmatch(r"/dev/video(?:0|[1-9][0-9]{0,3})", camera_device):
            raise ValueError("Invalid USB camera device")
        camera_format = env.get("USB_FORMAT", "mjpeg")
        resolution = re.fullmatch(r"([1-9][0-9]{0,3})x([1-9][0-9]{0,3})", env.get("USB_RESOLUTION", "640x480"))
        camera_rate = env.get("USB_FRAMERATE", "30/1")
        if camera_format not in {"mjpeg", "raw", "yuyv", "nv12"} or not resolution:
            raise ValueError("Invalid USB camera format or resolution")
        rate = re.fullmatch(r"([1-9][0-9]{0,5})/([1-9][0-9]{0,5})", camera_rate)
        if not rate or int(rate[1]) > 240 * int(rate[2]):
            raise ValueError("Invalid USB camera frame rate")
        camera_backend = env.get("USB_BACKEND", "gstreamer")
        if camera_backend == "ffmpeg":
            if managed is None:
                raise ValueError("FFmpeg capture requires a managed pipeline")
            stream = f"http://camera-capture:8000/stream/{managed['run_id']}"
            input_source = f"souphttpsrc location={quoted(stream)} is-live=true timeout=15 retries=0 ! matroskademux ! jpegdec ! videoconvert"
        elif camera_backend == "gstreamer":
            media_type = {"mjpeg": "image/jpeg", "raw": "video/x-raw", "yuyv": "video/x-raw,format=YUY2", "nv12": "video/x-raw,format=NV12"}[camera_format]
            decoder = " ! jpegdec" if camera_format == "mjpeg" else ""
            input_source = (f"v4l2src device={camera_device} ! {media_type},width={resolution[1]},height={resolution[2]},framerate={camera_rate}"
                            f"{decoder} ! videoconvert")
        else:
            raise ValueError("Invalid USB capture backend")
        input_source += " ! queue leaky=downstream max-size-buffers=1 max-size-bytes=0 max-size-time=0"
    else:
        if not re.fullmatch(r"[A-Z0-9]{4}", airport):
            raise ValueError("AIRPORT must be four letters or digits")
        if source not in {"arcgis", "bingmaps", "flsim", "ges", "xplane"}:
            raise ValueError("SOURCE must be a LARD V2 source")
        if framerate != "unlimited":
            rate = re.fullmatch(r"([0-9]+)/([0-9]+)", framerate)
            if not rate or int(rate[1]) < 1 or int(rate[2]) < 1:
                raise ValueError("INPUT_FRAMERATE must be a positive fraction such as 1/1, or unlimited")
        input_source = prepare_input(image_root, airport, source, input_type, framerate)
    source_id = ('runway-detector-' + input_type if managed is None else
                 f"runway-control:{managed['pipeline_id']}:{managed['run_id']}")
    pipeline = (f"{input_source} ! timecodestamper source=rtc set=always"
                f" ! gvapython module={quoted(resource + '/runtime/latency.py')} "
                "class=LatencyStart function=process")
    pipeline += (f" ! gvadetect name=detection model={quoted(resource + '/models/runway/' + model + '/model.xml')} "
                f"model-instance-id={quoted(source_id)} device={device} nireq=0 threshold={confidence}")
    if model == "yolo26":
        pipeline += (f" model-proc={quoted(resource + '/config/yolo26-model-proc.json')}"
                     " pre-process-backend=ie")
    if managed is not None and managed["preview_mode"] == "split":
        pipeline += " ! tee name=preview preview."
    pipeline += (" ! queue ! gvametaconvert add-empty-results=true timestamp-utc=true "
                 f"timestamp-microseconds=true source={quoted(source_id)}")
    if managed is not None:
        tags = {key: managed[key] for key in ("pipeline_id", "run_id")}
        if isinstance(managed.get("config"), dict):
            tags["runway_config"] = json.dumps(managed["config"], separators=(",", ":"))
        pipeline += f" tags={quoted(json.dumps(tags))}"
    pipeline += (f" ! gvapython module={quoted(resource + '/runtime/latency.py')} "
                 "class=LatencyFinish function=process")
    if input_type in {"original", "4k"}:
        metadata = json.dumps({
            "manifest": str(DLSPS_IMAGES / "manifest.json"),
            "input_type": input_type,
            "framerate": "1/1" if framerate == "unlimited" else framerate,
        })
        pipeline += (f" ! gvapython module={quoted(resource + '/runtime/image_metadata.py')} "
                     f"class=ImageMetadata function=process kwarg={quoted(metadata)}")
    pipeline += " ! gvametapublish method=mqtt "
    if mqtt_address.startswith("ssl://"):
        pipeline += f"mqtt-config={quoted(resource + '/config/mqtt-tls.json')} "
    pipeline += f"address={quoted(mqtt_address)} "
    pipeline += f"topic={quoted(env.get('MQTT_TOPIC', 'runway/detections'))} max-connect-attempts=10"
    pipeline += " ! fakesink sync=false"
    if managed is not None and managed["preview_mode"] == "split":
        preview = {"root": "/preview", "pipeline_id": managed["pipeline_id"], "run_id": managed["run_id"]}
        pipeline += (" preview. ! queue leaky=downstream max-size-buffers=1 max-size-bytes=0 max-size-time=0 "
                     "! videoconvert ! video/x-raw,format=BGR "
                     f"! gvawatermark ! gvapython module={quoted(resource + '/runtime/preview.py')} "
                     f"class=PreviewWriter function=process kwarg={quoted(json.dumps(preview))} "
                     "! fakesink sync=false async=false")
    return pipeline


def request(opener, base, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    with opener.open(request, timeout=15) as response:
        return json.load(response)


def submission_body(pipeline, input_type, validate_pipeline=None):
    """Configure validation, bounded restarts, and external-MQTT worker startup."""
    if validate_pipeline is None:
        validate_pipeline = input_type not in {"rtsp", "usb"}
    body = {"pipeline": pipeline, "validate_pipeline": validate_pipeline, "fps_element": "detection"}
    if input_type == "rtsp":
        body["restart_config"] = {"enabled": True, "max_attempts": 5, "backoff_seconds": 10}
    return body


def find_existing(opener, base, pipeline):
    """Reuse a matching pipeline and remove active pipelines from older configurations."""
    matching = None
    for status in request(opener, base, "/pipelines/status"):
        if status["state"] not in {"QUEUED", "RUNNING", "RESTARTING"}:
            continue
        detail = request(opener, base, "/pipelines/" + status["id"])
        launch = detail.get("launch_command", "")
        if launch == pipeline:
            matching = status["id"]
        elif 'source="runway-detector-' in launch:
            delete = Request(base + "/pipelines/" + status["id"], method="DELETE")
            try:
                with opener.open(delete, timeout=10):
                    print(f"Stopped previous runway pipeline {status['id']}", flush=True)
            except HTTPError as error:
                if error.code not in {404, 409}:
                    raise
    return matching


def main():
    """Submit the selected pipeline once, or reuse an existing matching pipeline."""
    env = os.environ
    base = env.get("DLSPS_URL", "http://dlsps:8080").rstrip("/")
    image_root = Path(env.get("IMAGE_ROOT", "/images"))
    pipeline = build_pipeline(env, image_root)
    opener = build_opener(ProxyHandler({}))
    try:
        instance = find_existing(opener, base, pipeline)
        if instance is not None:
            print(f"Using existing pipeline {instance}", flush=True)
            return
        input_type = env.get("INPUT_TYPE", "4k").lower()
        validate_pipeline = input_type not in {"rtsp", "usb"} and not bool(env.get("MQTT_HOST"))
        result = request(opener, base, "/pipelines", submission_body(pipeline, input_type, validate_pipeline))
        print(f"Started {input_type} pipeline {result['instance_id']} on {env.get('DEVICE', 'CPU')}", flush=True)
    except HTTPError as error:
        raise RuntimeError(f"DLSPS returned HTTP {error.code}; check DLSPS logs") from error
    except URLError as error:
        raise RuntimeError(f"DLSPS unavailable: {error}") from error


if __name__ == "__main__":
    main()