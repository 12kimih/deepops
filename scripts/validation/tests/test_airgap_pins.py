"""Keep offline chart/image preparation aligned with the deployment roles."""

from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]


class AirgapPinTests(unittest.TestCase):
    def setUp(self):
        self.skill = (ROOT / "skills/deploy-airgapped/SKILL.md").read_text()
        self.gpu = yaml.safe_load((ROOT / "roles/nvidia-gpu-operator/defaults/main.yml").read_text())

    def assert_references_match(self, text, pattern, expected, required=True):
        versions = re.findall(pattern, text)
        if required:
            self.assertTrue(versions, f"No references matched {pattern!r}")
        for version in versions:
            with self.subTest(pattern=pattern, version=version):
                self.assertEqual(version, expected)

    def test_gpu_operator_chart_preparation_matches_role(self):
        # The commands must pin the role's chart; prose may name the variable instead
        # (a number there is one more copy to keep current), but any number it names is it.
        for pattern, required in (
            (r"Operator `(v[\d.]+)`", False),
            (r"nvidia/gpu-operator --version (\S+)", True),
            (r"gpu-operator-(v[\d.]+)\.tgz", True),
        ):
            self.assert_references_match(
                self.skill, pattern, self.gpu["gpu_operator_chart_version"], required
            )

    def test_registry_images_and_archives_match_role(self):
        registry = yaml.safe_load(
            (ROOT / "roles/standalone_container_registry_defaults/defaults/main.yml").read_text()
        )["standalone_container_registry_image"]
        # The image is pinned as registry:<version>@sha256:<digest>; docs cite the version.
        expected = registry.removeprefix("registry:").split("@", 1)[0]
        for path in (
            "skills/deploy-airgapped/SKILL.md",
            "docs/airgap/mirror-docker-images.md",
        ):
            with self.subTest(path=path):
                self.assert_references_match(
                    (ROOT / path).read_text(), r"registry[:-](\d+\.\d+\.\d+)", expected
                )

    def test_driver_image_render_matches_role_override(self):
        self.assert_references_match(
            self.skill,
            r"--set driver.version=([\d.]+)",
            self.gpu["gpu_operator_driver_version"],
        )


if __name__ == "__main__":
    unittest.main()
