"""roles/container_service: a container's unit goes and comes back with Docker.

PartOf=docker.service stops it when docker.service stops, and Restart=always does not
undo a stop; starting docker.service started nothing back, so a Docker stop and start
(by hand, or the docker role's socket repair) left every container down (2026-11-22).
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

    def test_nft_tables_come_back_with_nftables_too(self):
        nft = (ROOT / "roles/nft_table/templates/nft-table.service.j2").read_text()
        self.assertIn("PartOf=nftables.service", nft)
        self.assertIn("WantedBy=sysinit.target nftables.service", nft)

    def test_a_dead_api_fails_the_unit_visibly(self):
        self.assertIn("ExecStartPre=/usr/bin/docker info --format ok", TEMPLATE)
        self.assertIn("StartLimitBurst=5", TEMPLATE.split("[Service]")[0])
        self.assertIn("StartLimitIntervalSec=300", TEMPLATE.split("[Service]")[0])

    def unit(self, **service):
        keys = yaml.safe_load((ROOT / "roles/container_service/defaults/main.yml").read_text())[
            "container_service_keys"
        ]
        values = {
            "_container_service": {**keys, "unit": "docker.x.service", "image": "x@sha256:1", **service}
        }
        return render(TEMPLATE, {**role_defaults("deepops_paths"), **values, "ansible_managed": "managed"})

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

    def test_limits_render_when_set(self):
        limited = self.unit(cpus="0.5", memory="512m")
        self.assertIn("  --cpus=0.5 \\\n", limited)
        # swap included: --memory alone lets the container swap as much again
        self.assertIn("  --memory=512m --memory-swap=512m \\\n", limited)
        self.assertNotIn("--cpus", self.unit())
        self.assertNotIn("--memory", self.unit())

    def test_host_commands_run_before_each_start_one_word_each(self):
        """Grafana on a socket: a killed container leaves the socket, and the next one
        cannot listen ("bind: address already in use"); the unit removes it first."""
        unit = self.unit(exec_start_pre=[["/usr/bin/rm", "-f", "/run/x/x sock"]])
        self.assertIn('ExecStartPre=/usr/bin/rm "-f" "/run/x/x sock"\n', unit)
        self.assertLess(
            unit.index("ExecStartPre=-/usr/bin/docker rm %n"), unit.index("ExecStartPre=/usr/bin/rm")
        )
        self.assertEqual(self.unit().count("ExecStartPre="), 3)

    def test_a_condition_skips_the_unit_where_it_fails(self):
        """A node image holds GPU containers on its CPU nodes too: the unit is skipped
        there (ExecCondition=), not failed and retried."""
        unit = self.unit(exec_condition=[["/bin/sh", "-c", 'test "$x" = 100%']])
        self.assertIn('ExecCondition=/bin/sh "-c" "test \\"$$x\\" = 100%%"\n', unit)
        self.assertLess(unit.index("ExecCondition="), unit.index("ExecStartPre="))
        self.assertNotIn("ExecCondition=", self.unit())

    def test_each_argument_reaches_the_program_as_given(self):
        """2026-12-03: the args went into ExecStart raw, so systemd split one at a space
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

    def test_every_service_has_its_limits(self):
        """Each container service caps its CPUs and memory from its role's own defaults
        (<prefix>_max_cpu, <prefix>_max_memory), which a site can raise or clear: none
        runs unbounded beside the jobs and the logins, or hides a limit in options."""
        found = {}
        for path in tracked("roles/*/tasks/*.yml"):
            for service in services(yaml.safe_load(path.read_text()) or []):
                role = path.parts[-3]
                found[role] = service
                options = str(service.get("options", ""))  # a list, or a Jinja expression
                self.assertNotRegex(options, "--(cpus|memory)", f"{role}: limits in options")
                defaults = role_defaults(role)
                for key, suffix in (("cpus", "_max_cpu"), ("memory", "_max_memory")):
                    names = [n for n in defaults if n.endswith(suffix)]
                    self.assertEqual(len(names), 1, f"{role}: one {suffix} default")
                    self.assertEqual(service.get(key), "{{ %s }}" % names[0], f"{role}: {key}")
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
