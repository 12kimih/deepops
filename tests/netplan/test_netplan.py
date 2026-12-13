"""roles/netplan on scratch configurations, under --check: what it writes, what it sets
aside, that every change goes through the way back (apply.yml), staged and checked by
netplan's generator first, and what apply.yml refuses: a change to the link the run comes
in on, a change while an earlier one is unfinished, several hosts at once. The filter
that decides which definitions carry a link is tested on its own below."""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import host_guard  # noqa: E402
import in_tree  # noqa: E402
import controller_platform  # noqa: E402

changes = in_tree.load("plugins/filter/netplan.py").netplan_connection_changes

CONFIG = {
    "version": 2,
    "renderer": "networkd",
    "ethernets": {"eth0": {"addresses": ["10.0.0.5/16"], "dhcp4": False}},
}
HAND = (
    "network:\n  version: 2\n  renderer: networkd\n  ethernets:\n    eth0: {dhcp4: false, addresses: [%s]}\n"
)
PLAY = """
- hosts: localhost
  connection: local
  gather_facts: false
  roles: [netplan]
  post_tasks:
    - ansible.builtin.debug:
        msg: "DECIDED={{ {'differs': netplan_differs | bool, 'foreign': netplan_foreign | map('basename') | list} | to_json | b64encode }}"
"""


@controller_platform.ported("netplan")
class Netplan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.dir = self.base / "netplan"
        self.dir.mkdir()
        (self.base / "play.yml").write_text(PLAY)

    def play(self, config=CONFIG, hosts="localhost,", session=None, play="play.yml", **more):
        extra = {"netplan_dir": str(self.dir), "deepops_state_dir": str(self.base), "netplan_config": config,
                 "netplan_wait_online": False, "netplan_rollback_dir": str(self.base / "rollback"),
                 "netplan_stage_dir": str(self.base / "stage"), "ansible_connection": "local", **more}  # fmt: skip
        env = unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles"))
        env.pop("SSH_CONNECTION", None)
        if session:
            env["SSH_CONNECTION"] = session
        return subprocess.run(
            ["ansible-playbook", "-i", hosts, "--check", str(self.base / play), "-e", json.dumps(extra)],
            cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT, env=env,
        )  # fmt: skip

    def check(self, **kwargs):
        done = self.play(**kwargs)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
        decided = json.loads(base64.b64decode(re.search(r"DECIDED=([A-Za-z0-9+/=]+)", done.stdout).group(1)))
        return decided, done.stdout

    def refused(self, text, **kwargs):
        done = self.play(**kwargs)
        self.assertNotEqual(done.returncode, 0, done.stdout[-2000:])
        self.assertIn(text, done.stdout)
        self.assertNotIn("Arm the way back", done.stdout)
        return done.stdout

    def test_a_host_already_configured_so_is_left_alone(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.5/16")  # another layout, same data
        (self.dir / "60-bmc-mgmt.yaml").write_text("# Ansible managed\nnetwork:\n  version: 2\n")
        decided, out = self.check()
        self.assertEqual(decided, {"differs": False, "foreign": []})
        self.assertIn("changed=0", out)

    def test_a_file_no_deepops_role_wrote_is_set_aside_through_the_way_back(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.5/16")
        (self.dir / "60-bmc-mgmt.yaml").write_text("# Ansible managed\nnetwork:\n  version: 2\n")
        (self.dir / "90-NM-x.yaml").write_text("network:\n  version: 2\n")
        decided, out = self.check()
        self.assertEqual(decided, {"differs": False, "foreign": ["90-NM-x.yaml"]})
        self.assertIn("Arm the way back", out)
        self.assertNotIn(
            "Write ", out.split("Set aside the files", 1)[0].split("Keep what to go back to", 1)[1]
        )

    def test_netplan_s_networkmanager_profiles_go_only_where_networkmanager_is_not(self):
        """netplan apply starts NetworkManager whenever a profile of netplan's was there
        before it ran, and fails where it is not installed (2026-12-14)."""
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.5/16")
        (self.dir / "90-NM-x.yaml").write_text("network:\n  version: 2\n")
        profiles = self.base / "nm"
        profiles.mkdir()
        (profiles / "netplan-NM-x.nmconnection").write_text("")
        (profiles / "other.nmconnection").write_text("")
        paths = {"netplan_nm_profiles_dir": str(profiles), "netplan_nm_binary": str(self.base / "no-such")}
        _, out = self.check(**paths)
        dropped = out.split("Drop them where NetworkManager is not installed", 1)[1].split("TASK", 1)[0]
        self.assertIn("netplan-NM-x.nmconnection", dropped)
        self.assertNotIn("other.nmconnection", dropped)
        _, out = self.check(**{**paths, "netplan_nm_binary": str(self.base / "play.yml")})
        self.assertNotIn("netplan-NM-x.nmconnection", out)

    def test_a_change_is_written_and_applied_with_the_way_back(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.9/16")
        decided, out = self.check()
        self.assertEqual(decided, {"differs": True, "foreign": []})
        steps = ["Check netplan accepts the staged configuration", "Refuse a change to the link",
                 "Keep what to go back to", "way_back : Arm the way back", "Write ", "Preview applying",
                 "Disarm the way back"]  # fmt: skip
        positions = [out.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions), "staged and checked, then armed, then written")

    def test_netplan_refuses_a_broken_change_before_anything_is_armed(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.9/16")
        self.refused("Check netplan accepts the staged configuration",
                     config={**CONFIG, "ethernets": {"eth0": {"addresses": ["not-an-address"]}}})  # fmt: skip

    def test_a_change_to_the_link_of_the_session_is_refused_unless_allowed(self):
        # The session's client is reached over the default route's interface; a change
        # to its definition is refused, and allowed when the operator says so.
        dev = subprocess.run(["ip", "-o", "route", "get", "192.0.2.1"], capture_output=True, text=True).stdout
        dev = re.search(r" dev (\S+)", dev).group(1)
        (self.dir / "01-netcfg.yaml").write_text(HAND.replace("eth0", dev) % "10.0.0.9/16")
        config = {**CONFIG, "ethernets": {dev: {"addresses": ["10.0.0.5/16"], "dhcp4": False}}}
        out = self.refused("the interface this run", config=config, session="192.0.2.1 50000 192.0.2.2 22")
        self.assertIn(f"ethernets.{dev}: addresses", out)
        self.check(
            config=config, session="192.0.2.1 50000 192.0.2.2 22", netplan_allow_connection_change=True
        )
        # Another device's change passes with the same session.
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.9/16")
        self.check(session="192.0.2.1 50000 192.0.2.2 22")

    def test_an_unfinished_earlier_change_stops_the_next(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.9/16")
        (self.base / "rollback").mkdir()
        (self.base / "rollback" / "rolled-back").write_text("rolled back at T: netplan apply exited 1\n")
        out = self.refused("An earlier change of the network")
        self.assertIn("netplan apply exited 1", out)

    def test_two_hosts_at_once_are_refused(self):
        (self.dir / "01-netcfg.yaml").write_text(HAND % "10.0.0.9/16")
        (self.base / "all.yml").write_text(PLAY.replace("hosts: localhost", "hosts: all"))
        self.refused("one host at a time", hosts="localhost,other,", play="all.yml")


class ConnectionChanges(unittest.TestCase):
    BASE = {"renderer": "networkd",
            "ethernets": {"up0": {"match": {"macaddress": "aa:bb:cc:00:00:01"}, "set-name": "up0",
                                  "addresses": ["192.0.2.5/24"], "nameservers": {"addresses": ["192.0.2.53"]}},
                          "mem1": {}, "mem2": {}, "other": {"addresses": ["198.51.100.1/24"]}},
            "bonds": {"bond0": {"interfaces": ["mem1", "mem2"], "addresses": ["10.9.0.5/16"]}},
            "vlans": {"vl7": {"id": 7, "link": "bond0"}}}  # fmt: skip

    def after(self, path, value):
        import copy

        net = copy.deepcopy(self.BASE)
        node = net
        for key in path[:-1]:
            node = node[key]
        if value is None:
            node.pop(path[-1])
        else:
            node[path[-1]] = value
        return net

    def test_the_link_its_routes_and_what_it_rests_on(self):
        self.assertEqual(changes(self.BASE, self.after(("ethernets", "up0", "addresses"), ["192.0.2.6/24"]), "up0"),
                         ["ethernets.up0: addresses"])  # fmt: skip
        # A VLAN rests on a bond, which rests on its members: a member removed is a change.
        self.assertEqual(
            changes(self.BASE, self.after(("ethernets", "mem2"), None), "vl7"), ["ethernets.mem2 removed"]
        )
        self.assertEqual(
            changes(self.BASE, self.after(("bonds", "bond0", "addresses"), []), "vl7"),
            ["bonds.bond0: addresses"],
        )

    def test_what_does_not_carry_the_link_passes(self):
        self.assertEqual(changes(self.BASE, self.after(("ethernets", "other", "addresses"), []), "up0"), [])
        self.assertEqual(changes(self.BASE, self.after(("ethernets", "up0", "nameservers"), {}), "up0"), [])
        self.assertEqual(
            changes(self.BASE, self.after(("ethernets", "new0"), {"addresses": ["10.1.0.1/24"]}), "up0"), []
        )
        # An interface netplan does not configure is not netplan's to cut.
        self.assertEqual(changes(self.BASE, self.BASE, "wg9"), [])

    def test_a_definition_that_comes_to_match_the_link_is_a_change(self):
        after = self.after(("ethernets", "new0"), {"match": {"name": "up*"}, "addresses": ["10.1.0.1/24"]})
        self.assertEqual(changes(self.BASE, after, "up0"), ["ethernets.new0 added"])


class Background(unittest.TestCase):
    def test_the_way_back_is_disarmed_only_after_the_apply_job(self):
        """netplan apply runs in the background (poll: 0) with the kept root as --state;
        confirm was given no job, so it disarmed and deleted that root while apply could
        still run. way_back's own test runs confirm with a job."""
        import yaml

        tasks = yaml.safe_load((ROOT / "roles/netplan/tasks/apply.yml").read_text())
        apply = next(t for t in tasks if t.get("name") == "Apply the change")
        self.assertEqual((apply["poll"], apply["register"]), (0, "netplan_apply_job"))
        confirm = next(t for t in tasks if t.get("name") == "Reach the host again and disarm the way back")
        self.assertEqual(confirm["ansible.builtin.include_role"]["tasks_from"], "confirm")
        self.assertEqual(
            confirm["vars"]["way_back_job"], "{{ netplan_apply_job.ansible_job_id | default('') }}"
        )


# The role's tasks without its platform gate (the suite may run on a platform the role is
# not ported to): with netplan_config empty nothing in them reaches the host.
MANAGER_PLAY = f"""
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: [{ROOT}/roles/netplan/defaults/main.yml, {ROOT}/roles/netplan/vars/main.yml]
  tasks:
    - ansible.builtin.include_tasks: {ROOT}/roles/netplan/tasks/main.yml
    - ansible.builtin.debug:
        msg: "LOOKED={{{{ netplan_other_manager is not skipped }}}}"
"""


class Manager(unittest.TestCase):
    def test_the_renderers_of_a_merged_configuration(self):
        services = in_tree.load("plugins/filter/netplan.py").netplan_renderer_services
        self.assertEqual(services({}), ["systemd-networkd"])
        self.assertEqual(services({"renderer": "NetworkManager", "ethernets": {"e": {}}}), ["NetworkManager"])
        # A file of another role names its own renderer for its device.
        both = {"renderer": "networkd", "ethernets": {"e": {}, "bmc": {"renderer": "NetworkManager"}}}
        self.assertEqual(services(both), ["NetworkManager", "systemd-networkd"])
        self.assertEqual(services({"nm-devices": {"x": {}}}), ["NetworkManager", "systemd-networkd"])

    def test_a_host_without_netplan_config_masks_nothing(self):
        """The manager was stopped and masked even where netplan_config was empty: on a
        host the role leaves alone it may be the one carrying the network."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "play.yml").write_text(MANAGER_PLAY)
            extra = {"netplan_config": {}, "netplan_conflicting_manager": "NetworkManager",
                     "deepops_state_dir": tmp, "netplan_dir": f"{tmp}/etc/netplan"}  # fmt: skip
            done = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "--check", str(Path(tmp, "play.yml")), "-e", json.dumps(extra)],
                cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
                env=unrecorded.env(ANSIBLE_ROLES_PATH=str(ROOT / "roles")),
            )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        self.assertIn("LOOKED=False", done.stdout)

    def refuse(self, manager, merged):
        import role_tasks

        return role_tasks.run(
            "roles/netplan/tasks/main.yml", ["Refuse to mask a manager that renders the network"],
            {"netplan_conflicting_manager": manager, "netplan_other_manager": {"rc": 0},
             "netplan_merged": {"results": [{"stdout": ""}, {"stdout": merged}]}},
        )  # fmt: skip

    def test_the_manager_that_renders_is_never_masked(self):
        merged = "network:\n  version: 2\n  renderer: NetworkManager\n  ethernets:\n    e: {dhcp4: true}\n"
        code, out = self.refuse("NetworkManager", merged)
        self.assertNotEqual(code, 0, out)
        self.assertIn("masking it would stop the network", " ".join(out.split()))
        self.assertNotEqual(self.refuse("NetworkManager.service", merged)[0], 0)
        self.assertEqual(self.refuse("systemd-networkd", merged)[0], 0)
        # No renderer named: networkd renders, so its own service is refused.
        self.assertNotEqual(self.refuse("systemd-networkd", "network:\n  version: 2\n")[0], 0)
        self.assertEqual(self.refuse("NetworkManager", "network:\n  version: 2\n")[0], 0)


class WayBack(unittest.TestCase):
    """The rollback the timer runs and the undo the rescue runs (roles/way_back with
    netplan's scripts, as apply.yml gives them), on scratch directories with a stand-in
    for netplan."""

    def setUp(self):
        import yaml

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.keep, self.dir, self.bin = self.base / "kept", self.base / "netplan", self.base / "bin"
        restore = yaml.safe_load((ROOT / "roles/netplan/vars/main.yml").read_text())["_netplan_restore"]
        tasks = yaml.safe_load((ROOT / "roles/netplan/tasks/apply.yml").read_text())
        given = next(t for t in tasks if t.get("name") == "Refuse while an earlier change is unfinished")[
            "vars"
        ]

        def render(text):
            text = text.replace("{{ _netplan_restore }}", restore)
            return text.replace("{{ netplan_dir | quote }}", str(self.dir))

        arm = yaml.safe_load((ROOT / "roles/way_back/tasks/arm.yml").read_text())
        armed = next(t for t in arm if t.get("name") == "Arm the way back")["change_command"]["argv"]
        self.rollback = armed[armed.index("-c") + 1].replace(
            "{{ way_back_restore }}", render(given["way_back_restore"])
        )
        abort = yaml.safe_load((ROOT / "roles/way_back/tasks/abort.yml").read_text())
        undo = next(t for t in abort if t.get("name") == "Put back what was kept")["change_command"]["argv"]
        self.undo = undo[undo.index("-c") + 1].replace(
            "{{ way_back_undo or way_back_restore }}", render(given["way_back_undo"])
        )
        (self.keep / "etc/netplan").mkdir(parents=True)
        self.dir.mkdir()
        self.bin.mkdir()
        (self.keep / "etc/netplan/01.yaml").write_text("old 01\n")
        (self.keep / "etc/netplan/60.yaml").write_text("old 60\n")
        (self.dir / "01.yaml").write_text("new 01\n")
        (self.dir / "02.yaml").write_text("new 02\n")

    def sh(self, script, netplan_exit=0):
        stub = self.bin / "netplan"
        stub.write_text(f'#!/bin/sh\necho "$@" > {self.base}/netplan-args\nexit {netplan_exit}\n')
        stub.chmod(0o755)
        env = {"PATH": f"{self.bin}:" + host_guard.path("/usr/bin:/bin")}
        return subprocess.run(
            ["sh", "-c", script, "x", str(self.keep)], env=env, capture_output=True, text=True
        )

    def files(self, path):
        return {p.name: p.read_text() for p in sorted(path.iterdir()) if p.is_file()}

    def test_undo_puts_back_every_kept_file_and_only_those_and_applies_nothing(self):
        self.assertEqual(self.sh(self.undo).returncode, 0)
        self.assertEqual(self.files(self.dir), {"01.yaml": "old 01\n", "60.yaml": "old 60\n"})
        self.assertFalse((self.base / "netplan-args").exists())

    def test_the_rollback_keeps_the_tried_files_applies_with_them_and_records_the_result(self):
        for code in (0, 1):
            with self.subTest(netplan_exit=code):
                (self.dir / "02.yaml").write_text("new 02\n")
                done = self.sh(self.rollback, netplan_exit=code)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual(self.files(self.dir), {"01.yaml": "old 01\n", "60.yaml": "old 60\n"})
                self.assertIn("02.yaml", self.files(self.keep / "tried/etc/netplan"))
                self.assertEqual(
                    (self.base / "netplan-args").read_text().split(),
                    ["apply", "--state", f"{self.keep}/tried"],
                )
                record = (self.keep / "rolled-back").read_text()
                self.assertRegex(record, rf"rolled back at .*: exited {code}")
                self.assertIn(f"netplan apply exited {code}", record)

    def test_a_restore_that_cannot_copy_is_recorded_and_applies_nothing(self):
        (self.keep / "etc/netplan/01.yaml").chmod(0)
        done = self.sh(self.rollback)
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not restore", (self.keep / "rolled-back").read_text())
        self.assertFalse((self.base / "netplan-args").exists())


if __name__ == "__main__":
    unittest.main()
