# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Download LARD V2 demo images and prepare 4K frames and a video.

import csv
import hashlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import time
from urllib.parse import quote
from urllib.request import urlopen


REVISION = "6c5a3818f491395f2b055d6d491d264574a280a1"
BASE = f"https://huggingface.co/datasets/DEEL-AI/LARD_V2/resolve/{REVISION}/"
SOURCES = {"arcgis", "bingmaps", "flsim", "ges", "xplane"}
FORMAT_VERSION = 1


def download_image(name, retries):
    """Download a JPEG with bounded exponential-backoff retries."""
    for attempt in range(retries + 1):
        try:
            with urlopen(BASE + quote(name, safe="/"), timeout=60) as response:
                data = response.read()
            if not data.startswith(b"\xff\xd8\xff"):
                raise ValueError(f"Not a JPEG image: {name}")
            return data
        except (OSError, HTTPException, ValueError) as error:
            if attempt == retries:
                raise
            delay = min(2 ** attempt, 8)
            print(f"Download failed for {name}: {error}; retry {attempt + 1}/{retries} in {delay}s", flush=True)
            time.sleep(delay)


def select_images(metadata, airport, limit):
    """Select unique airport images while rejecting unsafe or colliding paths."""
    names = set()
    for row in csv.DictReader(io.StringIO(metadata), delimiter=";"):
        name = row["image"]
        path = PurePosixPath(name)
        if not name.startswith("images/") or ".." in path.parts or path.suffix.lower() not in {".jpg", ".jpeg"}:
            raise ValueError(f"Unsupported image path: {name}")
        if path.name.upper().startswith(airport):
            names.add(name)
    selected = sorted(names)[:limit]
    if not selected:
        raise ValueError(f"No test images found for airport {airport}")
    originals = [PurePosixPath(name).name for name in selected]
    converted = [Path(name).stem + ".jpg" for name in originals]
    if len(set(originals)) != len(originals) or len(set(converted)) != len(converted):
        raise ValueError("Selected image filenames are not unique")
    return selected


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_cache(destination, airport, source, limit):
    """Verify the manifest and checksums for every expected demo artifact."""
    try:
        manifest = json.loads((destination / "manifest.json").read_text())
        if (manifest["revision"], manifest["format_version"], manifest["airport"],
                manifest["source"], manifest["limit"]) != (REVISION, FORMAT_VERSION, airport, source, limit):
            return False
        names = manifest["images"]
        if not isinstance(names, list) or not 1 <= len(names) <= limit:
            return False
        if any(not isinstance(name, str) or Path(name).name != name or
               not name.upper().startswith(airport) or Path(name).suffix.lower() not in {".jpg", ".jpeg"}
               for name in names):
            return False
        files = {f"original/{name}" for name in names}
        files.update(f"4K/{Path(name).stem}.jpg" for name in names)
        files.add("video/runway.mp4")
        checksums = manifest["files"]
        return (set(checksums) == files and all((destination / name).is_file() and
                sha256(destination / name) == checksums[name] for name in files))
    except (OSError, KeyError, ValueError, TypeError):
        return False


def make_4k(originals, destination, names):
    """Scale and pad images with VAAPI when available, falling back to CPU."""
    with tempfile.TemporaryDirectory(prefix="frames-", dir=destination.parent) as temporary:
        work = Path(temporary)
        inputs = work / "input"
        outputs = work / "output"
        inputs.mkdir()
        outputs.mkdir()
        for index, name in enumerate(names):
            (inputs / f"{index:06d}.jpg").symlink_to((originals / name).resolve())
        common = ["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-y"]
        input_args = ["-start_number", "0", "-i", str(inputs / "%06d.jpg")]
        output_args = ["-fps_mode", "passthrough", "-q:v", "2", "-threads", "1",
                       "-start_number", "0", str(outputs / "%06d.jpg")]
        padding = "pad=3840:2160:(ow-iw)/2:(oh-ih)/2:color=0x727272,setsar=1"
        for device in sorted(Path("/dev/dri").glob("renderD*")):
            try:
                subprocess.run(common + ["-vaapi_device", str(device)] + input_args + [
                    "-vf", "format=nv12,hwupload,scale_vaapi=w=3840:h=2160:"
                           "force_original_aspect_ratio=decrease:force_divisible_by=2,"
                           "hwdownload,format=nv12," + padding,
                ] + output_args, check=True)
                if not all((outputs / f"{index:06d}.jpg").is_file() for index in range(len(names))):
                    raise ValueError("VAAPI conversion did not produce all frames")
                print(f"4K scaling used VAAPI device {device}", flush=True)
                break
            except (subprocess.CalledProcessError, ValueError):
                print(f"VAAPI scaling failed on {device}; trying another device or CPU", flush=True)
                # Discard partial output before retrying with another device or CPU.
                for frame in outputs.glob("*.jpg"):
                    frame.unlink()
        else:
            print("4K scaling using CPU", flush=True)
            subprocess.run(common + input_args + [
                "-vf", "scale=3840:2160:force_original_aspect_ratio=decrease," + padding,
            ] + output_args, check=True)
        for index, name in enumerate(names):
            frame = outputs / f"{index:06d}.jpg"
            if not frame.is_file():
                raise ValueError(f"Missing converted image: {name}")
            frame.rename(destination / (Path(name).stem + ".jpg"))


def make_video(frames, output):
    """Create a video from downloaded frames at 30 fps, using VAAPI or CPU fallback."""
    common = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
    input_args = ["-framerate", "30", "-pattern_type", "glob", "-i", str(frames / "*.jpg")]
    for device in sorted(Path("/dev/dri").glob("renderD*")):
        try:
            subprocess.run(common + ["-vaapi_device", str(device)] + input_args + [
                "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-qp", "23",
                "-movflags", "+faststart", str(output),
            ], check=True)
            print(f"Video encoding used VAAPI device {device}", flush=True)
            break
        except subprocess.CalledProcessError:
            print(f"VAAPI encoding failed on {device}; trying another device or CPU", flush=True)
    else:
        print("Video encoding using CPU", flush=True)
        subprocess.run(common + input_args + [
            "-c:v", "libx264", "-threads", "4", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(output),
        ], check=True)


def main():
    """Prepare artifacts in temporary storage and replace the cache after success."""
    airport = os.environ.get("AIRPORT", "KATL").upper()
    source = os.environ.get("SOURCE", "arcgis").lower()
    limit = int(os.environ.get("IMAGE_COUNT", "500"))
    retries = int(os.environ.get("DOWNLOAD_RETRIES", "3"))
    if not re.fullmatch(r"[A-Z0-9]{4}", airport) or source not in SOURCES or limit < 1 or retries < 0:
        raise ValueError("AIRPORT must be four letters or digits, SOURCE must be a LARD source, IMAGE_COUNT must be positive, and DOWNLOAD_RETRIES must be nonnegative")
    root = Path(os.environ.get("IMAGE_ROOT", "/images"))
    destination = root
    root.mkdir(parents=True, exist_ok=True)
    if valid_cache(destination, airport, source, limit):
        print(f"Using verified cached images: {destination}", flush=True)
        return
    with urlopen(BASE + f"metadata_{source}_test.csv", timeout=60) as response:
        names = select_images(response.read().decode("utf-8-sig"), airport, limit)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as temporary:
        work = Path(temporary)
        artifacts = work / "artifacts"
        for directory in ("original", "4K", "video"):
            (artifacts / directory).mkdir(parents=True)
        originals = []
        for index, name in enumerate(names, 1):
            filename = PurePosixPath(name).name
            original = artifacts / "original" / filename
            original.write_bytes(download_image(name, retries))
            originals.append(filename)
            print(f"Downloaded {index}/{len(names)}: {filename}", flush=True)
        print(f"Converting {len(originals)} images to 4K", flush=True)
        make_4k(artifacts / "original", artifacts / "4K", originals)
        make_video(artifacts / "4K", artifacts / "video" / "runway.mp4")
        files = {str(path.relative_to(artifacts)): sha256(path) for path in artifacts.rglob("*") if path.is_file()}
        manifest = {"revision": REVISION, "format_version": FORMAT_VERSION, "airport": airport,
                    "source": source, "split": "test", "limit": limit, "images": originals, "files": files}
        (artifacts / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        # Replace direct-cache entries while keeping the mounted root in place.
        previous = work / "previous"
        previous.mkdir()
        names_to_install = ("original", "4K", "video", "manifest.json")
        installed = []
        try:
            for name in names_to_install:
                old = destination / name
                if old.exists() or old.is_symlink():
                    old.rename(previous / name)
                new = artifacts / name
                if new.exists() or new.is_symlink():
                    new.rename(destination / name)
                    installed.append(name)
        except OSError:
            for name in installed:
                new = destination / name
                if new.is_dir() and not new.is_symlink():
                    shutil.rmtree(new)
                elif new.exists() or new.is_symlink():
                    new.unlink()
            for name in names_to_install:
                old = previous / name
                if old.exists() or old.is_symlink():
                    old.rename(destination / name)
            raise
    print(f"Prepared {len(names)} images and 4K video in {destination}", flush=True)


if __name__ == "__main__":
    main()