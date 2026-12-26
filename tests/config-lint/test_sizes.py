"""Sizes: the forms of plugins/module_utils/sizes.py, the role defaults held to the rule
(config_lint's sizes check reads the configs), and every default that looks like a size
named in config_lint.SIZE_SETTINGS."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins" / "module_utils"))
import sizes  # noqa: E402

spec = importlib.util.spec_from_file_location("config_lint", ROOT / "scripts" / "deepops" / "config_lint.py")
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)

# A default named or valued like a size that is none: a count, a switch, a template.
NOT_SIZES = {
    "deepops_root_in_memory": "whether / is in memory",
    "nvidia_network_operator_ipam_per_node_block_size": "a count of addresses",
    "rsyslog_client_queue_size": "a count of log lines",
    "log_search_queue_size": "a count of log lines",
    "slurm_fix_shm": "a switch",
    "slurm_job_submit_policy_defaults.cpu_jobs_use_default_memory": "a switch",
    "container_service_keys.memory": "the key list of a container service (container_service.*.memory is the size)",
    "disk_quota_inodes_per_tib": "a count of files per TiB",
}
SIZE_NAME = re.compile(
    r"(_size|_bytes(_per_second)?|_[kmgt]i?b|memory|_max_use|budget|cache_max|cache_reserved|max_disk|shm"
    r"|block_hard|block_quota|MemoryMax|MemoryHigh|BandwidthMax|SizeMax|MaxUse|KeepFree|MemSpecLimit|max-size)$",
    re.I,
)
# A size's look; a lone lower-case m is left out (10m is minutes to most tools).
SIZE_VALUE = re.compile(r"\d+(\.\d+)?\s*([KMGTPE](i?B)?|[kgtpe]i?b?|[KMGTPE]i)")


def ours():
    """{name: (owner, the text of its defaults file)} of deepops' own role defaults."""
    out = {}
    for name, owner in cl.settings.owners().items():
        if any(p.startswith(("roles/galaxy/", "submodules/")) for p in owner.paths):
            continue
        out[name] = owner
    return out


def leaves(path, value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves(path + (str(k),), v)
    elif not isinstance(value, list):
        yield ".".join(path), value


class Forms(unittest.TestCase):
    def test_binary_round_is_a_power_of_two_or_one_and_a_half_times_one(self):
        self.assertEqual(
            [n for n in range(1, 100) if sizes.binary_round(n)],
            [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96],
        )
        for n in (130, 10, 20, 40, 100, 160):  # sums of two powers, but not neighbouring ones
            self.assertFalse(sizes.binary_round(n), n)
        self.assertEqual(sizes.neighbours(130), (128, 192))

    def test_each_tool_reads_its_own_units(self):
        cases = {
            ("128GB", "prometheus"): 128 * sizes.GiB,
            ("128GiB", "prometheus"): 128 * sizes.GiB,
            ("8GB", "docker"): 8 * sizes.GiB,
            ("512m", "docker"): 512 * sizes.MiB,
            ("1g", "rsyslog"): sizes.GiB,
            ("96Gi", "kubernetes"): 96 * sizes.GiB,
            ("32G", "systemd"): 32 * sizes.GiB,
            ("4096m", "nginx"): 4 * sizes.GiB,
            ("16T", "human_to_bytes"): 16 * sizes.TiB,
            ("3T", "quota"): 3 * sizes.TiB,
            (1024, "quota"): sizes.MiB,  # KiB blocks
            ("32", "slurm"): 32 * sizes.MiB,
            ("1.5t", "people"): 3 * sizes.TiB // 2,
            ("800MiB", "people"): 800 * sizes.MiB,
        }
        for (value, form), n in cases.items():
            self.assertEqual(sizes.parse(value, form), n, (value, form))
        for value, form in (
            ("32g", "systemd"),
            ("128", "prometheus"),
            ("1.5g", "rsyslog"),
            ("50%", "systemd"),
        ):
            with self.assertRaises(ValueError, msg=(value, form)):
                sizes.parse(value, form)

    def test_a_decimal_unit_is_refused_where_the_tool_reads_it_so(self):
        self.assertIn("decimal", sizes.problems("100G", "kubernetes")[0])
        self.assertIn("Gi", sizes.problems("100G", "kubernetes")[0])
        self.assertIn("decimal", sizes.problems("1G", "rsyslog")[0])
        self.assertEqual(sizes.problems("128GB", "prometheus"), [])  # Prometheus' GB is 2^30

    def test_a_size_off_the_rule_names_the_round_ones_either_side(self):
        self.assertEqual(
            sizes.problems("130GB", "prometheus"),
            ["'130GB' is not binary-round (a power of two, or 1.5 times one): 128GB or 192GB"],
        )
        self.assertIn("8T or 12T", sizes.problems("10T", "quota")[0])

    def test_no_size_and_a_share_where_taken_are_well_formed(self):
        for value, form in (("", "docker"), (0, "bytes"), ("infinity", "systemd"), ("50%", "kernel")):
            self.assertEqual(sizes.problems(value, form), [], (value, form))
        self.assertTrue(sizes.problems("50%", "docker"))

    def test_text_writes_the_largest_exact_unit(self):
        self.assertEqual(sizes.text(32 * sizes.GiB), "32G")
        self.assertEqual(sizes.text(3 * sizes.MiB // 2), "1536K")


class Lint(unittest.TestCase):
    def test_a_registered_setting_is_read_at_its_keys(self):
        self.assertEqual(
            cl.size_problems(
                "disk_quota_filesystems", {"/home": {"block_hard": "10T", "inode_hard": "100m"}}
            )[0][0],
            "disk_quota_filesystems./home.block_hard",
        )
        self.assertEqual(
            cl.size_problems("cluster_tools_user_slice_limits", {"IOReadBandwidthMax": "/home 256M"}), []
        )
        self.assertEqual(cl.size_problems("storage_scale_filesets", [{"block_quota": "1T:1T"}]), [])
        self.assertEqual(
            cl.size_problems("storage_scale_filesets", [{"block_quota": "900G:1T"}])[0][0],
            "storage_scale_filesets.0.block_quota",
        )
        self.assertTrue(
            cl.size_problems(
                "cluster_tools_user_slice_limits", {"IOReadBandwidthMax": "{{ home_root }} 250M"}
            )
        )
        self.assertEqual(cl.size_problems("job_scratch_size", "70%"), [])
        self.assertEqual(cl.size_problems("job_scratch_size", "{{ x }}"), [])
        self.assertTrue(cl.size_problems("people", {"alice": {"disk_quota": {"/": {"block_hard": "100G"}}}}))

    def test_as_is_marks_the_line_or_the_one_above(self):
        lines = ["# as is: the GPU's memory", "x: 80G", "y: 100G"]
        self.assertTrue(cl.as_is(lines, 2, 2))
        self.assertFalse(cl.as_is(lines, 3, 3))


class Defaults(unittest.TestCase):
    def test_every_size_a_role_defaults_is_well_formed(self):
        bad = []
        for name, owner in ours().items():
            for path, why in cl.size_problems(name, owner.value):
                rel, _, _ = owner.paths[0].partition("#")
                lines = (ROOT / rel).read_text().splitlines()
                line = next((n for n, text in enumerate(lines, 1) if text.startswith(f"{name}:")), 1)
                if not cl.as_is(lines, line, line):
                    bad.append(f"{rel}: {path}: {why}")
        self.assertEqual(bad, [])

    def test_every_default_that_looks_like_a_size_is_a_named_one(self):
        known = {pattern.split(".")[0] for pattern in cl.SIZE_SETTINGS}
        missing = []
        for name, owner in ours().items():
            registered = {path for path, _, _ in cl.size_leaves(name, owner.value)}
            for path, leaf in leaves((name,), owner.value):
                looks = SIZE_NAME.search(path.rsplit(".", 1)[-1]) or SIZE_VALUE.fullmatch(str(leaf).strip())
                if not looks or path in NOT_SIZES or path in registered:
                    continue
                if leaf is None and name in known:  # unset, its pattern named
                    continue
                missing.append(
                    f"{path} ({owner.paths[0]}): name it in config_lint.SIZE_SETTINGS or NOT_SIZES"
                )
        self.assertEqual(missing, [])

    def test_every_named_size_has_a_known_form(self):
        for pattern, form in cl.SIZE_SETTINGS.items():
            self.assertIn(form.rstrip("%"), sizes.FORMS, pattern)


if __name__ == "__main__":
    unittest.main()
