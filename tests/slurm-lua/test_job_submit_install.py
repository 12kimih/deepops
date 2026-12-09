"""roles/slurm/tasks/job_submit.yml: a job_submit.lua Lua cannot parse replaced the
working one, and the check that slurmctld took it read its log from the offset noted
before, in whatever file had that name: after a rotation, the new file from the old
file's offset (nothing, or the middle of a line)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render, role_variables, same_name  # noqa: E402

TASKS = load("roles/slurm/tasks/job_submit.yml")
BLOCK = TASKS[0]["block"]


def walk(items):
    for task in items:
        yield task
        yield from walk(task.get("block") or [])


def named(name):
    return next(t for t in walk(BLOCK) if same_name(t.get("name"), name))


class Compile(unittest.TestCase):
    def test_both_installs_are_compiled_first(self):
        for name, module in (
            ("Render job_submit.lua", "template"),
            ("Install the site's own job_submit.lua", "copy"),
        ):
            self.assertEqual(named(name)[module]["validate"], "{{ _slurm_luac }} -p %s", name)
        names = [t.get("name") for t in BLOCK]
        self.assertLess(
            names.index("Install the Lua compiler that checks the script"),
            names.index("Render job_submit.lua"),
        )

    def test_the_compiler_is_the_lua_the_packages_link(self):
        values = {**role_variables("slurm"), "ansible_facts": {"os_family": "Debian"}}
        self.assertEqual(values["slurm_deb_lua_dev"], "liblua5.4-dev")
        self.assertEqual(render(values["_slurm_luac"], values), "luac5.4")
        self.assertEqual(render(values["_slurm_lua_package"], values), "lua5.4")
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
