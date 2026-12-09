"""Offline contract tests: missing/unsafe files must never report a ready cache."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests" / "lib"))
import bounds  # noqa: E402


SCRIPT = Path(__file__).resolve().parents[1] / "validate_model_cache.py"
REVISION = "a" * 40


class ModelCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name) / "hub"
        self.repo = self.cache / "models--example--model"
        self.snapshot = self.repo / "snapshots" / REVISION
        self.snapshot.mkdir(parents=True)
        self.blobs = self.repo / "blobs"
        self.blobs.mkdir()
        (self.blobs / "config").write_text('{"model_type": "example"}')
        (self.snapshot / "config.json").symlink_to("../../blobs/config")

    def run_validator(self, *extra, success=True):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--json",
                "--cache-dir",
                str(self.cache),
                "--repo-id",
                "example/model",
                "--revision",
                REVISION,
                "--require-file",
                "config.json",
                *extra,
            ],
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr + result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["ok"], success)
        self.assertEqual(payload["schema_version"], 1)
        return payload

    def test_pinned_symlink_snapshot_is_readable(self):
        result = self.run_validator()
        self.assertEqual(result["snapshot_path"], str(self.snapshot))
        self.assertEqual(result["checked_files"], ["config.json"])

    def validate(self, repo_id="example/model", revision=REVISION, files=("config.json",)):
        sys.path.insert(0, str(SCRIPT.parent))
        import validate_model_cache

        return validate_model_cache.validate(str(self.cache), repo_id, revision, list(files))

    def test_each_input_check_refuses_even_where_the_file_exists(self):
        # Every bad input below would resolve to a real, readable file: only the input
        # check stands between it and a "ready" verdict, so each must be the reason.
        (self.repo / "snapshots" / "main").mkdir()
        (self.repo / "snapshots" / "main" / "config.json").write_text("{}")
        (self.repo / "snapshots" / "config.json").write_text("{}")
        (self.cache / "models--model").mkdir()
        (self.cache / "models--model" / "snapshots").mkdir()
        (self.cache / "models--model" / "snapshots" / REVISION).mkdir()
        (self.cache / "models--model" / "snapshots" / REVISION / "config.json").write_text("{}")
        cases = (
            ({"revision": "main"}, "revision must be a full"),
            ({"files": ("../config.json",)}, "normalized relative paths"),
            ({"repo_id": "example/../model"}, "repo_id must be"),
        )
        for kwargs, reason in cases:
            with self.subTest(**kwargs):
                result = self.validate(**kwargs)
                self.assertFalse(result["ok"])
                self.assertTrue(any(reason in e for e in result["errors"]), result["errors"])

    def test_a_check_that_does_not_finish_fails_with_the_reason(self):
        sys.path.insert(0, str(SCRIPT.parent))
        from unittest import mock

        import validate_model_cache

        real = subprocess.Popen
        hang = [sys.executable, "-c", "import time; time.sleep(30)"]
        with mock.patch.object(validate_model_cache.subprocess, "Popen", lambda cmd, **kw: real(hang, **kw)):
            result = validate_model_cache.validate(
                str(self.cache), "example/model", REVISION, ["config.json"], 1
            )
        self.assertFalse(result["ok"])
        self.assertIn("did not finish", result["errors"][0])

    def test_every_validator_reads_the_cache_bounded(self):
        """validate_vllm, validate_finetune and validate_user_paths called the check in
        their own process, where a hung mount hung them for good."""
        import ast
        from unittest import mock

        sys.path.insert(0, str(SCRIPT.parent))
        import validate_model_cache

        for name in ("validate_vllm.py", "validate_finetune.py", "validate_user_paths.py"):
            tree = ast.parse((SCRIPT.parent / name).read_text())
            used = {
                (a.name if isinstance(n, ast.ImportFrom) else f"{n.value.id}.{n.attr}")
                for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module == "validate_model_cache"
                for a in n.names
            } | {
                f"{n.value.id}.{n.attr}"
                for n in ast.walk(tree)
                if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name)
                and n.value.id == "validate_model_cache"
            }
            with self.subTest(name):
                self.assertTrue(used, "it reads the cache")
                self.assertLessEqual(used, {"validate", "validate_model_cache.validate"})
        args = []
        real = subprocess.Popen

        def spy(cmd, **kw):
            args.append(cmd)
            return real(cmd, **kw)

        with mock.patch.object(validate_model_cache.subprocess, "Popen", spy):
            result = validate_model_cache.validate(
                str(self.cache), "example/model", REVISION, ["config.json"]
            )
        self.assertTrue(result["ok"], result)
        self.assertIn("--_worker", args[0], "the check runs in a child")

    def test_direct_files_supported(self):
        (self.snapshot / "weights.safetensors").write_bytes(b"weights")
        self.run_validator("--require-file", "weights.safetensors")

    def test_shared_blob_store_supported(self):
        shared = self.cache / "blobs"
        shared.mkdir()
        (shared / "data").write_bytes(b"shared")
        (self.blobs / "config").unlink()
        (self.blobs / "config").symlink_to("../../blobs/data")
        self.run_validator()

    def test_missing_required_weight_fails(self):
        self.run_validator("--require-file", "weights.safetensors", success=False)

    def test_broken_blob_link_fails(self):
        (self.blobs / "config").unlink()
        self.run_validator(success=False)

    def test_empty_required_file_fails(self):
        (self.blobs / "config").write_bytes(b"")
        self.run_validator(success=False)

    def test_unreadable_blob_fails(self):
        if os.geteuid() == 0:
            self.skipTest("root bypasses file permissions")
        (self.blobs / "config").chmod(0)
        self.run_validator(success=False)

    def test_mutable_revision_rejected(self):
        self.run_validator("--revision", "main", success=False)

    def test_absent_revision_rejected(self):
        self.run_validator("--revision", "b" * 40, success=False)

    def test_repo_traversal_rejected(self):
        self.run_validator("--repo-id", "../model", success=False)

    def test_file_traversal_rejected(self):
        self.run_validator("--require-file", "../config.json", success=False)

    def test_absolute_file_rejected(self):
        self.run_validator("--require-file", "/etc/passwd", success=False)

    def test_external_blob_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.write_text("not cache data")
        (self.blobs / "config").unlink()
        (self.blobs / "config").symlink_to(outside)
        self.run_validator(success=False)

    def test_external_snapshot_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "config.json").write_text("not a snapshot")
        (self.snapshot / "config.json").unlink()
        self.snapshot.rmdir()
        self.snapshot.symlink_to(outside, target_is_directory=True)
        self.run_validator(success=False)

    def test_directory_not_a_file(self):
        (self.snapshot / "folder").mkdir()
        self.run_validator("--require-file", "folder", success=False)

    def test_fifo_rejected_without_blocking(self):
        os.mkfifo(self.snapshot / "fifo")
        self.run_validator("--require-file", "fifo", success=False)

    def test_nested_file_supported(self):
        (self.snapshot / "sub").mkdir()
        (self.snapshot / "sub" / "weights").write_bytes(b"weights")
        self.run_validator("--require-file", "sub/weights")

    def test_read_only_cache_not_modified(self):
        before = {str(p): p.lstat().st_mtime_ns for p in self.cache.rglob("*")}
        self.cache.chmod(0o550)
        self.addCleanup(self.cache.chmod, 0o750)
        self.run_validator()
        after = {str(p): p.lstat().st_mtime_ns for p in self.cache.rglob("*")}
        self.assertEqual(before, after)

    def test_missing_cache_not_created(self):
        missing = Path(self.temp.name) / "missing"
        self.run_validator("--cache-dir", str(missing), success=False)
        self.assertFalse(missing.exists())

    def test_required_files_cannot_be_omitted(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--cache-dir",
                str(self.cache),
                "--repo-id",
                "example/model",
                "--revision",
                REVISION,
            ],
            capture_output=True,
            text=True,
            timeout=bounds.CHILD,
        )
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
