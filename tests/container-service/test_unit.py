"""roles/container_service: a container's unit goes and comes back with Docker.

PartOf=docker.service stops it when docker.service stops, and Restart=always does not
undo a stop; starting docker.service started nothing back, so a Docker stop and start
(by hand, or the docker role's socket repair) left every container down.
WantedBy=docker.service starts it with Docker; systemd_unit enables an enabled unit
again, so a unit that gains it gets the link."""

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

TEMPLATE = (ROOT / "roles/container_service/templates/container.service.j2").read_text()


def install_section():
    return TEMPLATE.split("[Install]", 1)[1]


class Handlers(unittest.TestCase):
    """A role's restart handler restarted its unit whatever its state: a configuration
    change on a host where the service is set to stopped started it again (Alertmanager,
    Grafana). Every restart of a container_service unit runs only while it is meant to."""

    def test_a_restart_never_starts_a_service_set_to_stopped(self):
        from ansible_yaml import load

        registry = load("roles/deploy_defaults/vars/main.yml")["deepops_component_registry"]
        # A retired component's present path never runs (absent everywhere).
        retired = {(c or {}).get("role") or name for name, c in registry.items() if "retired" in (c or {})}
        checked = []
        for path in tracked("roles/*/tasks/*.yml"):
            role = path.relative_to(ROOT).parts[1]
            if role in retired:
                continue
            for task in load(path.relative_to(ROOT).as_posix()) or []:
                spec = (task.get("vars") or {}).get("container_service")
                if (task.get("include_role") or {}).get("name") != "container_service" or not spec:
                    continue
                state = re.fullmatch(r"\{\{ (\w+) \}\}", str(spec.get("state", "")))
                handlers = ROOT / "roles" / role / "handlers/main.yml"
                if not state or not handlers.exists():
                    continue
                for handler in load(handlers.relative_to(ROOT).as_posix()) or []:
                    unit = handler.get("systemd_unit") or {}
                    if unit.get("state") == "restarted" and unit.get("name") == spec["unit"]:
                        checked.append(role)
                        when = handler.get("when") or []
                        when = [when] if isinstance(when, str) else when
                        self.assertIn(f"{state.group(1)} == 'started'", when, f"{role}: {handler['name']}")
        self.assertLessEqual({"alertmanager", "grafana", "prometheus"}, set(checked))


class Unit(unittest.TestCase):
    def test_docker_starting_starts_what_its_stop_stopped(self):
        self.assertIn("PartOf=docker.service", TEMPLATE)
        wanted_by = [
            line.split("=", 1)[1].split()
            for line in install_section().splitlines()
            if line.startswith("WantedBy=")
        ]
        self.assertEqual(wanted_by, [["multi-user.target", "docker.service"]])

    def test_every_unit_that_stops_with_another_starts_with_it_too(self):
        """nftables' tables, and the GPUs' power cap: a node whose persistence
        daemon was stopped and started for a reset of its GPUs went on without the unit."""
        seen = {}
        for path in tracked("roles/*/templates/*.j2"):
            unit, _, install = path.read_text().partition("\n[Install]\n")
            part_of = re.findall(r"^PartOf=(.+)$", unit, re.M)
            if part_of and install:
                wanted = " ".join(re.findall(r"^WantedBy=(.+)$", install, re.M))
                names = [n.strip("{} ") for n in part_of]
                seen[path.relative_to(ROOT).parts[1]] = [n for n in names if n not in wanted]
        self.assertLessEqual({"nft_table", "nvidia_power_limit", "cluster_bot"}, set(seen))
        self.assertEqual({role: names for role, names in seen.items() if names}, {})

    def test_a_node_image_asks_no_running_container(self):
        """Its services start on its nodes: the build has no Docker to ask, and the check of
        what the container reads asked it all the same."""
        from ansible_yaml import load

        checks = load("roles/container_service/tasks/verify.yml")
        self.assertEqual(len(checks), 2)
        for check in checks:
            self.assertTrue(any(str(w).startswith("not deepops_image_build") for w in check["when"]), check["name"])  # fmt: skip

    def test_a_dead_api_fails_the_unit_visibly(self):
        self.assertIn("ExecStartPre=/usr/bin/docker info --format ok", TEMPLATE)

    def test_a_container_is_started_again_for_as_long_as_it_fails(self):
        """The registry binds an address its host had not got yet after a power cut (the
        switch came up later): five starts in a minute and it stayed down for hours."""
        head, service = self.unit().split("[Service]")
        self.assertIn("StartLimitIntervalSec=0", head.splitlines())
        for line in ("Restart=always", "RestartSec=10s", "RestartSteps=5", "RestartMaxDelaySec=5min"):
            self.assertIn(line, service.splitlines())

    def unit(self, **service):
        keys = yaml.safe_load((ROOT / "roles/container_service/defaults/main.yml").read_text())[
            "container_service_keys"
        ]
        values = {
            "_container_service": {**keys, "unit": "docker.x.service", "image": "x@sha256:1", **service}
        }
        return render(
            TEMPLATE,
            {
                **role_defaults("deepops_paths"),
                **values,
                "ansible_managed": "managed",
                "ansible_facts": {"systemd": {"version": 255}},
            },
        )

    def test_a_unit_it_needs_at_boot_orders_it(self):
        """dcgm-exporter's --device nvidia.com/gpu=all reads the CDI specification that
        nvidia-cdi-refresh writes at boot: started first, it could find none."""
        after = [
            line
            for line in self.unit(after=["nvidia-cdi-refresh.service"]).splitlines()
            if line.startswith("After=")
        ]
        self.assertEqual(after, ["After=docker.service network-online.target nvidia-cdi-refresh.service"])
        plain = self.unit()
        self.assertIn("After=docker.service network-online.target\nRequires=docker.service\n", plain)
        dcgm = (ROOT / "roles/nvidia-dcgm-exporter/tasks/present.yml").read_text()
        self.assertIn("after: [nvidia-cdi-refresh.service]", dcgm)

    def test_the_unit_and_its_container_run_in_the_services_slice(self):
        unit = self.unit()
        self.assertIn("[Service]\nSlice=system-deepops.slice\n", unit)
        self.assertIn("  --cgroup-parent=system-deepops.slice \\\n", unit)
        self.assertNotRegex(unit, "--(cpus|memory)")

    def test_a_condition_skips_the_unit_where_it_fails(self):
        """A node image holds GPU containers on its CPU nodes too: the unit is skipped
        there (ExecCondition=), not failed and retried."""
        unit = self.unit(exec_condition=[["/bin/sh", "-c", 'test "$x" = 100%']])
        self.assertIn('ExecCondition=/bin/sh "-c" "test \\"$$x\\" = 100%%"\n', unit)
        self.assertLess(unit.index("ExecCondition="), unit.index("ExecStartPre="))
        self.assertNotIn("ExecCondition=", self.unit())

    def test_each_argument_reaches_the_program_as_given(self):
        """The args went into ExecStart raw, so systemd split one at a space
        and would expand a $ or % in it (node-exporter's unit-include was hand-quoted for
        it). Each is now one word, escaped as the environment is (systemd_exec_arg)."""
        unit = self.unit(args=["--x=^(a|b)$", "--y=50%", "--z=a b"])
        self.assertIn('"--x=^(a|b)$$"', unit)
        self.assertIn('"--y=50%%"', unit)
        self.assertIn('"--z=a b"', unit)

    def test_every_literal_argument_is_one_word(self):
        """A caller's argument with a space was two words to systemd; escaped, it is one,
        so each list holds one word per element (["--flag", "value"] or "--flag=value")."""
        for path in tracked("roles/*/tasks/*.yml"):
            for service in services(yaml.safe_load(path.read_text()) or []):
                args = service.get("args") or []
                for arg in args if isinstance(args, list) else []:
                    word = re.sub(r"\{\{.*?\}\}", "J", str(arg))  # a Jinja expression's own spaces
                    self.assertNotRegex(word, r"\s", f"{path}: {arg!r}")

    def test_every_service_shares_the_services_budget(self):
        """Each container runs in deepops' services' slice (--cgroup-parent), which every
        service shares as one budget (docs/deepops/service-budget.md): none states a CPU
        or memory limit of its own, in a key or hidden in options. A cap of its own held
        the node exporter's scrapes back half of the time (throttled in 58%
        of its CPU periods at --cpus=0.5)."""
        template = (ROOT / "roles/container_service/templates/container.service.j2").read_text()
        self.assertIn("--cgroup-parent={{ deepops_services_slice }}", template)
        self.assertIn("Slice={{ deepops_services_slice }}", template)
        found = {}
        for path in tracked("roles/*/tasks/*.yml"):
            for service in services(yaml.safe_load(path.read_text()) or []):
                role = path.parts[-3]
                found[role] = service
                self.assertFalse({"cpus", "memory"} & set(service), f"{role}: a limit of its own")
                options = str(service.get("options", ""))  # a list, or a Jinja expression
                self.assertNotRegex(options, "--(cpu|memory|cgroup-parent)", f"{role}: a limit in options")
                self.assertFalse(
                    [n for n in role_defaults(role) if n.endswith(("_max_cpu", "_max_memory"))], role
                )
        self.assertGreaterEqual(len(found), 9, sorted(found))


def services(tasks):
    """The container_service requests in a task list (blocks included)."""
    for task in tasks:
        if not isinstance(task, dict):
            continue
        yield from services(task.get("block") or [])
        include = task.get("ansible.builtin.include_role") or {}
        if include.get("name") == "container_service" and "tasks_from" not in include:
            yield task["vars"]["container_service"]


if __name__ == "__main__":
    unittest.main()
