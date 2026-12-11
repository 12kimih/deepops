"""The molecule scenarios share one base platform, run on each ported platform, and one CI list.

.config/molecule/config.yml holds what every scenario shares (platform, driver, the
repository's Ansible paths), and scripts/deepops/molecule.py is the one list of
scenarios, which CI runs one job each and no local check runs. Before, 38 scenario files each restated the platform
(two Ubuntu releases, never pinned) and the CI matrix was a hand list that had left 12
roles' scenarios untested."""

import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from repo_scan import tracked  # noqa: E402

# scripts/deepops/molecule.py, under a name apart from the molecule package.
_spec = importlib.util.spec_from_file_location("molecule_tool", ROOT / "scripts/deepops/molecule.py")
TOOL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(TOOL)

BASE = ROOT / ".config" / "molecule" / "config.yml"
SHARED = {"dependency", "driver", "platforms", "verifier"}


def load(path):
    """PATH as YAML, molecule's ${VAR} placeholders taken as text."""
    return yaml.safe_load(re.sub(r"\$\{[^}]*\}", "x", path.read_text())) or {}


class Molecule(unittest.TestCase):
    def test_each_platform_s_image_is_pinned_and_the_run_s(self):
        """The image is the run's platform's (roles/platforms/vars/main.yml), never one
        written in the base config, so a scenario runs on every platform alike."""
        for key, entry in TOOL.platforms().items():
            with self.subTest(platform=key):
                self.assertRegex(entry["image"], r"@sha256:[0-9a-f]{64}$")
        (platform,) = load(BASE)["platforms"]
        self.assertEqual(platform["image"], "x", "the image is ${DEEPOPS_MOLECULE_IMAGE}")
        self.assertIn("${DEEPOPS_MOLECULE_IMAGE}", BASE.read_text())
        self.assertIn("DEEPOPS_MOLECULE_INSTANCE", BASE.read_text(), "a role's containers carry its name")

    def test_a_scenario_runs_on_each_platform_its_role_is_ported_to(self):
        every = {
            "a": {"pending": []},
            "b": {"pending": ["r1"]},
            "c": {"pending": "all"},
        }
        with (
            mock.patch.object(TOOL, "platforms", return_value=every),
            mock.patch.object(TOOL, "scenarios", return_value=["r1/default", "r2/default"]),
        ):
            self.assertEqual(TOOL.listed(), ["r1/default@a", "r2/default@a", "r2/default@b"])
            self.assertEqual(TOOL.select(["r2@b"]), (["r2/default@b"], None))
            self.assertEqual(TOOL.select(["r2"])[0], ["r2/default@a", "r2/default@b"])
        self.assertEqual(TOOL.instance("nvidia_driver", "ubuntu-24.04"), "molecule-nvidia-driver-ubuntu-2404")

    def test_the_platform_cannot_reach_the_host(self):
        """A privileged container, or one given host devices, lets a role configure the
        Docker host's own hardware (the bmc scenario set the host BMC's address), and its
        writable /proc/sys lets the image's systemd-sysctl set the host kernel's keys.
        NET_ADMIN reaches only the container's own network: never the host's."""
        (platform,) = load(BASE)["platforms"]
        self.assertFalse(platform.get("privileged", False))
        self.assertFalse([o for o in platform.get("security_opts", []) if "systempaths" in o])
        self.assertFalse(platform.get("devices"))
        self.assertLessEqual(set(platform.get("capabilities", [])), {"SYS_ADMIN", "SYS_PTRACE", "NET_ADMIN"})
        self.assertNotIn("network_mode", platform)

    def test_the_platform_takes_only_the_run_s_share(self):
        """Docker starts the container outside the slice of whoever runs the test, so
        unlimited it took every CPU and the memory from the logins beside it."""
        text = BASE.read_text()
        self.assertIn("cpus: ${DEEPOPS_MOLECULE_CPUS:-", text)
        self.assertRegex(
            text,
            r'memory: "\$\{DEEPOPS_MOLECULE_MEMORY:-(\w+)\}"\n *memory_swap: "\$\{DEEPOPS_MOLECULE_MEMORY:-\1\}"',
        )
        # What the runner gives each run: test_runs_at_once_share_the_cpus_and_all_run.

    def test_scenarios_state_only_what_they_add(self):
        scenarios = tracked("roles/*/molecule/*/molecule.yml")
        self.assertGreater(len(scenarios), 20)
        for path in scenarios:
            data = load(path)
            where = path.relative_to(ROOT)
            with self.subTest(scenario=str(where)):
                self.assertFalse(SHARED & set(data), f"{where} restates {sorted(SHARED & set(data))}")
                provisioner = data.get("provisioner", {})
                self.assertFalse({"name", "ansible_args", "env"} & set(provisioner), f"{where}: provisioner")

    def test_a_dollar_reaches_the_role_as_written(self):
        """molecule expands $NAME and ${NAME} in molecule.yml from its environment before
        anything reads the file, an unset one to nothing: a dnf baseurl's $basearch
        reached the role as "", and dnf asked a URL that is not there. A $ meant for the
        file's reader is written $$; only the run's own DEEPOPS_ and MOLECULE_ variables
        are expanded."""
        for path in [BASE, *tracked("roles/*/molecule/*/molecule.yml")]:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = re.sub(r"\$\$", "", path.read_text())
                # Every $ left is a placeholder: a regex's end anchor ($') is refused as
                # an invalid one, a $basearch expanded to nothing.
                for line in text.splitlines():
                    for found in re.finditer(r"\$(\{?)(.{0,40})", line):
                        self.assertRegex(
                            found.group(2),
                            r"^(DEEPOPS|MOLECULE)_",
                            f"{line.strip()}: write a literal $ as $$",
                        )

    def test_the_platform_is_a_node_for_service_starts(self):
        """The image's policy-rc.d refuses every start a package asks for; a node has
        none. The platform removes it once: a scenario's own copy (six once wrote
        `exit 0`) hides what roles/quiet_install does about a foreign one."""
        (platform,) = load(BASE)["platforms"]
        self.assertIn("rm -f /usr/sbin/policy-rc.d", platform["command"])
        self.assertIn("exec /lib/systemd/systemd", platform["command"])
        for path in tracked("roles/*/molecule/*/*.yml"):
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertNotIn("policy-rc.d", path.read_text())

    def test_every_verify_checks_something(self):
        """A scenario that converges and verifies nothing passes whatever the role does:
        seven once carried molecule's template, `assert: that: true`."""
        verifies = tracked("roles/*/molecule/*/verify.yml")
        scenarios = [p.parent for p in tracked("roles/*/molecule/*/molecule.yml")]
        self.assertEqual(
            sorted(p.parent for p in verifies), sorted(scenarios), "every scenario has a verify.yml"
        )
        for path in verifies:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text()
                self.assertNotIn("Example assertion", text)
                self.assertNotRegex(text, r"that:\s*true\b")

    def test_ci_runs_every_scenario_or_says_why_not(self):
        """One CI job per scenario, from molecule.py list: a hand list once left 12 roles
        untested, and `molecule test --all` stops at a role's first failing scenario."""
        listed = json.loads(list_output())
        on_disk = sorted("/".join(p.parts[-4:-1:2]) for p in tracked("roles/*/molecule/*/molecule.yml"))
        scenarios = {run.partition("@")[0] for run in listed}
        self.assertEqual(sorted(scenarios | set(TOOL.EXCLUDED)), on_disk, "every scenario listed or excluded")
        self.assertFalse(scenarios & set(TOOL.EXCLUDED))
        roles = {s.split("/")[0] for s in on_disk}
        ported = [
            k for k, e in TOOL.platforms().items() if e["pending"] != "all" and roles - set(e["pending"])
        ]
        self.assertEqual(sorted({run.partition("@")[2] for run in listed}), sorted(ported))
        for name, reason in TOOL.EXCLUDED.items():
            self.assertTrue(str(reason).strip(), f"{name} is excluded without a reason")
        workflow = yaml.safe_load((ROOT / ".github/workflows/molecule.yml").read_text())
        matrix = workflow["jobs"]["build"]["strategy"]["matrix"]["scenario"]
        self.assertIsInstance(matrix, str, "the matrix comes from molecule.py list, not a hand list")
        self.assertIn("needs.scenarios.outputs.scenarios", matrix)
        self.assertFalse(workflow["jobs"]["build"]["strategy"]["fail-fast"])
        steps = " ".join(s.get("run", "") for s in workflow["jobs"]["scenarios"]["steps"])
        self.assertIn("scripts/deepops/molecule.py list", steps)
        build = " ".join(s.get("run", "") for s in workflow["jobs"]["build"]["steps"])
        self.assertIn('molecule.py test "${{ matrix.scenario }}"', build)

    def test_the_listing_includes_excludes_and_holds_still(self):
        on_disk = ["a/default", "b/absent", "b/default"]
        with (
            mock.patch.object(TOOL, "scenarios", return_value=on_disk),
            mock.patch.object(TOOL, "platforms", return_value={"p": {"pending": []}}),
        ):
            with mock.patch.object(TOOL, "EXCLUDED", {}):
                self.assertEqual(TOOL.listed(), [f"{s}@p" for s in on_disk])
                self.assertEqual(TOOL.listed(), [f"{s}@p" for s in on_disk], "nothing changed, the same list")
            with mock.patch.object(TOOL, "EXCLUDED", {"b/absent": "needs a kernel module"}):
                self.assertEqual(TOOL.listed(), ["a/default@p", "b/default@p"])
        self.assertEqual(list_output(), list_output())

    def test_test_runs_each_chosen_scenario_alone(self):
        calls = run_tool(["b", "a/default"], records=[])
        self.assertEqual(calls[0], 0)
        self.assertEqual(
            [(c["cmd"], c["cwd"].name, c["instance"]) for c in calls[1]],
            [
                (["molecule", "test", "-s", "absent"], "b", "molecule-b-p"),
                (["molecule", "test", "-s", "default"], "b", "molecule-b-p"),
                (["molecule", "test", "-s", "default"], "a", "molecule-a-p"),
            ],
        )
        self.assertEqual(run_tool([], records=[])[1][-1]["cmd"][-1], "default", "default: every scenario")

    def test_each_run_has_a_working_directory_of_its_own(self):
        """molecule keys its working directory by the scenario's name alone: one scenario
        on two platforms at once shared it, and one run made the other's container. Its
        Ansible home, where molecule links the role, is the run's own too: two runs of a
        role at once raced to make that link."""
        two = {"p": {"pending": [], "image": "i"}, "q": {"pending": [], "image": "i"}}
        calls = run_tool(["a/default"], records=[], platforms=two)[1]
        self.assertEqual(len({c["work"] for c in calls}), 2)
        self.assertEqual(len({c["home"] for c in calls} - {c["work"] for c in calls}), 2)
        self.assertEqual({c["cpus"] for c in calls}, {"8"})

    def test_runs_at_once_share_the_cpus_and_all_run(self):
        code, calls, _ = run_tool([], records=[], options=["-j", "2"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(c["cmd"][-1] for c in calls), ["absent", "default", "default"])
        self.assertEqual({c["cpus"] for c in calls}, {"4"})

    def test_runs_at_once_fit_root_s_inotify_instances(self):
        code, calls, err = run_tool([], records=[], options=["-j", "3"], room=(2, 128))
        self.assertEqual((code, len(calls)), (0, 3))
        self.assertEqual({c["cpus"] for c in calls}, {"4"})
        self.assertIn("2 runs at once, not 3: fs.inotify.max_user_instances (128)", err)
        code, calls, err = run_tool([], records=[], options=["-j", "3"], room=(0, 128))
        self.assertEqual((code, calls), (2, []))
        self.assertIn("refused: fs.inotify.max_user_instances (128) leaves root room for 0", err)
        self.assertEqual(run_tool([], records=[], options=["-j", "3"], room=(5, 1024))[2], "")

    def test_containers_share_the_memory_docker_storage_has_free(self):
        calls, err = (lambda r: (r[1], r[2]))(run_tool(["a"], records=[], tmpfs=100 << 30))
        self.assertEqual([c["memory"] for c in calls], ["100g"])
        self.assertIn("storage in memory here (tmpfs, 100g free): each of 1 containers may use 100g", err)
        calls = run_tool([], records=[], options=["-j", "3"], room=(5, 1024), tmpfs=100 << 30)[1]
        self.assertEqual({c["memory"] for c in calls}, {"33g"})
        self.assertEqual([c["memory"] for c in run_tool(["a"], records=[], tmpfs=1 << 30)[1]], ["4g"])
        self.assertEqual([c["memory"] for c in run_tool(["a"], records=[])[1]], [None])
        with mock.patch.dict("os.environ", {"DEEPOPS_MOLECULE_MEMORY": "6g"}):
            self.assertEqual([c["memory"] for c in run_tool(["a"], records=[], tmpfs=100 << 30)[1]], ["6g"])

    def test_the_memory_room_is_the_lesser_of_free_storage_and_memory(self):
        # docker info and findmnt answered by stand-ins: a check never asks the host's
        # Docker (tests/lib/host_guard.py).
        def answered(fstype, disk_free, available_kib):
            def run(argv, **kw):
                out = {"docker": "/var/lib/docker\n", "findmnt": f"{fstype}\n"}[argv[0]]
                return subprocess.CompletedProcess(argv, 0, stdout=out)

            disk = mock.Mock(f_bavail=disk_free // 4096, f_frsize=4096)
            meminfo = f"MemTotal: 1 kB\nMemAvailable: {available_kib} kB\n"
            with (
                mock.patch.object(TOOL.subprocess, "run", side_effect=run),
                mock.patch.object(TOOL.os, "statvfs", return_value=disk),
                mock.patch.object(TOOL.Path, "read_text", return_value=meminfo),
                mock.patch.dict("os.environ", {"DOCKER_HOST": "unix:///run/docker.sock"}),
            ):
                return TOOL.docker_memory_room()

        self.assertEqual(answered("tmpfs", 100 << 30, 8 << 20), 8 << 30)
        self.assertEqual(answered("tmpfs", 2 << 30, 8 << 20), 2 << 30)
        self.assertIsNone(answered("xfs", 100 << 30, 8 << 20))
        with mock.patch.dict("os.environ", {"DOCKER_HOST": "tcp://docker.example:2376"}):
            self.assertIsNone(TOOL.docker_memory_room())

    def test_the_inotify_room_is_this_host_s(self):
        room = TOOL.inotify_room()
        if room is not None:
            self.assertGreater(room[1], 0)
        with mock.patch.dict("os.environ", {"DOCKER_HOST": "tcp://docker.example:2376"}):
            self.assertIsNone(TOOL.inotify_room())

    def test_test_refuses_on_a_deployed_host_and_unknown_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "deepops_components.fact"
            record.write_text("{}")
            code, calls, err = run_tool(["a"], records=[str(record)])
        self.assertEqual((code, calls), (2, []))
        self.assertIn("refused: this host has a DeepOps deploy record", err)
        code, calls, err = run_tool(["nope"], records=[])
        self.assertEqual((code, calls), (2, []))
        self.assertIn("no molecule scenario: nope", err)
        with mock.patch.object(TOOL, "EXCLUDED", {"b/absent": "needs a kernel module"}):
            code, calls, err = run_tool(["b/absent"], records=[])
            self.assertEqual((code, calls), (2, []))
            self.assertIn("b/absent is excluded: needs a kernel module", err)
            self.assertEqual([c["cmd"][-1] for c in run_tool(["b"], records=[])[1]], ["default"])

    def test_the_host_records_are_the_roles_own(self):
        """The guard reads the record paths from the role defaults that write them."""
        for rel, name in TOOL.HOST_RECORDS:
            with self.subTest(var=name):
                self.assertTrue(load(ROOT / rel)[name].startswith("/etc/"))

    def test_no_local_check_or_hook_runs_a_container(self):
        """Molecule runs only in CI: the check, the hooks and the push script never
        start it, and no workflow job can land on a self-hosted runner."""
        runs = re.compile(r"molecule(\.py)?\s+test\b")
        for rel in ("scripts/check.sh", "scripts/push.sh", ".pre-commit-config.yaml"):
            with self.subTest(path=rel):
                self.assertNotRegex((ROOT / rel).read_text(), runs)
        workflows = tracked(".github/workflows/*.yml", ".github/workflows/*.yaml")
        self.assertGreater(len(workflows), 3)
        for path in workflows:
            for job, spec in yaml.safe_load(path.read_text())["jobs"].items():
                labels = spec["runs-on"]
                if isinstance(labels, str) and labels.startswith("${{ matrix."):
                    labels = spec["strategy"]["matrix"][labels[len("${{ matrix.") : -3].strip()]
                for label in [labels] if isinstance(labels, str) else labels:
                    with self.subTest(workflow=path.name, job=job, label=label):
                        self.assertRegex(label, r"^ubuntu-(latest|\d\d\.\d\d)$", "GitHub-hosted only")


def list_output():
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/deepops/molecule.py"), "list"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def run_tool(names, records, platforms=None, options=(), room=None, tmpfs=None):
    """molecule.py test OPTIONS NAMES over scenarios a/default, b/absent, b/default on
    PLATFORMS (default one, p) with RECORDS present, ROOM, inotify_room's answer
    (default unknown), and TMPFS, the bytes Docker's in-memory storage has free (None:
    on disk): (exit code, the molecule runs, stderr). Nothing is started; working
    directories go to a temporary cache."""
    calls = []

    def fake_run(cmd, cwd, env, **_output):
        calls.append(
            {
                "cmd": cmd,
                "cwd": cwd,
                "instance": env["DEEPOPS_MOLECULE_INSTANCE"],
                "work": env["MOLECULE_EPHEMERAL_DIRECTORY"],
                "home": env["ANSIBLE_HOME"],
                "cpus": env["DEEPOPS_MOLECULE_CPUS"],
                "memory": env.get("DEEPOPS_MOLECULE_MEMORY"),
            }
        )
        assert env["DEEPOPS_MOLECULE_IMAGE"] == "i"
        return subprocess.CompletedProcess(cmd, 0)

    err = io.StringIO()
    cache = tempfile.TemporaryDirectory()
    with (
        cache,
        mock.patch.dict("os.environ", {"XDG_CACHE_HOME": cache.name, "DEEPOPS_MOLECULE_CPUS": "8"}),
        mock.patch.object(TOOL, "scenarios", return_value=["a/default", "b/absent", "b/default"]),
        mock.patch.object(TOOL, "host_records", return_value=records),
        mock.patch.object(TOOL, "inotify_room", return_value=room),
        mock.patch.object(TOOL, "docker_memory_room", return_value=tmpfs),
        mock.patch.object(TOOL, "platforms", return_value=platforms or {"p": {"pending": [], "image": "i"}}),
        mock.patch.object(TOOL.subprocess, "run", fake_run),
        mock.patch.object(TOOL.unrecorded, "env", lambda **kw: kw),
        mock.patch("sys.stderr", err),
        mock.patch("sys.stdout", io.StringIO()),
    ):
        code = TOOL.main(["test", *options, *names])
    return code, calls, err.getvalue()


if __name__ == "__main__":
    unittest.main()
