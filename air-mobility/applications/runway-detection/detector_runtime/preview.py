# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Bounded annotated JPEG output for the optional, leaky preview branch."""

import importlib
import json
import logging
from pathlib import Path
import shutil
import time
from uuid import UUID


class PreviewWriter:
    def __init__(self, root, pipeline_id, run_id):
        self.pipeline_id = str(UUID(pipeline_id))
        self.run_id = str(UUID(run_id))
        self.directory = Path(root) / self.pipeline_id / self.run_id
        self.started = False
        self.last = float("-inf")
        self.sequence = 0
        self.cv2 = importlib.import_module("cv2")

    def process(self, frame):
        now = time.monotonic()
        if now - self.last < 0.05:
            return True
        self.last = now
        self.sequence += 1
        with frame.data() as pixels:
            height, width = pixels.shape[:2]
            if width > 960:
                pixels = self.cv2.resize(pixels, (960, max(1, round(height * 960 / width))))
            success, encoded = self.cv2.imencode(".jpg", pixels, [self.cv2.IMWRITE_JPEG_QUALITY, 80])
        if not success:
            raise RuntimeError("Preview JPEG encoding failed")
        filename = f"{self.sequence:020d}.jpg"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if not self.started:
                for previous in self.directory.parent.iterdir():
                    if previous != self.directory and previous.is_dir() and not previous.is_symlink():
                        shutil.rmtree(previous)
                self.started = True
            for expired in sorted(self.directory.glob("*.jpg"))[:-19]:
                expired.unlink(missing_ok=True)
            temporary = self.directory / "frame.tmp"
            temporary.write_bytes(encoded.tobytes())
            temporary.replace(self.directory / filename)
            latest = {"preview_id": f"{self.pipeline_id}/{self.run_id}/{filename}",
                      "pipeline_id": self.pipeline_id, "run_id": self.run_id,
                      "sequence": self.sequence, "created": time.time()}
            temporary = self.directory / "latest.tmp"
            temporary.write_text(json.dumps(latest))
            temporary.replace(self.directory / "latest.json")
        except OSError:
            logging.getLogger(__name__).warning("Preview storage unavailable; skipping JPEG")
        return True