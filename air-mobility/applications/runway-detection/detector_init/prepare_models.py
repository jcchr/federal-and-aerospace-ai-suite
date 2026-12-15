# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Download LARD V2 checkpoints and prepare verified OpenVINO models.

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


REVISION = "396782a6f1df5e264ea37e60d643a99d0ab945d5"
CHECKPOINTS = {
    "yolo11": "yolo_v11_models/LARD_03_FULL_segN_Color_s1024_AdamW_p_20_batch64_best.pt",
    "yolo26": "yolo_v26_models/yolov26detect_IN_AND_EXTENDED_ODD_best.pt",
}
ROOT = Path(os.environ.get("MODEL_ROOT", "/models"))


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_cache():
    """Verify the pinned revision and checksums for required model artifacts."""
    try:
        manifest = json.loads((ROOT / "manifest.json").read_text())
        return (manifest["revision"] == REVISION and
                all((ROOT / name).is_file() and sha256(ROOT / name) == digest
                    for name, digest in manifest["files"].items()) and
                all(f"{name}/model.xml" in manifest["files"] and
                    f"{name}/model.bin" in manifest["files"] and
                    f"{name}/metadata.yaml" in manifest["files"] for name in CHECKPOINTS))
    except (OSError, KeyError, ValueError, TypeError):
        return False


def main():
    """Fetch pinned checkpoints, export models, and record their checksums."""
    ROOT.mkdir(parents=True, exist_ok=True)
    if valid_cache():
        print("Using verified cached models")
        return
    with tempfile.TemporaryDirectory(prefix="prepare-", dir=ROOT) as temporary:
        work = Path(temporary)
        repo = work / "lard"
        subprocess.run(["git", "init", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/deel-ai-papers/Yolo_models_LARD_V2.git"], check=True)
        subprocess.run(["git", "-C", str(repo), "fetch", "--depth", "1", "origin", REVISION], check=True)
        subprocess.run(["git", "-C", str(repo), "checkout", "--detach", "FETCH_HEAD"], check=True, env={**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"})
        subprocess.run(["git", "-C", str(repo), "lfs", "pull", "--include", ",".join(CHECKPOINTS.values())], check=True)
        artifacts = work / "artifacts"
        artifacts.mkdir()
        shutil.copyfile(repo / "LICENSE", artifacts / "LICENSE.LARD_V2_models")
        for name, checkpoint in CHECKPOINTS.items():
            model_path = repo / checkpoint
            output = artifacts / name
            output.mkdir()
            subprocess.run(["python", "/opt/download_ultralytics_models.py", "--model", str(model_path), "--outdir", str(output), "--half"], check=True)
            exported = output / (model_path.stem + ".xml")
            if name == "yolo26":
                # The YOLO26 model requires a fixed input shape for inference.
                import openvino as ov
                model = ov.Core().read_model(str(exported))
                model.reshape([1, 3, 1024, 1024])
                ov.save_model(model, str(output / "model.xml"), compress_to_fp16=False)
                exported.unlink()
                exported.with_suffix(".bin").unlink()
            else:
                exported.rename(output / "model.xml")
                exported.with_suffix(".bin").rename(output / "model.bin")
        files = {str(path.relative_to(artifacts)): sha256(path) for path in artifacts.rglob("*") if path.is_file()}
        for name in CHECKPOINTS:
            for filename in ("model.xml", "model.bin", "metadata.yaml"):
                if f"{name}/{filename}" not in files:
                    raise ValueError(f"Missing exported artifact: {name}/{filename}")
        manifest = {"revision": REVISION, "precision": "FP16", "files": files}
        for path in artifacts.iterdir():
            destination = ROOT / path.name
            if destination.is_dir():
                shutil.rmtree(destination)
            elif destination.exists():
                destination.unlink()
            path.rename(destination)
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        (work / "manifest.json").replace(ROOT / "manifest.json")
    print("Prepared and verified models")


if __name__ == "__main__":
    main()