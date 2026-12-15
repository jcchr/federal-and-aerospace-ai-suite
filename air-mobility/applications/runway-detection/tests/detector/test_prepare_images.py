# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
# Test demo image downloads, caching, conversion, and cleanup.

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("prepare_images", Path(__file__).parents[2] / "detector_init" / "prepare_images.py")
prepare_images = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare_images)


class PrepareImagesTests(unittest.TestCase):
    def test_model_license_confirmation_requires_explicit_acceptance(self):
        makefile_dir = Path(__file__).resolve().parents[2] / "detector_app"
        result = subprocess.run(["make", "-C", str(makefile_dir), "model-license"],
                                input="n\n", capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AGPL-3.0", result.stdout)
        self.assertIn("No AGPL-licensed models were downloaded", result.stderr)

        accepted = subprocess.run(["make", "-C", str(makefile_dir), "model-license",
                                   "MODEL_LICENSE_ACCEPTED=1"],
                                  capture_output=True, text=True, check=False)
        self.assertEqual(accepted.returncode, 0)

    @staticmethod
    def fixture_makefile(project):
        source = Path(__file__).parents[2] / "Makefile"
        shutil.copyfile(source, project / "Makefile")
        return project

    def test_selects_unique_sorted_airport_images_and_limit(self):
        metadata = "image;label\nimages/KATL-b.jpg;x\nimages/KJFK-a.jpg;x\nimages/KATL-a.jpg;x\nimages/KATL-a.jpg;x\n"
        self.assertEqual(prepare_images.select_images(metadata, "KATL", 1), ["images/KATL-a.jpg"])
        self.assertEqual(len(prepare_images.select_images(metadata, "KATL", 500)), 2)
        with self.assertRaises(ValueError):
            prepare_images.select_images(metadata, "LFPG", 500)
        with self.assertRaises(ValueError):
            prepare_images.select_images("image\nimages/../KATL-a.jpg\n", "KATL", 500)

    def test_demo_prereq_persists_dataset_selection_for_later_invocations(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            env_file = project / ".env"
            env_file.write_text("KEEP=value\nAIRPORT=KATL\nSOURCE=arcgis\n")
            env = os.environ.copy()
            for name in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEOVERRIDES", "AIRPORT", "SOURCE"):
                env.pop(name, None)
            makefile_dir = Path(__file__).parents[2] / "detector_app"
            command = ["make", "-C", str(makefile_dir), "-o", "images", "demo-prereq",
                       f"ROOT={project}", "AIRPORT=KJFK", "SOURCE=bingmaps"]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            self.assertEqual(env_file.read_text(), "KEEP=value\nAIRPORT=KJFK\nSOURCE=bingmaps\n")

            command = ["make", "-C", str(makefile_dir), "-o", "images", "demo-prereq", f"ROOT={project}"]
            result = subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            self.assertIn("KJFK/bingmaps", result.stdout)
            self.assertEqual(env_file.read_text(), "KEEP=value\nAIRPORT=KJFK\nSOURCE=bingmaps\n")

    def test_download_cache_and_rebuild_after_corruption(self):
        metadata = b"image;label\nimages/KATL-a.jpg;x\nimages/KJFK-a.jpg;x\nimages/KATL-b.jpg;x\n"
        urls = []

        def download(url, timeout):
            urls.append(url)
            return io.BytesIO(metadata if url.endswith(".csv") else b"\xff\xd8\xfffake")

        def convert(originals, output, names):
            for name in names:
                (output / (Path(name).stem + ".jpg")).write_bytes((originals / name).read_bytes() + b"4k")

        def video(frames, output):
            output.write_bytes(b"video")

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "IMAGE_ROOT": temporary, "AIRPORT": "katl", "SOURCE": "ARCGIS", "IMAGE_COUNT": "1"
        }), patch.object(prepare_images, "urlopen", side_effect=download), \
             patch.object(prepare_images, "make_4k", side_effect=convert), \
             patch.object(prepare_images, "make_video", side_effect=video):
            prepare_images.main()
            destination = Path(temporary)
            manifest = json.loads((destination / "manifest.json").read_text())
            self.assertEqual(manifest["images"], ["KATL-a.jpg"])
            self.assertEqual(len(urls), 2)
            self.assertTrue(urls[0].endswith("metadata_arcgis_test.csv"))
            prepare_images.main()
            self.assertEqual(len(urls), 2)
            (destination / "4K" / "KATL-a.jpg").write_bytes(b"corrupt")
            prepare_images.main()
            self.assertEqual(len(urls), 4)
            self.assertTrue(prepare_images.valid_cache(destination, "KATL", "arcgis", 1))

    def test_gpu_failure_falls_back_to_cpu_without_stale_frames(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            originals = root / "original"
            frames = root / "4K"
            originals.mkdir()
            frames.mkdir()
            (originals / "one.jpg").write_bytes(b"jpeg")
            real_glob = Path.glob
            calls = []

            def glob(path, pattern):
                if path == Path("/dev/dri"):
                    return iter([Path("/dev/dri/renderD128")])
                return real_glob(path, pattern)

            def run(command, check):
                calls.append(command)
                if "-vaapi_device" in command:
                    if "scale_vaapi" in " ".join(command):
                        Path(command[-1].replace("%06d", "000001")).write_bytes(b"partial")
                    raise subprocess.CalledProcessError(1, command)
                if "-q:v" in command:
                    output = Path(command[-1].replace("%06d", "000000"))
                    self.assertFalse(output.with_name("000001.jpg").exists())
                    output.write_bytes(b"cpu-frame")

            with patch.object(Path, "glob", glob), patch.object(prepare_images.subprocess, "run", side_effect=run):
                prepare_images.make_4k(originals, frames, ["one.jpg"])
                prepare_images.make_video(frames, root / "video.mp4")
            self.assertEqual((frames / "one.jpg").read_bytes(), b"cpu-frame")
            self.assertEqual(len(calls), 4)
            self.assertIn("scale_vaapi", " ".join(calls[0]))
            self.assertIn("scale=3840:2160", " ".join(calls[1]))
            self.assertIn("h264_vaapi", calls[2])
            self.assertIn("libx264", calls[3])

    def test_gpu_success_uses_vaapi_for_both_steps(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            originals = root / "original"
            frames = root / "4K"
            originals.mkdir()
            frames.mkdir()
            (originals / "one.jpg").write_bytes(b"jpeg")
            real_glob = Path.glob
            calls = []

            def glob(path, pattern):
                if path == Path("/dev/dri"):
                    return iter([Path("/dev/dri/renderD128")])
                return real_glob(path, pattern)

            def run(command, check):
                calls.append(command)
                if "-q:v" in command:
                    Path(command[-1].replace("%06d", "000000")).write_bytes(b"gpu-frame")

            with patch.object(Path, "glob", glob), patch.object(prepare_images.subprocess, "run", side_effect=run):
                prepare_images.make_4k(originals, frames, ["one.jpg"])
                prepare_images.make_video(frames, root / "video.mp4")
            self.assertEqual((frames / "one.jpg").read_bytes(), b"gpu-frame")
            self.assertEqual(len(calls), 2)
            self.assertIn("scale_vaapi", " ".join(calls[0]))
            self.assertIn("h264_vaapi", calls[1])

    def test_media_integration_uses_container_when_host_tools_are_missing(self):
        for missing in ({"ffmpeg"}, {"ffprobe"}, {"ffmpeg", "ffprobe"}):
            with self.subTest(missing=missing), patch.dict(os.environ, {"INIT_IMAGE": "runway-init:local"}), \
                 patch.object(shutil, "which", side_effect=lambda tool: None if tool in missing else "/usr/bin/" + tool), \
                 patch.object(subprocess, "run") as run:
                self.test_end_to_end_and_failed_download_preserves_previous_output()
            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertIn("--pull=never", command)
            self.assertIn("--network", command)
            self.assertIn("none", command)
            self.assertIn("runway-init:local", command)
            self.assertIn("test_end_to_end_and_failed_download_preserves_previous_output", command)

    def test_media_integration_reports_missing_container(self):
        with patch.object(shutil, "which", return_value=None), \
             patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "docker")), \
             self.assertRaisesRegex(RuntimeError, "make prereq"):
            self.test_end_to_end_and_failed_download_preserves_previous_output()

    def test_end_to_end_and_failed_download_preserves_previous_output(self):
        if not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")):
            project = Path(__file__).resolve().parents[2]
            command = ["bash", str(project / "detector_scripts" / "docker.sh"), "run", "--rm", "--pull=never",
                       "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
                       "-e", "PYTHONDONTWRITEBYTECODE=1", "-v", f"{project}:/workspace:ro",
                       "-w", "/workspace", "--entrypoint", "python3", os.environ.get("INIT_IMAGE", "runway-init:local"),
                       "-m", "unittest", "discover", "-s", "tests/detector", "-p", "test_prepare_images.py", "-k",
                       "test_end_to_end_and_failed_download_preserves_previous_output"]
            try:
                subprocess.run(command, cwd=project, check=True)
            except (FileNotFoundError, subprocess.CalledProcessError) as error:
                raise RuntimeError("Containerized media integration test failed; check its output and ensure the local preparation image exists (make prereq)") from error
            return
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "IMAGE_ROOT": temporary, "AIRPORT": "KATL", "SOURCE": "arcgis", "IMAGE_COUNT": "2", "DOWNLOAD_RETRIES": "0"
        }):
            root = Path(temporary)
            source = root / "source.jpg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=c=red:s=64x64", "-frames:v", "1", "-threads", "1", str(source)], check=True)
            jpeg = source.read_bytes()
            metadata = b"image\nimages/KATL-001.jpg\nimages/KATL-002.jpg\n"
            with patch.object(prepare_images, "urlopen", side_effect=lambda url, timeout:
                              io.BytesIO(metadata if url.endswith(".csv") else jpeg)):
                prepare_images.main()
            destination = root
            video = destination / "video" / "runway.mp4"
            before = prepare_images.sha256(video)
            self.assertTrue(prepare_images.valid_cache(destination, "KATL", "arcgis", 2))
            result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                                     "-show_entries", "stream=width,height,r_frame_rate,nb_read_frames", "-of", "json", str(video)],
                                    check=True, capture_output=True, text=True)
            stream = json.loads(result.stdout)["streams"][0]
            self.assertEqual((stream["width"], stream["height"], stream["r_frame_rate"], stream["nb_read_frames"]),
                             (3840, 2160, "30/1", "2"))
            os.environ["IMAGE_COUNT"] = "3"
            with patch.object(prepare_images, "urlopen", side_effect=[io.BytesIO(metadata), OSError("offline")]):
                with self.assertRaises(OSError):
                    prepare_images.main()
            self.assertEqual(prepare_images.sha256(video), before)
            with patch.object(prepare_images, "urlopen", side_effect=lambda url, timeout:
                              io.BytesIO(metadata if url.endswith(".csv") else jpeg)), \
                 patch.object(prepare_images, "make_4k", side_effect=RuntimeError("conversion failed")):
                with self.assertRaises(RuntimeError):
                    prepare_images.main()
            self.assertEqual(prepare_images.sha256(video), before)

    def test_downloads_complete_before_conversion(self):
        metadata = b"image\nimages/KATL-001.jpg\nimages/KATL-002.jpg\n"
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {
            "IMAGE_ROOT": temporary, "AIRPORT": "KATL", "SOURCE": "arcgis", "IMAGE_COUNT": "2", "DOWNLOAD_RETRIES": "0"
        }), patch.object(prepare_images, "urlopen", side_effect=[
            io.BytesIO(metadata), io.BytesIO(b"\xff\xd8\xffimage"), OSError("offline")
        ]), patch.object(prepare_images, "make_4k") as convert:
            with self.assertRaises(OSError):
                prepare_images.main()
            convert.assert_not_called()

    def test_image_download_retries_then_succeeds(self):
        jpeg = b"\xff\xd8\xffimage"
        with patch.object(prepare_images, "urlopen", side_effect=[OSError("offline"), io.BytesIO(jpeg)]) as request, \
             patch.object(prepare_images.time, "sleep") as sleep:
            self.assertEqual(prepare_images.download_image("images/KATL.jpg", 3), jpeg)
            self.assertEqual(request.call_count, 2)
            sleep.assert_called_once_with(1)

    def test_image_download_retries_exhausted(self):
        with patch.object(prepare_images, "urlopen", side_effect=OSError("offline")) as request, \
             patch.object(prepare_images.time, "sleep") as sleep:
            with self.assertRaisesRegex(OSError, "offline"):
                prepare_images.download_image("images/KATL.jpg", 3)
            self.assertEqual(request.call_count, 4)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4])

    def test_clean_removes_generated_artifacts_without_touching_other_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            project.mkdir()
            for name in ("data/models", "data/images", ".venv", "venv", "detector_runtime/__pycache__"):
                path = project / name
                path.mkdir(parents=True)
                (path / "generated").write_text("artifact")
            (project / "data" / "generated").write_text("artifact")
            (project / ".env").write_text("settings")
            (project / "keep.txt").write_text("keep")
            offline_bin = Path(temporary) / "offline-bin"
            offline_bin.mkdir()
            for name in ("docker", "curl", "wget"):
                tool = offline_bin / name
                tool.write_text("#!/bin/sh\nexit 99\n")
                tool.chmod(0o755)
            env = os.environ.copy()
            for name in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEOVERRIDES", "DATA_DIR", "MODEL_DIR", "IMAGE_DIR"):
                env.pop(name, None)
            env["PATH"] = f"{offline_bin}:{env['PATH']}"
            command = ["make", "-C", str(self.fixture_makefile(project)), "clean"]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            for name in ("data", "data/models", "data/images", "detector_runtime/__pycache__", ".env"):
                self.assertFalse((project / name).exists(), name)
            for name in (".venv", "venv"):
                self.assertEqual((project / name / "generated").read_text(), "artifact")
            self.assertEqual((project / "keep.txt").read_text(), "keep")
            (project / ".venv" / "generated").unlink()
            (project / ".venv").rmdir()
            (project / ".venv").symlink_to(project / "data", target_is_directory=True)
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            self.assertTrue((project / ".venv").is_symlink())
            self.assertFalse((project / "data").exists())

    def test_clean_rejects_unsafe_paths_before_removing_anything(self):
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            project.mkdir()
            images = project / "images"
            images.mkdir()
            (images / "keep").write_text("keep")
            models = project / "models"
            models.mkdir()
            (models / "keep").write_text("keep")
            env = os.environ.copy()
            for name in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEOVERRIDES", "DATA_DIR", "MODEL_DIR", "IMAGE_DIR"):
                env.pop(name, None)
            command = ["make", "-C", str(self.fixture_makefile(project)), "clean"]
            for unsafe in ("/", str(project), str(Path(temporary))):
                with self.subTest(path=unsafe):
                    result = subprocess.run(command + [f"MODEL_DIR={unsafe}"], env=env, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue((images / "keep").is_file())
                    result = subprocess.run(command + ["IMAGE_DIR=/"], env=env, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue((models / "keep").is_file())
            protected = project / "detector_runtime"
            protected.mkdir()
            (protected / "source.py").write_text("source")
            linked = project / "linked"
            linked.symlink_to(protected, target_is_directory=True)
            (project / ".env").mkdir()
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((images / "keep").is_file())
            (project / ".env").rmdir()
            for unsafe in (str(linked), str(linked / "models")):
                with self.subTest(path=unsafe):
                    result = subprocess.run(command + [f"MODEL_DIR={unsafe}"], env=env, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue((images / "keep").is_file())
                    self.assertTrue((protected / "source.py").is_file())

    def test_clean_removes_configured_artifact_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = root / "project"
            project.mkdir()
            models = root / "custom-models"
            images = root / "custom-images"
            for path in (models, images):
                path.mkdir()
                (path / "generated").write_text("artifact")
            (project / "keep.txt").write_text("keep")
            env = os.environ.copy()
            for name in ("MAKEFLAGS", "MFLAGS", "GNUMAKEFLAGS", "MAKEOVERRIDES", "DATA_DIR", "MODEL_DIR", "IMAGE_DIR"):
                env.pop(name, None)
            command = ["make", "-C", str(self.fixture_makefile(project)),
                       "clean", f"MODEL_DIR={models}", f"IMAGE_DIR={images}"]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            self.assertFalse(models.exists())
            self.assertFalse(images.exists())
            self.assertEqual((project / "keep.txt").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()