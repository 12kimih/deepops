"""roles/nvidia-dgx-firmware: the update stops the GPU services and unloads the driver, so
a Slurm node is refused unless drained; the update's JSON is read as a mapping (a reboot
it needs is asked for); its outcome is judged right; a component is out of date only by
its Up-To-Date column; and dcgmi asks the host engine on its socket."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import ROOT, condition, load, render, role_defaults  # noqa: E402
from repo_scan import tracked  # noqa: E402

ROLE = "roles/nvidia-dgx-firmware"
VARS = yaml.safe_load((ROOT / ROLE / "vars/main.yml").read_text())
PARSER = ROOT / ROLE / "files/parse_manifest.py"


def named(path, name):
    def walk(items):
        for t in items or []:
            if t.get("name") == name:
                return t
            for key in ("block", "rescue", "always"):
                found = walk(t.get(key))
                if found:
                    return found
        return None

    found = walk(load(f"{ROLE}/tasks/{path}"))
    if found is None:
        raise LookupError(f"{path}: no task {name}")
    return found


def tasks_in(items):
    """Every task of a tasks file, those of its blocks too."""
    for t in items or []:
        yield t
        for key in ("block", "rescue", "always"):
            yield from tasks_in(t.get(key))


def parsed(lines):
    """parse_manifest.py parse_update_json over the update's output LINES (dicts)."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "fw-update.json"
        out.write_text("".join(json.dumps(line) + "\n" for line in lines))
        done = subprocess.run([sys.executable, str(PARSER), "parse_update_json", str(out)],
                              capture_output=True, text=True, check=True)  # fmt: skip
    return done.stdout


class Terminal(unittest.TestCase):
    def test_a_container_run_with_a_terminal_asks_ssh_for_one(self):
        """`docker run -t` ends where its stdin is no terminal. The pinned ssh plugin passes
        -tt for a task without pipelining whose use_tty is on; ansible.cfg has both the other
        way for every other task."""
        ours = {"ansible_pipelining": False, "ansible_ssh_use_tty": True}
        runs = []
        for path in tracked(f"{ROLE}/tasks/*.yml"):
            runs += [(path.name, t) for t in tasks_in(yaml.safe_load(path.read_text()))
                     if re.search(r"docker run[^|]* -(ti|it)\b", str(t.get("ansible.builtin.shell", "")))]  # fmt: skip
        self.assertEqual(len(runs), 3)
        for name, task in runs:
            with self.subTest(name, task=task["name"]):
                self.assertEqual({k: task.get("vars", {}).get(k) for k in ours}, ours)


class DrainGate(unittest.TestCase):
    def test_the_update_refuses_an_undrained_node_before_it_stops_anything(self):
        (block,) = [t for t in load(f"{ROLE}/tasks/main.yml") if "block" in t]
        tasks = block["block"]
        names = [t.get("name") for t in tasks]
        gate = next(t for t in tasks if (t.get("include_role") or {}).get("tasks_from") == "require_drained")
        self.assertEqual(gate["include_role"]["name"], "maintenance")
        self.assertEqual(gate["when"], "update_firmware")
        self.assertEqual(names.index(gate["name"]), 0, "before the diagnostics and the stops")
        self.assertLess(names.index(gate["name"]), names.index("Stop system services"))


class UpdateOutput(unittest.TestCase):
    def fw_update_json(self, lines):
        t = named("update-firmware.yml", "Store FW update JSON output")
        return render(t["set_fact"]["fw_update_json"], {"update_output": {"stdout": parsed(lines)}})

    def test_a_reboot_the_update_needs_is_asked_for(self):
        fw = self.fw_update_json([{"State": "Running", "Message": "Reboot required to activate"},
                                  {"State": "Done", "Message": "Update complete"}])  # fmt: skip
        when = named("update-firmware.yml", "Register reboot as required")["when"]
        self.assertTrue(condition(when, {"fw_update_json": fw}))
        self.assertFalse(
            condition(when, {"fw_update_json": self.fw_update_json([{"State": "Done", "Message": "ok"}])})
        )

    def test_only_a_finished_update_is_a_success(self):
        fail = named("verify-firmware.yml", "Fail when the firmware update did not finish")
        for state, fails in (("Done", False), ("Failed", True), ("Canceled", True), ("Unknown", True)):
            fw = self.fw_update_json([{"State": state, "Message": "m"}])
            self.assertEqual(condition(fail["when"], {"fw_update_json": fw}), fails, state)
        success = named("verify-firmware.yml", "FW Update Check")
        self.assertNotIn("when", success, "said after the failure, never when the update failed")

    def test_firmware_still_out_of_date_fails_the_check(self):
        block = named(
            "verify-firmware.yml",
            "Ensure firmware was updated and everything is up-to-date. Skip if force update was used.",
        )
        self.assertTrue(any("fail" in t for t in block["rescue"]), "the rescue reports and still fails")
        self.assertTrue(condition(block["when"], {"target_fw": "all", "force_update": False}))
        self.assertFalse(condition(block["when"], {"target_fw": "all", "force_update": True}))


SHOW_VERSION = """\
Onboard Storage
  Model             Running Version   Manifest Version   Up-To-Date
  SAMSUNG MZ1L2     GDC7302Q          GDC7302Q           yes
Mellanox ConnectX
  Unknown device    None              None               yes
"""


class OutOfDate(unittest.TestCase):
    def needs(self, text, force=False, inactive=False):
        name = f"Register firmware as needing upgrade - {'including' if inactive else 'skipping'} inactive"
        t = named("check-firmware.yml", name)
        out = {"stdout": text}
        values = {**VARS, "force_update": force, "inactive_update": inactive,
                  "firmware_versions_response": out, "firmware_versions_response_parsed": out}  # fmt: skip
        self.assertTrue(condition(t["when"], values), name)
        return render(t["set_fact"]["firmware_needs_upgrade"], values)

    def test_a_no_in_a_name_is_not_out_of_date(self):
        # "Unknown", "None" and "Mellanox ConnectX" all hold "no"; every column says yes.
        self.assertFalse(self.needs(SHOW_VERSION))
        self.assertFalse(self.needs(SHOW_VERSION, inactive=True))

    def test_a_component_whose_column_says_no_is(self):
        self.assertTrue(self.needs(SHOW_VERSION + "  BMC   1.0   1.1   no\n"))
        self.assertTrue(self.needs(SHOW_VERSION + "  BMC   1.0   1.1   no  ", inactive=True))

    def test_a_forced_update_always_runs(self):
        self.assertTrue(self.needs(SHOW_VERSION, force=True))


class Diagnostics(unittest.TestCase):
    def test_dcgmi_asks_the_host_engine_on_its_socket(self):
        socket = role_defaults("nvidia-dgx-firmware")["dcgm_hostengine_socket"]
        for t in load(f"{ROLE}/tasks/get-health.yml"):
            if "dcgmi" in str(t.get("shell")):
                with self.subTest(task=t["name"]):
                    shell = render(t["shell"], {"dcgm_hostengine_socket": socket, "fw_dir": "/f"})
                    self.assertIn(f"dcgmi diag --host unix://{socket} -r", shell)


class Docs(unittest.TestCase):
    PAGE = (ROOT / "docs/deepops/dgx-diagnostic-firmware.md").read_text()

    def test_the_page_says_what_the_role_does(self):
        self.assertIn("require_drained", self.PAGE)
        self.assertIn("reboot_request", self.PAGE)
        self.assertNotIn("grep no config", self.PAGE)
        self.assertNotIn("This is done automatically by the playbooks", self.PAGE)


if __name__ == "__main__":
    unittest.main()
