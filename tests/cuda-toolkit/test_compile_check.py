"""roles/nvidia_cuda_toolkit/files/cuda-compile-check.py: what it runs and how it judges."""

import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "cuda_compile_check", ROOT / "roles/nvidia_cuda_toolkit/files/cuda-compile-check.py"
)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


class Command(unittest.TestCase):
    def test_a_user_line_loading_the_module_then_plain_nvcc(self):
        line = cc.command("cuda/11.8")
        self.assertTrue(line.startswith("module load cuda/11.8 && nvcc -o check check.cu"))
        self.assertIn("module use /tmp/m && module load", cc.command("cuda/11.8", "/tmp/m"))
        self.assertIn("'cuda/x y'", cc.command("cuda/x y"))


class Judge(unittest.TestCase):
    def run_main(self, results):
        def fake_run(module, workdir, user, module_path=""):
            ok = results[module]
            if ok:
                Path(workdir, "check").write_text("")
            return subprocess.CompletedProcess(
                [], 0 if ok else 1, "nvcc=/x ccbin= prepend=\n", "" if ok else "error"
            )

        with (
            mock.patch.object(cc, "run", fake_run),
            mock.patch("sys.argv", ["x", "--modules", ",".join(results)]),
            mock.patch("builtins.print"),
        ):
            return cc.main()

    def test_every_module_must_build(self):
        self.assertEqual(self.run_main({"cuda/12.4": True, "cuda/13.0": True}), 0)
        self.assertEqual(self.run_main({"cuda/11.8": False, "cuda/13.0": True}), 1)


if __name__ == "__main__":
    unittest.main()
