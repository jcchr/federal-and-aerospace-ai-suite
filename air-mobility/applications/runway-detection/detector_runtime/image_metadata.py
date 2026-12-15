# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Attach source-image identity to converted image-sequence results."""

from fractions import Fraction
import json
from pathlib import Path


class ImageMetadata:
    def __init__(self, manifest, input_type="4k", framerate="1/1"):
        manifest = Path(manifest)
        names = json.loads(manifest.read_text())["images"]
        if (not isinstance(names, list) or not names or
                any(not isinstance(name, str) or not name or Path(name).name != name or
                    name in {".", ".."} or "\\" in name or
                    any(ord(character) < 32 for character in name) for name in names)):
            raise ValueError("Image manifest must contain nonempty image filenames")
        if input_type not in {"original", "4k"}:
            raise ValueError("Image identity requires original or 4k input")
        self.rate = Fraction(framerate)
        if self.rate <= 0:
            raise ValueError("Image identity requires a positive framerate")
        self.duration = 1_000_000_000 * self.rate.denominator // self.rate.numerator
        if self.duration < 1:
            raise ValueError("Image identity requires a frame duration of at least one nanosecond")
        folder = "original" if input_type == "original" else "4K"
        self.images = [
            (Path(folder) / (name if input_type == "original" else Path(name).stem + ".jpg")).as_posix()
            for name in names
        ]

    def process(self, frame):
        for message in frame.messages():
            payload = json.loads(message)
            timestamp = payload.get("timestamp")
            if type(timestamp) is not int or timestamp < 0:
                raise ValueError("Image result requires a nonnegative source PTS")
            sequence, remainder = divmod(timestamp, self.duration)
            if remainder:
                raise ValueError("Image result PTS does not match the source framerate")
            payload["image_id"] = self.images[sequence % len(self.images)]
            frame.remove_message(message)
            frame.add_message(json.dumps(payload))
        return True