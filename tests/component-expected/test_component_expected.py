"""scripts/deepops/component_expected.py: each host's expected component versions, from
each role's own record expression resolved with the role defaults and a config
(placeholder configs here), and its source digests, written as the textfile the alerts
read."""

import sys
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import component_expected  # noqa: E402
import component_playbooks  # noqa: E402
import local_scratch  # noqa: E402
from repo_scan import tracked  # noqa: E402
import settings  # noqa: E402


INVENTORY = """\
[slurm-master]
login1
[slurm-node]
node1
node2
[slurm-cluster:children]
slurm-master
slurm-node
"""


def config_dir(test, **group_vars):
    """A config directory: a placeholder inventory, and GROUP_VARS {group: {name: value}}."""
    path = local_scratch.directory("pins")
    test.addCleanup(local_scratch.remove, path)
    (path / "inventory").write_text(INVENTORY)
    (path / "group_vars").mkdir()
    for group, values in group_vars.items():
        (path / "group_vars" / f"{group}.yml").write_text(yaml.safe_dump(values))
    return path


class Promised(unittest.TestCase):
    """What the config says a host does, for the alert that compares it with the host: a
    window moved in the schedule and never deployed passed its hour unsaid (2026-12)."""

    def promised(self, files=None, **group_vars):
        path = config_dir(self, **group_vars)
        for name, text in (files or {}).items():
            (path / name).write_text(text)
        tree = settings.Tree(ROOT)
        config = settings.Config(settings.site_tree(path))
        rows = component_expected.promised(tree, config, settings.owners(tree, private=True), path)
        return rows["deepops_maintenance_window_expected_timestamp_seconds"], rows[
            "deepops_break_glass_expected_info"
        ]

    def test_the_window_of_the_schedule_and_the_hosts_that_report_last_resort_logins(self):
        lookup = "{{ lookup('ansible.builtin.file', inventory_dir ~ '/%s.yml') | from_yaml }}"
        window, hook = self.promised(
            {"schedule.yml": "maintenance: {start: 2027-01-05T02:00, end: 2027-01-05T03:00}\n"},
            all={"schedule": lookup % "schedule", "break_glass_users": ["spare"],
                 "maintenance_window_start": "{{ (schedule | schedule_window('maintenance')).start }}"},
        )  # fmt: skip
        start = int(time.mktime(time.strptime("2027-01-05T02:00", "%Y-%m-%dT%H:%M")))
        self.assertEqual(
            window, [({"for_host": "login1", "window": "maintenance"}, start)], "slurm-master[0] only"
        )
        self.assertEqual([labels["for_host"] for labels, _ in hook], ["login1", "node1", "node2"])

    def test_nothing_set_or_a_window_taken_back_promises_nothing(self):
        self.assertEqual(self.promised(), ([], []))
        window, _ = self.promised(
            all={"maintenance_window_start": "2027-01-05T02:00", "maintenance_window_state": "absent"}
        )
        self.assertEqual(window, [])


class Expressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exprs = component_expected.expressions()

    def test_each_is_a_registered_components_own_record(self):
        self.assertGreater(len(self.exprs), 10)
        self.assertLessEqual(set(self.exprs), set(component_playbooks.registry()))
        for name, expr in self.exprs.items():
            with self.subTest(component=name):
                found = [
                    p
                    for p in tracked("roles/*/tasks/*.yml")
                    if f"component_record_name: {name}\n" in p.read_text() and expr in p.read_text()
                ]
                self.assertTrue(found, "the expression is read from the role's own task")

    def test_two_tasks_recording_one_component_differently_are_refused(self):
        class Two(settings.Tree):
            def files(self, prefix=""):
                return ["roles/a/tasks/main.yml", "roles/b/tasks/main.yml"]

            def text(self, rel):
                version = "{{ a_version }}" if "/a/" in rel else "{{ b_version }}"
                return (
                    "- ansible.builtin.include_role: {name: component_record}\n"
                    f'  vars: {{component_record_name: x, component_record_action: present, component_record_version: "{version}"}}\n'
                )

        with self.assertRaisesRegex(ValueError, "x: roles/a/tasks/main.yml and roles/b/tasks/main.yml"):
            component_expected.expressions(Two(ROOT))


class Expected(unittest.TestCase):
    def pins(self, **group_vars):
        return component_expected.state(config_dir(self, **group_vars)).versions

    def test_the_defaults_render_for_every_host(self):
        pins = self.pins()
        self.assertTrue(pins)
        for host, row in pins.items():
            for component, version in row.items():
                if not isinstance(version, component_expected.Unchecked):
                    self.assertNotIn("{{", version, (host, component))
        docker = settings.owners()["docker_engine_version"].value
        self.assertEqual({row["docker"] for row in pins.values()}, {docker})

    def test_the_config_and_its_groups_override(self):
        pins = self.pins(all={"nvidia_driver_branch": "999"}, **{"slurm-node": {"enroot_version": "9.9.9"}})
        self.assertEqual({row["nvidia_driver"] for row in pins.values()}, {"999"})
        nodes = {"node1", "node2"}
        release = settings.owners()["enroot_release"].value
        for host, row in pins.items():
            want = f"9.9.9-{release}" if host in nodes else None
            if want:
                self.assertEqual(row["enroot"], want, host)
            else:
                self.assertFalse(row["enroot"].startswith("9.9.9"), host)

    def test_what_only_the_host_knows_is_unchecked_with_the_reason(self):
        out = component_expected.render("{{ ansible_facts.distribution_version }}", {})
        self.assertIsInstance(out, component_expected.Unchecked)
        self.assertIn("ansible_facts", out)
        vaulted = component_expected.render("{{ v }}", {"v": settings.Vault("$ANSIBLE_VAULT;1.1;AES256\n00")})
        self.assertIsInstance(vaulted, component_expected.Unchecked)

    def test_a_vaulted_value_is_set_its_content_unknown(self):
        """A switch on whether a token is set is decided without decrypting it
        (cluster_person_notices, slurm_enable_job_notices): read as none, job notices
        were expected absent where they run."""
        v = {"v": settings.Vault("$ANSIBLE_VAULT;1.1;AES256\n00")}
        for expr in (
            "{{ (v | default('', true)) | length > 0 }}",
            "{{ v | length > 0 }}",
            "{{ v is defined }}",
        ):
            self.assertEqual(component_expected.render(expr, v), "True", expr)
        for expr in ("{{ v ~ 'a' }}", "{{ [v] }}", "{{ v | b64encode }}", "{{ v[:4] }}"):
            self.assertIsInstance(component_expected.render(expr, v), component_expected.Unchecked, expr)

    def test_a_broken_expression_is_said_never_read_as_only_the_host_knows(self):
        # Read as "only the host knows", the component's version went unwatched.
        for expr in ("{{ v | no_such_filter }}", "{{ v + }}"):
            with self.subTest(expr=expr):
                self.assertIsInstance(component_expected.render(expr, {"v": "1"}), component_expected.Broken)
        self.assertNotIsInstance(component_expected.render("{{ nope }}", {}), component_expected.Broken)
        state = component_expected.State(
            {"n1": {"a": component_expected.Broken("the expression fails: x")}}, {}
        )
        lines = component_expected.report(state, state, {})
        self.assertEqual(
            lines[0],
            "components: a: no expected version on n1, the expression fails: x: fix it, it is not checked",
        )

    def test_a_setting_built_from_settings_renders_through_them(self):
        values = {"a": "1.{{ b }}", "b": "{{ c }}-x", "c": "2"}
        self.assertEqual(component_expected.render("{{ a | regex_replace('-x$', '') }}", values), "1.2")


class Handed(unittest.TestCase):
    """What a template is handed: Ansible walks every variable at each template it renders,
    so it gets the settings it can read, and gives what it gave with all of them."""

    SETTINGS = {
        "a": "{{ b }}-{{ c.d }}",
        "b": "{{ e | default('none') }}",
        "c": {"d": "{{ [f, 'x'] | join }}", "g": 1},
        "e": 5,
        "f": "y",
        "name": "f",
        "rest": "{{ gone }}",
    }

    def test_the_settings_it_reads_to_any_depth(self):
        values = component_expected.Values(self.SETTINGS)
        self.assertEqual(values.read_by("{{ a }}"), {"a", "b", "c", "e", "f"})
        self.assertEqual(values.read_by(["x", {"k": "{{ f }}"}]), {"f"})
        self.assertEqual(values.read_by("no template"), set())
        self.assertEqual(component_expected.render("{{ a }}", values), "5-yx")

    def test_one_that_reads_by_a_name_made_as_it_runs_is_handed_all(self):
        values = component_expected.Values(self.SETTINGS)
        for expr in ("{{ vars['na' ~ 'me'] }}", "{{ lookup('ansible.builtin.vars', 'na' ~ 'me') }}"):
            self.assertEqual(values.read_by(expr), set(values), expr)

    def test_a_changed_setting_is_read_again(self):
        values = component_expected.Values(self.SETTINGS)
        self.assertEqual(component_expected.render("{{ b }}", values), "5")
        values["e"] = "{{ f }}"
        self.assertEqual(component_expected.render("{{ b }}", values), "y")

    def test_an_undefined_name_below_is_said_by_its_name(self):
        got = component_expected.render("{{ rest }}", component_expected.Values(self.SETTINGS))
        self.assertIsInstance(got, component_expected.Unchecked)
        self.assertIn("gone", got)


class Desired(unittest.TestCase):
    """2026-12-02: a component never deployed whole on a host went unseen (master's
    rsyslog config from June). The state each host should have is the deploy's own map
    (components_desired over the registry), switches resolved from the config."""

    def states(self, **group_vars):
        return component_expected.state(config_dir(self, **group_vars)).states

    def test_a_switch_puts_its_component_on_its_group_only(self):
        on = self.states(all={"slurm_enable_rsyslog_server": True, "slurm_enable_rsyslog_client": True})
        self.assertEqual(on["login1"]["rsyslog_server"], "present", "the first of slurm-master")
        self.assertEqual(on["node1"]["rsyslog_server"], "absent")
        self.assertEqual({on[h]["rsyslog_client"] for h in ("node1", "node2")}, {"present"})
        off = self.states(all={"slurm_enable_rsyslog_server": False})
        self.assertEqual(off["login1"]["rsyslog_server"], "absent")

    def test_every_registered_component_has_a_state_on_every_host(self):
        states = self.states()
        registry = component_playbooks.registry()
        # But one present only where the host has its hardware: only the host's facts say.
        hardware = {name for name, entry in registry.items() if (entry or {}).get("hardware")}
        self.assertEqual(hardware, {"dcgm_exporter", "ipmi_exporter", "rdma_core"})
        for host, row in states.items():
            self.assertLessEqual(set(registry) - hardware, set(row), host)
            self.assertLessEqual(
                set(row.values()), {"present", "absent", "kept", "unmanaged", "if-hardware"}, host
            )

    def test_a_component_no_switch_decides_is_present_where_its_kinds_deploy_runs_it(self):
        """2026-12-13: the boot target, the locale and the rest outside the registry had no
        state, so a host that never had one deployed whole went unsaid."""
        states = self.states()
        registry = component_playbooks.registry()
        for host in ("login1", "node1", "node2"):
            self.assertEqual(states[host]["default_target"], "present", host)
            self.assertEqual(states[host]["locale"], "present", host)
            self.assertNotIn("mofed", states[host], "no deploy imports its playbook")
            self.assertNotIn("default_target", registry)

    def test_a_role_its_play_applies_under_a_false_condition_is_left_alone(self):
        """2026-12-22: kerberos_client, applied only with a realm and configured nowhere,
        was present on every host, so each change of its code put five hosts behind."""
        off = self.states()
        self.assertEqual({off[h]["kerberos_client"] for h in off}, {"unmanaged"})
        on = self.states(all={"kerberos_client_realm_name": "EXAMPLE.ORG"})
        self.assertEqual({on[h]["kerberos_client"] for h in on}, {"present"})

    def test_the_gate_reads_each_entry_and_each_condition(self):
        values = component_expected.Values({"a": True, "b": False})
        gate = component_expected.gate
        self.assertIsNone(gate({"roles": ["x"]}, "y", values), "the play names it nowhere")
        self.assertTrue(gate({"roles": ["x"]}, "x", values), "named without a condition")
        self.assertTrue(gate({"roles": [{"role": "x", "when": "a"}]}, "x", values))
        self.assertFalse(gate({"roles": [{"role": "x", "when": ["a", "b"]}]}, "x", values))
        self.assertTrue(gate({"roles": [{"role": "x", "when": "b"}, {"role": "x"}]}, "x", values))
        self.assertTrue(gate({"roles": [{"role": "x", "when": "fact_only"}]}, "x", values), "unknown holds")


class Textfile(unittest.TestCase):
    def test_series_per_host_and_component_escaped_and_unchecked_named(self):
        current = component_expected.State(
            {"n1": {"a": 'v "1": two', "b": component_expected.Unchecked("needs a fact")}, "n2": {"a": "v2"}},
            {"n1": {"a": "d1", "b": "d2"}, "n2": {"a": "d3"}},
        )
        text = component_expected.textfile(current, {"a": "playbooks/a.yml"})
        self.assertIn("# Not checked: b: needs a fact", text)
        lines = [line for line in text.splitlines() if not line.startswith("#")]
        self.assertEqual(
            lines,
            [
                'deepops_component_expected_version_info{for_host="n1",component="a",version="v \\"1\\": two"} 1',
                'deepops_component_expected_version_info{for_host="n2",component="a",version="v2"} 1',
                'deepops_component_expected_source_info{for_host="n1",component="a",source="d1",playbook="playbooks/a.yml"} 1',
                'deepops_component_expected_source_info{for_host="n1",component="b",source="d2"} 1',
                'deepops_component_expected_source_info{for_host="n2",component="a",source="d3",playbook="playbooks/a.yml"} 1',
            ],
        )
        self.assertEqual(
            text, component_expected.textfile(current, {"a": "playbooks/a.yml"}), "the same each run"
        )

    def test_the_real_checkout_is_one_group_per_metric_as_node_exporter_reads_it(self):
        current = component_expected.state(config_dir(self))
        text = component_expected.textfile(current, {})
        typed, order, hosts = set(), [], set()
        for line in text.splitlines():
            if line.startswith("# TYPE "):
                typed.add(line.split()[2])
            elif line and not line.startswith("#"):
                name = line.split("{", 1)[0]
                self.assertIn(name, typed, "TYPE before the samples")
                if not order or order[-1] != name:
                    order.append(name)
                if 'for_host="' in line:
                    hosts.add(line.split('for_host="', 1)[1].split('"', 1)[0])
        self.assertEqual(
            order[:3],
            ["deepops_component_expected_version_info", "deepops_component_expected_source_info",
             "deepops_component_expected_state_info"],
        )  # fmt: skip
        self.assertEqual(hosts, {"login1", "node1", "node2"})

    def test_each_hosts_state_and_the_sites_holds(self):
        current = component_expected.State(
            {}, {}, holds={"n1": {"slurm": 'the "template" window'}}, unported={"os-1": ["b"], "os-2": []},
            states={"n1": {"a": "present", "b": "absent"}, "n2": {"a": "kept"}},
        )  # fmt: skip
        lines = [
            line for line in component_expected.textfile(current, {}).splitlines() if not line.startswith("#")
        ]
        self.assertEqual(
            lines,
            [
                'deepops_component_expected_state_info{for_host="n1",component="a",state="present"} 1',
                'deepops_component_expected_state_info{for_host="n1",component="b",state="absent"} 1',
                'deepops_component_expected_state_info{for_host="n2",component="a",state="kept"} 1',
                'deepops_component_held_info{for_host="n1",component="slurm",reason="the \\"template\\" window"} 1',
                'deepops_component_unported_info{platform="os-1",component="b"} 1',
            ],
        )

    def test_it_is_written_whole(self):
        out = local_scratch.directory("expected-write")
        self.addCleanup(local_scratch.remove, out)
        component_expected.write(out / "x.prom", "a 1\n")
        component_expected.write(out / "x.prom", "b 1\n")
        self.assertEqual([p.name for p in out.iterdir()], ["x.prom"], "no temporary file left")
        self.assertEqual((out / "x.prom").read_text(), "b 1\n")


class Changes(unittest.TestCase):
    def test_moved_versions_and_sources_name_their_hosts_and_playbooks(self):
        before = {"n1": {"enroot": "1"}, "n2": {"enroot": "1"}, "n3": {"lmod": "8"}}
        after = {"n1": {"enroot": "2"}, "n2": {"enroot": "2"}, "n3": {"lmod": "8"}}
        found = component_expected.changes(before, after)
        self.assertEqual(found, {"n1": [("enroot", "1", "2")], "n2": [("enroot", "1", "2")]})
        sources = component_expected.moved({"n3": {"lmod": "a"}}, {"n3": {"lmod": "b"}})
        self.assertEqual(sources, {"n3": ["lmod"]})
        lines = component_expected.describe(
            found, sources, {"enroot": "playbooks/e.yml", "lmod": "playbooks/l.yml"}
        )
        self.assertIn("  n1, n2:", lines)
        self.assertIn("    enroot: 1 -> 2", lines)
        self.assertIn("  n3: lmod", lines)
        self.assertIn("    uv run ansible-playbook -K playbooks/e.yml", lines)
        self.assertIn("    uv run ansible-playbook -K playbooks/l.yml", lines)

    def test_each_host_runs_its_own_playbook_and_a_held_one_is_named_apart(self):
        """people is applied by people.yml without a directory and by authentication.yml
        with one (people.yml refuses there): each site gets the one that runs
        (2026-11-28). A component the site holds back is never listed to run."""
        moved = {"n1": ["people", "slurm"]}
        lines = component_expected.describe(
            {}, moved, {"people": "{{ x }}", "slurm": "playbooks/s.yml"},
            per_host={"n1": {"people": "playbooks/a.yml"}}, holds={"n1": {"slurm": "the template window"}},
        )  # fmt: skip
        self.assertIn("    uv run ansible-playbook -K playbooks/a.yml", lines)
        self.assertNotIn("    uv run ansible-playbook -K playbooks/s.yml", lines)
        self.assertIn("    slurm: the template window (not held, deployed as ever: slurm_jobs)", lines)

    def test_a_hold_is_the_hosts_that_give_it_alone(self):
        """Two clusters of one inventory: one held Slurm back, and the other's was never
        behind."""
        slurm = "playbooks/slurm-cluster/slurm.yml"
        config = config_dir(self)
        (config / "host_vars").mkdir()
        (config / "host_vars/node1.yml").write_text("deepops_deploy_holds: {slurm: window}\n")
        state = component_expected.state(config)
        self.assertEqual(state.holds, {"node1": {"slurm": "window"}})
        lines = component_expected.describe({}, {h: ["slurm"] for h in ("node1", "node2")}, {},
                                            per_host=state.playbooks, holds=state.holds)  # fmt: skip
        self.assertIn(f"    uv run ansible-playbook -K {slurm}", lines)
        self.assertIn("    slurm: window (not held, deployed as ever: slurm_jobs) on node1", lines)
        lines = component_expected.describe(
            {}, {"node1": ["slurm"]}, {}, per_host=state.playbooks, holds=state.holds
        )
        self.assertNotIn(f"    uv run ansible-playbook -K {slurm}", lines)

    def test_a_shared_role_takes_the_fewest_of_its_playbooks_that_reach_its_hosts(self):
        """The package's own playbook runs on slurm-cluster; journald.yml, which pulls it in
        too, on every host: a host outside slurm-cluster is named the one that reaches it."""
        inventory = INVENTORY + "[kube]\nk1\n"
        path = config_dir(self)
        (path / "inventory").write_text(inventory)
        config = settings.Config(settings.site_tree(path))
        candidates = {"lib": [("playbooks/all.yml", ["{{ hostlist | default('all') }}"]),
                              ("playbooks/own.yml", ["{{ hostlist | default('slurm-cluster') }}"])]}  # fmt: skip
        rows, _ = component_expected.host_playbooks(
            config, settings.owners(private=True), {"lib": "playbooks/own.yml"}, shared=candidates
        )  # fmt: skip
        self.assertEqual({r["lib"] for r in rows.values()}, {"playbooks/all.yml"}, "one reaches them all")
        self.assertEqual(component_expected.cover({"a": {"h1", "h2"}, "own": {"h1", "h2"}, "k": {"h3"}}, "own"),
                         {"h1": "own", "h2": "own", "h3": "k"})  # fmt: skip
        hosts = {h for h in config.hosts}
        self.assertEqual(
            component_expected.targets(config, "slurm-cluster:!slurm-master", {}), {"node1", "node2"}
        )
        self.assertEqual(component_expected.targets(config, "all:&kube", {}), {"k1"})
        self.assertEqual(component_expected.targets(config, "{{ hostlist | default('all') }}", {}), hosts)
        # A group a play makes as it runs is the hosts of the play that makes it: a playbook
        # aimed at each cluster's primary controller is not judged to have none.
        self.assertEqual(component_expected.runtime_groups()["slurm-primary"], "slurm-master")
        masters = set(config.group_hosts["slurm-master"])
        self.assertEqual(
            component_expected.targets(config, "{{ hostlist | default('slurm-primary') }}", {}), masters
        )
        self.assertTrue(component_expected.someone(config, "slurm-primary"))
        lines = component_expected.describe(
            {}, {h: ["lib"] for h in rows}, {"lib": "playbooks/own.yml"}, per_host=rows
        )
        runs = [line for line in lines if " -K " in line]
        self.assertEqual(runs, ["    uv run ansible-playbook -K playbooks/all.yml"])

    def test_the_peoples_playbook_follows_the_directory(self):
        for service, want in (
            ("none", "playbooks/generic/people.yml"),
            ("ldap", "playbooks/generic/authentication.yml"),
        ):
            with self.subTest(directory_service=service):
                state = component_expected.state(config_dir(self, all={"directory_service": service}))
                self.assertEqual({row.get("people") for row in state.playbooks.values()}, {want})
        holds = component_expected.state(
            config_dir(self, all={"deepops_deploy_holds": {"slurm": "window"}})
        ).holds
        self.assertEqual(set(map(str, holds.values())), {"{'slurm': 'window'}"})

    def test_a_held_slurm_is_brought_its_job_scripts_by_their_own_playbook(self):
        """Without a hold slurm.yml brings both; under one, slurm-jobs.yml what is not held."""
        slurm, jobs = "playbooks/slurm-cluster/slurm.yml", "playbooks/slurm-cluster/slurm-jobs.yml"
        for holds, want in (({}, slurm), ({"slurm": "window"}, jobs)):
            with self.subTest(holds=holds):
                state = component_expected.state(config_dir(self, all={"deepops_deploy_holds": holds}))
                self.assertEqual({row["slurm"] for row in state.playbooks.values()}, {slurm})
                self.assertEqual({row["slurm_jobs"] for row in state.playbooks.values()}, {want})
                self.assertEqual({row["slurm_jobs"] for row in state.states.values()}, {"present"})
                text = component_expected.textfile(state, component_playbooks.playbooks())
                self.assertRegex(text, rf'component="slurm_jobs",source="\w+",playbook="{want}"')
                self.assertNotIn('held_info{component="slurm_jobs"', text)
                moved = {"node1": ["slurm", "slurm_jobs"]}
                lines = component_expected.describe({}, moved, component_playbooks.playbooks(),
                                                    per_host=state.playbooks, holds=state.holds)  # fmt: skip
                self.assertEqual([line.split(" -K ")[1] for line in lines if " -K " in line], [want])
                said = "    slurm: window (not held, deployed as ever: slurm_jobs)"
                self.assertEqual(said in lines, bool(holds), lines)
        self.assertEqual(component_playbooks.held("slurm", "r", {"slurm", "slurm_jobs"}), "slurm: r")
        self.assertEqual(component_playbooks.held("nhc", "r", {"nhc"}), "nhc: r")

    def test_what_others_need_runs_first_and_a_playbook_without_hosts_is_left_out(self):
        """fail2ban.yml refuses a host whose cluster_tools package is behind, so the list
        puts cluster-tools.yml before it; a Slurm site was told to run the Kubernetes ones."""
        first = component_playbooks.movers()
        self.assertEqual(first, ["playbooks/slurm-cluster/cluster-tools.yml", "playbooks/container/docker.yml",
                                 "playbooks/container/nvidia-container-toolkit.yml"])  # fmt: skip
        books = {"lib": first[0], "docker": first[1], "fail2ban": "playbooks/a.yml", "k8s": "playbooks/k.yml"}
        lines = component_expected.describe(
            {}, {"n1": list(books)}, books, first=first, nowhere={"playbooks/k.yml"}
        )
        runs = [line.split(" -K ")[1] for line in lines if " -K " in line]
        self.assertEqual(runs, [first[0], first[1], "playbooks/a.yml"])
        state = component_expected.state(config_dir(self))
        # A standalone server's, the homes' cleanup where no host holds the homes, and the
        # package mirror's where no host fetches it.
        self.assertEqual({p for p in state.nowhere if "/k8s-cluster/" not in p},
                         {"playbooks/generic/tigervnc.yml", "playbooks/utilities/home-leftovers.yml",
                          "playbooks/generic/package-mirror.yml"})  # fmt: skip
        self.assertNotIn("playbooks/utilities/ara-server.yml", state.nowhere)
        self.assertEqual({r["cluster_tools_lib"] for r in state.playbooks.values()}, {first[0]})

    def test_nothing_moved_says_so(self):
        same = {"n1": {"a": "1"}}
        self.assertEqual(
            component_expected.describe(
                component_expected.changes(same, same), component_expected.moved(same, same), {}
            ),
            ["components: no host's expected version or source changed"],
        )

    def test_a_version_that_became_unchecked_is_not_a_change(self):
        found = component_expected.changes(
            {"n1": {"a": "1"}}, {"n1": {"a": component_expected.Unchecked("fact")}}
        )
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()
