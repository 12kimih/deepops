"""scripts/check.sh CHECK_SHARD=K/N: CI's parallel jobs run every step exactly once; a
shard that is not K/N with 1 <= K <= N is refused. The selection is check.sh's own
block, run on stand-in steps."""

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

BLOCK = re.search(
    r'^if \[ -n "\$\{CHECK_SHARD:-\}" \]; then\n.*?^fi$',
    (ROOT / "scripts" / "check.sh").read_text(),
    re.S | re.M,
).group(0)
STEPS = "abcdefg"


def shard(value):
    script = f"names=({' '.join(STEPS)}); commands=({' '.join('1' * len(STEPS))}); CHECK_SHARD={value}\n"
    script += BLOCK + '\nprintf "%s\\n" "${names[@]}"'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=bounds.CHILD)


class Shard(unittest.TestCase):
    def test_the_shards_run_every_step_once(self):
        taken = []
        for k in (1, 2, 3):
            run = shard(f"{k}/3")
            self.assertEqual(run.returncode, 0, run.stderr)
            taken += run.stdout.split()[6:]  # after "Shard K/N: X of Y steps"
        self.assertEqual(sorted(taken), list(STEPS))

    def test_one_shard_is_the_whole_run(self):
        self.assertEqual(shard("1/1").stdout.split()[6:], list(STEPS))

    def test_a_shard_out_of_range_or_malformed_is_refused(self):
        for value in ("4/3", "0/3", "x", "1/"):
            run = shard(value)
            self.assertEqual(run.returncode, 2, value)
            self.assertIn("CHECK_SHARD is K/N", run.stderr)


class ConfigSteps(unittest.TestCase):
    """check.sh --config, which push.sh runs when only the site config moved: every step
    whose script reads the site config, and no other."""

    CHECK = (ROOT / "scripts" / "check.sh").read_text()

    def test_every_step_whose_script_reads_the_site_config_is_one(self):
        steps = re.findall(
            r'^ *(step|config_step) ".*?"(?: \\\n *)? "\$\{python\}" (scripts/\S+\.py)', self.CHECK, re.M
        )
        self.assertGreater(len(steps), 10)
        for kind, script in steps:
            reads = re.search(r"DEEPOPS_CONFIG_DIR|config/sensitive-patterns", (ROOT / script).read_text())
            self.assertEqual(kind, "config_step" if reads else "step", script)

    def test_config_keeps_those_and_any_other_run_has_all(self):
        block = re.search(r"^step\(\) \{\n.*?^config_step\(\) \{\n.*?^\}$", self.CHECK, re.S | re.M).group(0)
        for config_only, want in (("true", "b"), ("false", "a b c")):
            script = f"names=(); commands=(); config_only={config_only}\n{block}\n"
            script += 'step a true; config_step b true; step c true; echo "${names[*]}"'
            run = subprocess.run(
                ["bash", "-euc", script], capture_output=True, text=True, timeout=bounds.CHILD
            )
            self.assertEqual((run.stdout.strip(), run.returncode), (want, 0), run.stderr)


if __name__ == "__main__":
    unittest.main()
