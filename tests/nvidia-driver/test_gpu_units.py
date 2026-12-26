"""A node image every node boots holds the GPU stack's units on its CPU nodes too: each
that runs an NVIDIA program starts only where the host has a GPU
(deepops_nvidia_gpu_condition). The power cap's had no such condition, so on every CPU
node of such an image it failed at boot, and a deploy of the cap stopped there
(2026-12-26)."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import condition, load, render, role_variables  # noqa: E402
from repo_scan import tracked  # noqa: E402

RUNS = re.compile(r"^\s*ExecStart=/usr/bin/(?:nvidia-smi|nvidia-persistenced|nv-hostengine)\b", re.M)
SKIPS = "ExecCondition={{ deepops_nvidia_gpu_condition | systemd_exec_line }}"
PRESENT = "roles/nvidia_power_limit/tasks/present.yml"


def flat(tasks):
    for task in tasks:
        yield task
        yield from flat(task.get("block", []))


def task(name):
    return next(t for t in flat(load(PRESENT)) if t.get("name") == name)


def host(gpus, **more):
    facts = {"ansible_local": {"gpus": {"count": gpus}}, "os_family": "RedHat"}
    return {**role_variables("nvidia_power_limit"), "ansible_facts": facts, "nvidia_power_limit_watts": 450, **more}  # fmt: skip


class GpuUnits(unittest.TestCase):
    def test_a_unit_that_runs_an_nvidia_program_asks_for_a_gpu(self):
        found = {}
        for path in tracked("roles/*/tasks/*.yml", "roles/*/templates/*"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if RUNS.search(text):
                found[path.relative_to(ROOT).parts[1]] = SKIPS in text
        self.assertLessEqual({"nvidia_driver", "nvidia_dcgm", "nvidia_power_limit"}, set(found))
        self.assertEqual([role for role, skips in sorted(found.items()) if not skips], [])

    def test_a_host_without_a_gpu_has_nothing_to_cap(self):
        target = task("Decide this node's cap")["set_fact"]["nvidia_power_limit_target"]
        self.assertEqual(str(render(target, host(0))), "")
        self.assertEqual(str(render(target, host(8))), "450")
        needs = task("Require nvidia-smi where a power limit may apply")["when"]
        for gpus, refused in ((0, False), (8, True)):
            values = host(gpus, nvidia_power_limit_smi={"rc": 1}, ansible_check_mode=False,
                          _gpus=gpus)  # fmt: skip
            self.assertEqual(condition(needs, values), refused, f"{gpus} GPUs")


if __name__ == "__main__":
    unittest.main()
