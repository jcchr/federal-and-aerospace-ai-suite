# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Validated public configuration shared by the control and detector services."""

from dataclasses import asdict, dataclass
from fractions import Fraction
import math
import re
from urllib.parse import urlsplit
from uuid import UUID


def identifier(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Expected a canonical UUID")
    return value


@dataclass(frozen=True)
class PipelineConfig:
    name: str = "Runway"
    model: str = "yolo26"
    device: str = "CPU"
    airport: str = "KATL"
    source: str = "arcgis"
    input_type: str = "4k"
    input_framerate: str = "unlimited"
    confidence: float = 0.25
    rtsp_uri: str = ""
    usb_device: str = "/dev/video0"
    usb_backend: str = "gstreamer"
    usb_format: str = "mjpeg"
    usb_resolution: str = "640x480"
    usb_framerate: str = "30/1"
    preview_mode: str = "none"

    @classmethod
    def parse(cls, body):
        if not isinstance(body, dict) or set(body) - set(cls.__dataclass_fields__):
            raise ValueError("Unknown pipeline settings")
        config = cls(**body)
        for key, value in asdict(config).items():
            if key != "confidence" and (not isinstance(value, str) or len(value) > 2048):
                raise ValueError(f"Invalid {key}")
        if not 1 <= len(config.name.strip()) <= 64 or any(ord(char) < 32 for char in config.name):
            raise ValueError("name must contain 1-64 printable characters")
        choices = {
            "model": {"yolo11", "yolo26"},
            "source": {"arcgis", "bingmaps", "flsim", "ges", "xplane"},
            "input_type": {"original", "4k", "video", "rtsp", "usb"},
            "preview_mode": {"split", "browser-overlay", "none"},
            "usb_format": {"mjpeg", "raw", "yuyv", "nv12"},
            "usb_backend": {"gstreamer", "ffmpeg"},
        }
        for key, values in choices.items():
            if getattr(config, key) not in values:
                raise ValueError(f"Invalid {key}")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", config.device):
            raise ValueError("Invalid device")
        if not re.fullmatch(r"[A-Z0-9]{4}", config.airport):
            raise ValueError("airport must contain four uppercase letters/digits")
        if (type(config.confidence) not in {int, float} or
                not math.isfinite(config.confidence) or not 0 <= config.confidence <= 1):
            raise ValueError("confidence must be between zero and one")
        if config.input_framerate != "unlimited":
            if not re.fullmatch(r"[1-9][0-9]{0,5}/[1-9][0-9]{0,5}", config.input_framerate):
                raise ValueError("Invalid input_framerate")
            if Fraction(config.input_framerate) > 240:
                raise ValueError("Paced input is limited to 240 fps")
        if not re.fullmatch(r"/dev/video(?:0|[1-9][0-9]{0,3})", config.usb_device):
            raise ValueError("Invalid USB camera device")
        if not re.fullmatch(r"[1-9][0-9]{0,3}x[1-9][0-9]{0,3}", config.usb_resolution):
            raise ValueError("Invalid USB camera resolution")
        if (not re.fullmatch(r"[1-9][0-9]{0,5}/[1-9][0-9]{0,5}", config.usb_framerate) or
                Fraction(config.usb_framerate) > 240):
            raise ValueError("Invalid USB camera frame rate")
        if config.input_type == "rtsp":
            uri = urlsplit(config.rtsp_uri)
            if (uri.scheme not in {"rtsp", "rtsps"} or not uri.hostname or uri.username or
                    uri.password or uri.fragment or uri.port == 0 or
                    any(char.isspace() or ord(char) < 32 for char in config.rtsp_uri)):
                raise ValueError("rtsp_uri must be a credential-free RTSP URL")
        elif config.rtsp_uri:
            raise ValueError("rtsp_uri is only valid for RTSP input")
        if config.preview_mode == "browser-overlay" and config.input_type not in {"original", "4k"}:
            raise ValueError("Browser overlay requires an image sequence")
        return config

    def json(self):
        return asdict(self)

    def environment(self):
        return {key.upper(): str(value) for key, value in self.json().items()
                if key not in {"name", "preview_mode"}}