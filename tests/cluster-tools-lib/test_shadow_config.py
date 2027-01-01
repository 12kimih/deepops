"""rust/tools/shadow.py copies the files a program writes, by the keys that name them in its
config (WRITTEN). A key it did not know (io_usage's state_file) left the directory read-only in the
box, and the report read as a difference of the port. So every path a role writes in the config
of a program the shadow runs is one it knows as written, or one named here as read."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rust/tools"))
sys.path.insert(0, str(ROOT / "scripts/deepops"))
import shadow  # noqa: E402
import yaml_load  # noqa: E402
from repo_files import tracked  # noqa: E402

# The keys of a path that is read, run or looked in, by any program.
READ = set(
    """apt_history apt_tools bpftrace cgroup_root conf_dir config config_dirs dnf_history dockerd fs_usage gres ipmi_device ipmitool jobs_only manifests mountinfo nft
    nvidia_smi package_mark path power_cap_file proc_root projects records resolv_conf root run scontrol site_info socket software_dir squeue storcli subuid sys_root
    systemctl wtmp""".split()
)
VALIDATED = re.compile(r"cluster_tools_lib_config_validate \}\} cluster_tools\.(\w+) %s")
CONTENT = re.compile(r"content: \"?\{\{ (\w+) \| to_nice_json")


def variables():
    """{role: its variables, over every role's defaults} (a role's name is in each of its own)."""
    shared, own = {}, {}
    for path in tracked("roles/*/defaults/main.yml", "roles/*/vars/main.yml"):
        found = yaml_load.load(path.read_text()) or {}
        if path.parent.name == "defaults":
            shared.update(found)
        else:
            own[path.parts[-3]] = found
    return lambda role: {**shared, **own.get(role, {})}


def configs():
    """{program: (its config as its role's variables write it, the role's variables)}."""
    found, variables_of = {}, variables()
    for path in tracked("roles/*/tasks/*.yml"):
        for task in path.read_text().split("\n- name: "):
            module, content = VALIDATED.search(task), CONTENT.search(task)
            if module and content and module[1] in shadow.WAYS:
                own = variables_of(path.parts[len(ROOT.parts) + 1])
                found[module[1]] = (own[content[1]], own)
    return found


def is_path(value, own, depth=0):
    """Whether VALUE, a variable's text, is an absolute path: by its first part."""
    first = re.match(r"\{\{\s*(\w+)", value)
    if first and depth < 9:
        return isinstance(own.get(first[1]), str) and is_path(own[first[1]], own, depth + 1)
    return value.startswith("/")


def paths(value, own, key="", depth=0):
    """The keys of VALUE that name a path, through the variables it is made of."""
    if isinstance(value, dict):
        for name, one in value.items():
            yield from paths(one, own, str(name), depth)
    elif isinstance(value, list):
        for one in value:
            yield from paths(one, own, key, depth)
    elif isinstance(value, str):
        inline = re.findall(r"'(\w+)':\s*([a-z_]\w*)", value)
        for name, variable in inline:  # {'state': _its_state, ...} within an expression
            yield from paths("{{ " + variable + " }}", own, name, depth)
        whole = re.fullmatch(r"\{\{\s*(\w+)\s*(\|[^}]*)?\}\}\s*", value)
        inner = own.get(whole[1]) if whole else None
        if isinstance(inner, dict | list) or (isinstance(inner, str) and "{" in inner and depth < 9):
            yield from paths(inner, own, key, depth + 1)
        elif not inline and is_path(value, own):
            yield key


class Config(unittest.TestCase):
    def test_every_path_of_a_config_is_known_as_written_or_read(self):
        known = {}
        for program, (config, own) in configs().items():
            known[program] = set(paths(config, own))
            self.assertEqual(
                known[program] - READ - set(shadow.WRITTEN), set(), f"{program}: a file it writes?"
            )
        # The ones whose config this has read, by what is known of them.
        self.assertIn("state_file", known["io_usage"])
        self.assertIn("state", known["host_evidence"], "within a part of its config")
        self.assertLessEqual({"textfile", "scan_textfile_kept"}, known["disk_quota"])
        self.assertEqual(
            {name for name, keys in known.items() if "textfile" not in keys}
            - {"raid_policy", "egress_metrics", "neighbour_metrics"},
            set(),
        )
        self.assertGreater(len(known), 10)
        self.assertEqual(set(shadow.WRITTEN) & READ, set())


if __name__ == "__main__":
    unittest.main()
