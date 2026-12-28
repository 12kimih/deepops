"""roles/slurm/tasks/job_submit.yml: a job_submit.lua Lua cannot parse replaced the
working one, and the check that slurmctld took it read its log from the offset noted
before, in whatever file had that name: after a rotation, the new file from the old
file's offset (nothing, or the middle of a line)."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "lib"), str(ROOT / "roles/slurm/tests")]
import bounds  # noqa: E402
import render_job_submit  # noqa: E402
import role_tasks  # noqa: E402
import yaml  # noqa: E402
from ansible.plugins.loader import init_plugin_loader  # noqa: E402
from ansible_yaml import load, render, role_variables, same_name  # noqa: E402

init_plugin_loader()  # the role's own command reads its files with a lookup
TASKS = load("roles/slurm/tasks/job_submit.yml")
BLOCK = TASKS[0]["block"]
POLICY = yaml.safe_load((ROOT / "roles/slurm/tests/job_submit_policy.yml").read_text())[
    "slurm_job_submit_policy"
]


def walk(items):
    for task in items:
        yield task
        yield from walk(task.get("block") or [])


def named(name):
    return next(t for t in walk(BLOCK) if same_name(t.get("name"), name))


class Compile(unittest.TestCase):
    def test_both_installs_are_checked_first(self):
        """The role's own is tried (Tried), a site's file compiled."""
        for name, module, check in (
            (
                "Render job_submit.lua",
                "template",
                "{{ _slurm_lua }} -e{{ _slurm_lua_try | quote }} %s",
            ),
            ("Install the site's own job_submit.lua", "copy", "{{ _slurm_luac }} -p %s"),
        ):
            self.assertEqual(named(name)[module]["validate"], check, name)
        names = [t.get("name") for t in BLOCK]
        self.assertLess(
            names.index("Install the Lua that checks the script"),
            names.index("Render job_submit.lua"),
        )

    def test_the_compiler_is_the_lua_the_packages_link(self):
        values = {**role_variables("slurm"), "ansible_facts": {"os_family": "Debian"}}
        self.assertEqual(values["slurm_deb_lua_dev"], "liblua5.4-dev")
        self.assertEqual(render(values["_slurm_luac"], values), "luac5.4")
        self.assertEqual(render(values["_slurm_lua_package"], values), "lua5.4")
        self.assertEqual(render(values["_slurm_lua"], values), "lua5.4")
        values["ansible_facts"] = {"os_family": "RedHat"}
        self.assertEqual(render(values["_slurm_luac"], values), "luac")

    @unittest.skipUnless(shutil.which("luac5.4") or shutil.which("luac"), "no luac here")
    def test_a_script_lua_cannot_parse_is_refused(self):
        luac = shutil.which("luac5.4") or shutil.which("luac")
        with tempfile.TemporaryDirectory() as d:
            good, bad = Path(d) / "good.lua", Path(d) / "bad.lua"
            good.write_text("function slurm_job_submit(job, part, uid) return slurm.SUCCESS end\n")
            bad.write_text("function slurm_job_submit(job, part, uid) return slurm.SUCCESS\n")
            self.assertEqual(subprocess.run([luac, "-p", str(good)], capture_output=True).returncode, 0)
            self.assertNotEqual(subprocess.run([luac, "-p", str(bad)], capture_output=True).returncode, 0)


@unittest.skipUnless(shutil.which("lua5.4") or shutil.which("lua"), "no Lua here")
class Tried(unittest.TestCase):
    """2026-12-26: only a syntax error was found before the script was put in place; one
    that fails as slurmctld loads it stops slurmctld at its next start. 2026-12-28: one that
    loaded wrote nil into the account of a job that named none, and every such job was
    refused; the check after the install submits as root, whose jobs keep their account."""

    GOOD = "function slurm_job_submit() return slurm.SUCCESS end\nfunction slurm_job_modify() return slurm.SUCCESS end\n"

    def load(self, text):
        task = named("Render job_submit.lua")
        family = "Debian" if shutil.which("lua5.4") else "RedHat"
        line = render(
            task["template"]["validate"],
            {
                **role_variables("slurm"),
                "role_path": str(ROOT / "roles/slurm"),
                "ansible_facts": {"os_family": family},
            },
        )
        with tempfile.TemporaryDirectory() as d:
            script = Path(d) / "job_submit.lua"
            script.write_text(text)
            # As Ansible does: the name filled in, then split as a shell would, no shell run.
            done = subprocess.run(
                shlex.split(line % script), capture_output=True, text=True, timeout=bounds.CHILD
            )
        return done.returncode, done.stderr

    def test_a_script_is_loaded_as_slurmctld_loads_it(self):
        self.assertEqual(self.load(render_job_submit.render(POLICY)), (0, ""))
        for good in (
            self.GOOD,
            self.GOOD + "slurm.log_info('x')\nlocal n = slurm.NO_VAL - 1\nreturn slurm.SUCCESS\n",
        ):
            self.assertEqual(self.load(good), (0, ""))
        for bad, why in (
            ("function slurm_job_submit(", "expected"),
            (self.GOOD + "nothing_there()\n", "nil value"),
            (self.GOOD + "return 1\n", "returned 1 on load"),
            ("function slurm_job_submit() end\n", "no function slurm_job_modify"),
        ):
            with self.subTest(why=why):
                code, err = self.load(bad)
                self.assertNotEqual(code, 0)
                self.assertIn(why, err)

    def test_the_ways_to_submit_end_without_an_error_whatever_the_site_sets(self):
        def without(*keys):
            return {k: v for k, v in POLICY.items() if k not in keys}

        accounts = {"accounts": {"cpu": "cpu", "gpu": "gpu"}}
        for name, policy in (
            ("no policy at all", {}),
            ("no accounts", without("accounts")),
            ("accounts", {**POLICY, **accounts}),
            ("accounts for the GPU nodes alone", {**POLICY, "accounts": {"gpu": "gpu"}}),
            ("any number of GPUs", {**without("gpus_per_node"), **accounts}),
            ("neither", without("accounts", "gpus_per_node")),
            ("a last time tier with an end", {**POLICY, "time_qos": [{"qos": "short", "max": "0:10"}]}),
        ):
            with self.subTest(name):
                self.assertEqual(self.load(render_job_submit.render(policy)), (0, ""))

    def test_a_script_that_fails_on_a_job_is_refused(self):
        """The line of 2026-12-28, and others that end the hook for some jobs alone."""
        text = render_job_submit.render(POLICY)
        site = "local account = account_of(partition, kind)\n"
        self.assertIn(site, text)
        for bad, why in (
            (text.replace(site, site + "        job_desc.account = account\n"), "nil written to account"),
            (self.GOOD.replace("submit() return", "submit(job) job.qos = nil return"), "nil written to qos"),
            (
                self.GOOD.replace("modify() return", "modify(job) local n = job.nope + 1 return"),
                "arithmetic on a nil",
            ),
            (self.GOOD.replace("submit() return slurm.SUCCESS", "submit() return"), "submit or change a job"),
        ):
            with self.subTest(why=why):
                code, err = self.load(bad)
                self.assertNotEqual(code, 0)
                self.assertIn(why, err)

    def refused(self, d, changed):
        """The exit status and output of the way back from a script slurmctld refused, which this
        run wrote (CHANGED) or an earlier one."""
        return role_tasks.run(
            "roles/slurm/tasks/job_submit.yml", ["Put the script before it back", "Refuse a script slurmctld could not load"],
            {"slurm_config_dir": d, "slurm_job_submit_before": {"content": "b2xkCg=="},
             "slurm_job_submit_rendered": {"changed": changed}, "slurm_job_submit_copied": {"changed": False},
             "slurm_job_submit_logged": {"stdout_lines": ["error: x, using previous script"]}},
        )  # fmt: skip

    def test_one_slurmctld_refused_is_taken_back(self):
        # What was read before is the script before it only where this run wrote the refused one.
        for changed, left, said in (
            (True, "old\n", "is back"),
            (False, "new\n", "an earlier run wrote this one"),
        ):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as d:
                (Path(d) / "job_submit.lua").write_text("new\n")
                code, out = self.refused(d, changed)
                self.assertNotEqual(code, 0)
                self.assertIn("using previous script", out)
                self.assertIn(said, " ".join(out.split()))
                self.assertEqual((Path(d) / "job_submit.lua").read_text(), left)


class RotatedLog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "slurmctld.log"
        self.log.write_text("old line 1\nold line 2\n")
        st = os.stat(self.log)
        self.noted = {"path": str(self.log), "inode": st.st_ino, "size": st.st_size}

    def since(self):
        argv = named("Read what slurmctld logged since")["command"]["argv"]
        argv = [str(render(a, {"slurm_job_submit_log": {"stat": self.noted}})) for a in argv]
        return subprocess.run(argv, capture_output=True, text=True, check=True).stdout

    def test_an_appended_log_gives_what_came_after(self):
        with self.log.open("a") as f:
            f.write("error: job_submit/lua: using previous script\n")
        self.assertEqual(self.since(), "error: job_submit/lua: using previous script\n")

    def test_a_rotated_log_gives_the_old_file_s_rest_and_the_new_file(self):
        with self.log.open("a") as f:
            f.write("before rotation\n")
        self.log.rename(str(self.log) + ".1")
        self.log.write_text("error: job_submit/lua: using previous script\n")
        self.assertEqual(self.since(), "before rotation\nerror: job_submit/lua: using previous script\n")

    def test_a_truncated_log_is_read_whole(self):
        self.log.write_text("new\n")
        self.assertEqual(self.since(), "new\n")


if __name__ == "__main__":
    unittest.main()
