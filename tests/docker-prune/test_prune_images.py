"""roles/docker docker-prune-images: the daily image prune keeps the images deepops'
services run, stopped or not.

`docker image prune --all --filter until=AGE` judges an image by its build time and
removes any no container uses; a service of roles/container_service removes its
container when it stops (`docker run --rm`), so a service stopped at that moment lost
an image built long ago and needed the registry to start again. Neither prune filter
keeps it (`label` reads the image's own labels; a dangling-only prune also removes an
image pulled by digest alone), so the command holds each unit's image with a container
for the prune. Run here against units rendered from the real template and a stand-in
docker that logs its calls."""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402

PRUNE = (ROOT / "roles/docker/templates/docker-prune-images.j2").read_text()
UNIT = (ROOT / "roles/container_service/templates/container.service.j2").read_text()
IMAGE = "prom/prometheus:v3.16.0@sha256:" + "a" * 64
ABSENT = "grafana/grafana:13.3.1@sha256:" + "b" * 64

FAKE = """#!/bin/sh
echo "$*" >> "$LOG"
case "$1 $2" in
  "image inspect") case "$3" in grafana*) exit 1;; esac ;;
  "container ls") [ -f "$STATE" ] && cat "$STATE" ;;
  "container create") [ -n "${FAIL_CREATE:-}" ] && exit 1; echo held >> "$STATE"; echo held ;;
  "container rm") rm -f "$STATE" ;;
esac
exit 0
"""


class PruneImages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        variables = {**role_defaults("deepops_paths"), "ansible_managed": "managed"}
        self.label = variables["deepops_container_label"]
        (self.dir / "prune").write_text(render(PRUNE, variables))
        (self.dir / "bin").mkdir()
        (self.dir / "bin/docker").write_text(FAKE)
        for path in (self.dir / "prune", self.dir / "bin/docker"):
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.units = self.dir / "units"
        self.units.mkdir()
        keys = yaml.safe_load((ROOT / "roles/container_service/defaults/main.yml").read_text())[
            "container_service_keys"
        ]
        for unit, image in (("docker.prometheus.service", IMAGE), ("docker.grafana.service", ABSENT)):
            service = {**keys, "unit": unit, "image": image, "args": ["--config.file=/etc/x.yml"]}
            (self.units / unit).write_text(render(UNIT, {**variables, "_container_service": service}))
        (self.units / "other.service").write_text(
            "ExecStart=/usr/bin/docker run other/image@sha256:" + "c" * 64 + "\n"
        )

    def tearDown(self):
        self.tmp.cleanup()

    def run_prune(self, **env):
        env = {**os.environ, "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "LOG": str(self.dir / "log"),
               "STATE": str(self.dir / "state"), **env}  # fmt: skip
        out = subprocess.run(
            [str(self.dir / "prune"), "336h", str(self.units)], env=env, capture_output=True, text=True
        )
        return out.returncode, (self.dir / "log").read_text().splitlines()

    def test_a_units_image_is_held_through_the_prune_and_released(self):
        rc, calls = self.run_prune()
        self.assertEqual(rc, 0)
        hold = (
            f"container create --label {self.label}=docker-prune-hold --entrypoint docker-prune-hold {IMAGE}"
        )
        prune = "image prune --all --force --filter until=336h"
        self.assertIn(hold, calls)
        self.assertLess(calls.index(hold), calls.index(prune))
        self.assertEqual(calls[-1], "container rm --force held")
        self.assertFalse((self.dir / "state").exists())

    def test_only_deepops_units_and_only_images_present_are_held(self):
        _, calls = self.run_prune()
        creates = [c for c in calls if c.startswith("container create")]
        self.assertEqual(len(creates), 1)
        self.assertNotIn("other/image", " ".join(calls))

    def test_no_prune_when_an_image_cannot_be_held(self):
        rc, calls = self.run_prune(FAIL_CREATE="1")
        self.assertNotEqual(rc, 0)
        self.assertFalse([c for c in calls if c.startswith("image prune")])


if __name__ == "__main__":
    unittest.main()
