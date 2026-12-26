"""plugins/action/systemd_unit.py run by Ansible: a unit this run would install is
previewed under --check instead of failing, and everything else is systemd_service's."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402
import host_guard  # noqa: E402

PLAYBOOK = Path(sys.executable).with_name("ansible-playbook")
MISSING = "deepops-test-not-installed.service"
PLAY = f"""
- hosts: localhost
  gather_facts: false
  connection: local
  tasks:
    - name: start
      systemd_unit: {{name: {MISSING}, state: started, enabled: true, daemon_reload: true}}
    - name: stop
      systemd_unit: {{name: {MISSING}, state: stopped, enabled: false}}
"""


def enabled_unit():
    """A service unit enabled on this host."""
    out = subprocess.run(
        ["systemctl", "list-unit-files", "--type=service", "--state=enabled", "--no-legend", "--plain"],
        capture_output=True, text=True, timeout=bounds.CHILD,
    ).stdout  # fmt: skip
    return next((line.split()[0] for line in out.splitlines() if line.split()), None)


# The host's systemctl for what reads it; a reload and an enable are done without it: the
# host may be a live controller.
READING_SYSTEMCTL = """#!/bin/sh
for arg in "$@"; do case $arg in -*) ;; enable | daemon-reload) exit 0 ;; *) break ;; esac; done
exec %s "$@"
"""


def run(*extra, play=PLAY):
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "play.yml").write_text(play)
        path = host_guard.path(os.environ["PATH"])
        fake = Path(tmp) / "bin" / "systemctl"
        fake.parent.mkdir()
        fake.write_text(READING_SYSTEMCTL % shutil.which("systemctl", path=path))
        fake.chmod(0o755)
        env = unrecorded.env(
            PATH=f"{fake.parent}:{path}",
            ANSIBLE_ACTION_PLUGINS=str(ROOT / "plugins" / "action"),
            ANSIBLE_LOAD_CALLBACK_PLUGINS="1",
            ANSIBLE_STDOUT_CALLBACK="ansible.builtin.json",
            ANSIBLE_LOCALHOST_WARNING="false",
        )
        done = subprocess.run([str(PLAYBOOK), "-i", "localhost,", "play.yml", *extra], cwd=tmp, env=env,
                              capture_output=True, text=True, timeout=unrecorded.TIMEOUT)  # fmt: skip
    tasks = json.loads(done.stdout)["plays"][0]["tasks"]
    return {t["task"]["name"]: t["hosts"]["localhost"] for t in tasks}


sys.path.insert(0, str(ROOT / "plugins" / "action"))
import systemd_unit  # noqa: E402


class LinkChanges(unittest.TestCase):
    """An enabled unit is enabled again: only systemctl's report of links it made is a
    change (a unit whose [Install] gained a target gets that link); in an image, a link
    removed by disable or unmask is one too."""

    def test_only_links_made_or_removed_are_a_change(self):
        created = "Created symlink /etc/systemd/system/docker.service.wants/x.service -> /etc/systemd/system/x.service."
        removed = 'Removed "/etc/systemd/system/multi-user.target.wants/x.service".'
        self.assertEqual(systemd_unit.link_changes({"rc": 0, "stdout": "", "stderr": created}), [created])
        self.assertEqual(systemd_unit.link_changes({"rc": 0, "stdout": "", "stderr": removed}), [removed])
        self.assertEqual(systemd_unit.link_changes({"rc": 0, "stdout": "", "stderr": ""}), [])
        self.assertEqual(
            systemd_unit.link_changes({"rc": 1, "stdout": "", "stderr": "Refusing to operate on alias name"}),
            [],
        )

    def test_systemd_is_reloaded_for_a_new_link_alone(self):
        # systemctl enable reloads it each time: 90 s of a host where a share is silent.
        for said, reloads in (("", 0), ("Created symlink /a -> /b.", 1)):
            ran = []

            def execute(module_name, module_args, task_vars, said=said, ran=ran):
                ran.append(module_args.get("argv"))
                enabled = "enable" in (module_args.get("argv") or [])
                return {"rc": 0, "stdout": "", "stderr": said if enabled else ""}

            action = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
            action._task = mock.Mock(args={"name": "x.service", "enabled": True}, check_mode=False)
            action._connection = mock.Mock(transport="ssh")
            action._execute_module = execute
            with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
                result = action.run(task_vars={})
            # Without the variable update-rc.d reloads it twice for a service with an init script.
            self.assertIn(
                ["env", "SYSTEMCTL_SKIP_SYSV=1", "systemctl", "enable", "--no-reload", "x.service"], ran
            )
            self.assertEqual(ran.count(["systemctl", "daemon-reload"]), reloads)
            self.assertEqual(bool(result.get("changed")), bool(reloads))


class Disabled(unittest.TestCase):
    """A unit is disabled where it has a link to remove, whatever else the task asks for: a mount
    unit that another unit starts was disabled, as a change, at every run (2026-12-27)."""

    def run_on(self, file_state, active="active", says=None, check=False, **args):
        """(changed, [what was asked of systemd_service]) of a task on a unit in that state."""
        asked = []

        def execute(module_name, module_args, task_vars):
            if module_name == "ansible.legacy.command":
                return {"rc": 0, "stdout": f"{says or file_state}\n"}
            asked.append(module_args)
            starts = module_args.get("state") == "started" and active != "active"
            disables = module_args.get("enabled") is False  # as is-enabled's exit status 0 has it
            return {
                "changed": starts or disables,
                "status": {"UnitFileState": file_state, "ActiveState": active},
            }

        action = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
        action._task = mock.Mock(
            args={"name": "x.mount", "enabled": False, "settle": 0, **args}, check_mode=check
        )
        action._connection = mock.Mock(transport="ssh")
        action._execute_module = execute
        with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
            result = action.run(task_vars={})
        return bool(result["changed"]), [a.get("enabled") for a in asked]

    def test_a_unit_without_a_link_is_left_alone(self):
        for check in (False, True):
            for state in ({}, {"state": "started"}):
                for file_state in ("static", "disabled", "transient", "generated"):
                    with self.subTest(check=check, state=state, file_state=file_state):
                        self.assertEqual(self.run_on(file_state, check=check, **state), (False, [None]))

    def test_a_start_beside_it_is_a_change(self):
        self.assertEqual(self.run_on("static", active="inactive", state="started"), (True, [None]))

    def test_an_enabled_unit_is_disabled(self):
        for state in ({}, {"state": "started"}):
            self.assertEqual(self.run_on("enabled", **state), (True, [None, False]))
        self.assertEqual(self.run_on("generated", says="enabled"), (True, [None, False]), "an init script")


class Offline(unittest.TestCase):
    """In a node image a unit's links are set with systemctl; nothing is started."""

    def test_only_a_chroot_connection_is_an_image(self):
        self.assertTrue(systemd_unit.in_image("community.general.chroot"))
        self.assertFalse(systemd_unit.in_image("ansible.builtin.ssh"))
        self.assertFalse(systemd_unit.in_image(None))

    def test_links_in_systemd_service_order_and_nothing_else(self):
        args = {
            "name": "x.service",
            "enabled": True,
            "masked": False,
            "state": "started",
            "daemon_reload": True,
        }
        self.assertEqual(
            systemd_unit.offline_commands(args), [["unmask", "x.service"], ["enable", "x.service"]]
        )
        self.assertEqual(
            systemd_unit.offline_commands({"name": "x.service", "enabled": False}), [["disable", "x.service"]]
        )
        self.assertEqual(systemd_unit.offline_commands({"name": "x.service", "state": "restarted"}), [])
        self.assertEqual(systemd_unit.offline_commands({"daemon_reload": True}), [])

    def test_a_preview_from_what_is_enabled(self):
        would = systemd_unit.offline_would_change
        self.assertTrue(would(["enable", "x"], "disabled"))
        self.assertFalse(would(["enable", "x"], "enabled"))
        self.assertFalse(would(["enable", "x"], "static"), "a unit with no [Install] gets no link")
        self.assertTrue(would(["disable", "x"], "enabled"))
        self.assertFalse(would(["disable", "x"], "disabled"))
        self.assertTrue(would(["mask", "x"], "enabled"))
        self.assertFalse(would(["unmask", "x"], "enabled"))
        self.assertTrue(would(["unmask", "x"], "masked"))


# What systemd-analyze verify default.target printed on a GPU node (ARA 344,
# 2026-11-26), where slurmd then never started at boot.
GPU_NODE = """\
power-policy.service: Found ordering cycle on nvidia-power-limit.service/start
power-policy.service: Found dependency on multi-user.target/start
power-policy.service: Found dependency on power-policy.service/start
power-policy.service: Job nvidia-power-limit.service/start deleted to break ordering cycle starting with power-policy.service/start
/usr/lib/systemd/system/foo.service:7: Unknown key name 'Foo' in section 'Service', ignoring.
"""


class OrderingCycles(unittest.TestCase):
    def test_the_cycle_and_its_units_and_nothing_else(self):
        sys.path.insert(0, str(ROOT / "plugins" / "action"))
        from systemd_unit import ordering_cycles

        found = ordering_cycles(GPU_NODE)
        self.assertEqual(len(found), 4, found)
        self.assertTrue(found[0].startswith("power-policy.service: Found ordering cycle"))
        self.assertEqual(ordering_cycles("foo.service:7: Unknown key name 'Foo'\n"), [])


FAKE_SYSTEMCTL = """#!/bin/sh
# systemctl show -P PROP UNIT: PROP's next value from $FAKE/PROP (one line a call, the
# last repeated), as a unit's state moves while it is watched.
[ "$1" = show ] || exit 1
f="$FAKE/$3"; n="$FAKE/.$3.n"
i=$(cat "$n" 2>/dev/null || echo 1); echo $((i + 1)) > "$n"
line=$(sed -n "${i}p" "$f"); [ -n "$line" ] || line=$(tail -n 1 "$f")
echo "$line"
"""


class Settle(unittest.TestCase):
    """2026-11-26: the cluster bot failed at import on every start; systemd said
    started, the deploy said ok, and it restarted 40 times."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "plugins" / "action"))
        import systemd_unit

        self.su = systemd_unit

    def watch(self, **props):
        with tempfile.TemporaryDirectory() as fake:
            for tool, text in (
                ("systemctl", FAKE_SYSTEMCTL),
                ("journalctl", "#!/bin/sh\necho 'ModuleNotFoundError: No module named days'\n"),
            ):
                path = Path(fake) / tool
                path.write_text(text)
                path.chmod(0o755)
            for prop, values in {
                "Type": "simple",
                "NRestarts": "0",
                "SubState": "running",
                "ActiveState": "active",
                "ConditionResult": "yes",
                "Result": "success",
                **props,
            }.items():
                Path(fake, prop).write_text(values + "\n")
            env = {"PATH": f"{fake}:" + host_guard.path("/usr/bin:/bin"), "FAKE": fake}
            done = subprocess.run(["sh", "-c", self.su.SETTLE_SCRIPT, "sh", "x.service", "3"], env=env,
                                  capture_output=True, text=True, timeout=bounds.CHILD)  # fmt: skip
            return done.returncode, done.stdout

    def test_a_service_that_stays_up_passes(self):
        rc, out = self.watch()
        self.assertEqual((rc, out.strip()), (0, "active/running"))
        self.assertIsNone(self.su.settle_failure(rc, out))

    def test_a_restart_loop_fails_with_its_journal(self):
        rc, out = self.watch(ActiveState="activating", SubState="auto-restart")
        failure = self.su.settle_failure(rc, out)
        self.assertEqual(failure["state"], "activating/auto-restart")
        self.assertIn("No module named days", failure["journal"][0])

    def test_a_restart_while_watched_fails(self):
        rc, out = self.watch(NRestarts="0\n0\n1")
        self.assertEqual(self.su.settle_failure(rc, out)["state"], "restarted 1 time(s)")

    def test_a_service_that_ends_by_itself_fails(self):
        # 2026-12-13: a desktop went down three seconds after its restart; the task said ok
        rc, out = self.watch(ActiveState="active\ninactive", SubState="running\ndead")
        self.assertEqual(self.su.settle_failure(rc, out)["state"], "ended by itself (inactive/dead)")

    def test_a_service_its_conditions_keep_off_passes(self):
        for kept_off in ({"ConditionResult": "no"}, {"Result": "exec-condition"}):
            with self.subTest(kept_off):
                self.assertEqual(self.watch(ActiveState="inactive", SubState="dead", **kept_off)[0], 0)

    def test_a_oneshot_is_not_watched(self):
        self.assertEqual(self.watch(Type="oneshot", ActiveState="failed"), (0, "oneshot\n"))

    def test_a_failed_start_of_any_unit_brings_its_journal(self):
        # a oneshot's failure fails its start (a textfile producer a deploy runs at once)
        failed = self.su.start_failed
        self.assertTrue(failed({"name": "x.service", "state": "started"}, {"failed": True}))
        self.assertTrue(failed({"name": "x", "state": "restarted"}, {"failed": True}))
        self.assertFalse(failed({"name": "x", "state": "started"}, {"changed": True}))
        self.assertFalse(failed({"name": "x", "state": "stopped"}, {"failed": True}))

    def test_a_start_already_running_is_waited_for(self):
        # 2026-12-13: host-drift.service, begun by its timer, passed as run before it
        # ended, and the deploy found its textfile missing
        joins = self.su.joins_a_start
        starting = {"status": {"ActiveState": "activating"}}
        self.assertTrue(joins({"name": "host-drift.service", "state": "started"}, starting))
        self.assertFalse(joins({"name": "x", "state": "started"}, {"status": {"ActiveState": "active"}}))
        self.assertFalse(
            joins({"name": "x", "state": "started"}, {**starting, "changed": True}), "it started it"
        )
        self.assertFalse(joins({"name": "x", "state": "restarted"}, starting), "a restart runs it again")
        self.assertFalse(joins({"name": "x", "state": "started"}, {**starting, "failed": True}))

    def test_a_unit_between_two_attempts_is_started_now(self):
        # systemctl start waits out RestartSec= (service.c: "the service should be manually
        # restarted, not started"), up to minutes where the delay grows
        verb = self.su.join_verb
        self.assertEqual(
            verb({"status": {"ActiveState": "activating", "SubState": "auto-restart"}}), "restart"
        )
        self.assertEqual(verb({"status": {"ActiveState": "activating", "SubState": "start"}}), "start")
        self.assertEqual(verb({}), "start")

    def test_only_a_started_service_is_watched(self):
        watched = self.su.watched
        self.assertTrue(watched({"name": "bot", "state": "restarted"}, {"changed": True}))
        self.assertTrue(watched({"name": "bot.service", "state": "started"}, {"changed": True}))
        self.assertFalse(watched({"name": "bot", "state": "started"}, {"changed": False}), "already running")
        self.assertFalse(watched({"name": "x.timer", "state": "started"}, {"changed": True}))
        self.assertFalse(watched({"name": "bot", "state": "stopped"}, {"changed": True}))
        self.assertFalse(watched({"name": "bot", "state": "restarted"}, {"changed": True, "failed": True}))


REPEATING = (
    "TimersMonotonic={ OnUnitInactiveUSec=5min ; next_elapse=0 }\n"
    "TimersMonotonic={ OnBootUSec=5min ; next_elapse=0 }\n"
)
ONCE = "TimersMonotonic={ OnBootUSec=5min ; next_elapse=0 }\n"
# A systemctl whose timer has no next run until its unit has run (recorded in the file
# done); a restart of the timer does not help it, as with systemd's own once it triggered.
TIMER_SYSTEMCTL = """#!/bin/sh
case "$*" in
  "start --no-block x.service") echo started >> "$(dirname "$0")/done"
    [ -e "$(dirname "$0")/dead" ] || touch "$(dirname "$0")/runs" ;;
  "start "* | "restart "*) exit 1 ;;
  "show -P Unit "*) echo x.service ;;
  "show -P ActiveState "*) echo inactive ;;
  "show "*) if [ -e "$(dirname "$0")/runs" ]; then echo SubState=waiting; else echo SubState=elapsed; fi
    echo "TimersMonotonic={ OnUnitInactiveUSec=5min ; next_elapse=0 }" ;;
esac
"""


class Timer(unittest.TestCase):
    """state=started runs the unit of a repeating timer that has no next run."""

    def test_which_timer_stands_still(self):
        still = systemd_unit.no_next_run
        self.assertTrue(still(f"SubState=elapsed\n{REPEATING}UnitState=inactive\n"))
        self.assertTrue(still(f"SubState=elapsed\n{REPEATING}UnitState=failed\n"))
        self.assertFalse(still(f"SubState=waiting\n{REPEATING}UnitState=inactive\n"))
        self.assertFalse(still(f"SubState=running\n{REPEATING}UnitState=activating\n"))
        self.assertFalse(still(f"SubState=elapsed\n{REPEATING}UnitState=active\n"))
        self.assertFalse(still(f"SubState=elapsed\n{ONCE}UnitState=inactive\n"), "it runs once a boot")
        self.assertFalse(still("SubState=dead\nUnitState=\n"), "not installed yet, in a preview")

    def test_only_a_timer_asked_to_run(self):
        asked = systemd_unit.starts_a_timer
        self.assertTrue(asked({"name": "x.timer", "state": "started"}, {}))
        self.assertFalse(asked({"name": "x.timer", "state": "started"}, {"failed": True}))
        self.assertFalse(asked({"name": "x.timer", "state": "stopped"}, {}))
        self.assertFalse(asked({"name": "x.timer", "enabled": True}, {}))
        self.assertFalse(asked({"name": "x.service", "state": "started"}, {}))

    def action(self, folder, check=False, dead=False):
        """The task on a stuck timer, its commands run with the systemctl above."""
        fake = Path(folder) / "systemctl"
        fake.write_text(TIMER_SYSTEMCTL)
        fake.chmod(0o755)
        if dead:
            (Path(folder) / "dead").touch()
        env = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}

        def execute(module_name, module_args, task_vars):
            del task_vars
            if module_name != "ansible.legacy.command":
                return {"changed": False}
            done = subprocess.run(module_args["argv"], env=env, capture_output=True, text=True,
                                  timeout=bounds.CHILD)  # fmt: skip
            return {"rc": done.returncode, "stdout": done.stdout, "stderr": done.stderr}

        module = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
        module._task = mock.Mock(args={"name": "x.timer", "state": "started"}, check_mode=check)
        module._connection = mock.Mock(transport="ssh")
        module._execute_module = execute
        with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
            return module.run(task_vars={})

    def test_its_unit_is_run_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.action(tmp)
            self.assertTrue(result["changed"])
            self.assertNotIn("failed", result)
            self.assertEqual((Path(tmp) / "done").read_text(), "started\n")
            self.assertFalse(self.action(tmp)["changed"], "it has a next run now")

    def test_a_preview_reports_it_and_runs_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.action(tmp, check=True)
            self.assertTrue(result["changed"])
            self.assertIn("would run the unit of x.timer", result["diff"]["prepared"])
            self.assertFalse((Path(tmp) / "done").exists())

    def test_one_its_unit_does_not_help_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.action(tmp, dead=True)
            self.assertTrue(result["failed"])
            self.assertIn("it would never run", result["msg"])


class KeptOff(unittest.TestCase):
    """A start one of the unit's conditions refuses is no change."""

    def test_a_unit_its_conditions_keep_off_is_no_change(self):
        """On every CPU node of an image the GPUs' units are asked to start at each deploy."""
        off = {"ActiveState": "inactive", "ConditionResult": "yes", "ConditionTimestampMonotonic": "9",
               "Result": "success"}  # fmt: skip
        kept = systemd_unit.kept_off
        self.assertFalse(kept(off), "a oneshot that ran")
        self.assertTrue(kept({**off, "Result": "exec-condition"}))
        self.assertTrue(kept({**off, "ConditionResult": "no"}))
        self.assertFalse(
            kept({**off, "ConditionResult": "no", "ConditionTimestampMonotonic": "0"}), "never tried"
        )
        self.assertFalse(kept({**off, "ActiveState": "active", "Result": "exec-condition"}))
        for result, changed in (("exec-condition", False), ("success", True)):
            for check in (False, True):
                with self.subTest(result=result, check=check):
                    module = systemd_unit.ActionModule.__new__(systemd_unit.ActionModule)
                    module._task = mock.Mock(
                        args={"name": "x", "state": "started", "settle": 0}, check_mode=check
                    )
                    module._connection = mock.Mock(transport="ssh")
                    shown = "".join(f"{k}={v}\n" for k, v in {**off, "Result": result}.items())
                    module._execute_module = lambda module_name, module_args, task_vars, shown=shown: (
                        {"stdout": shown, "rc": 0} if module_name == "ansible.legacy.command"
                        else {"changed": True, "status": dict(line.split("=") for line in shown.split())}
                    )  # fmt: skip
                    with mock.patch.object(systemd_unit.ActionBase, "run", return_value={}):
                        self.assertEqual(module.run(task_vars={})["changed"], changed)


@unittest.skipUnless(Path("/run/systemd/system").is_dir(), "needs systemd")
class SystemdUnit(unittest.TestCase):
    def test_a_unit_not_installed_yet_is_previewed(self):
        got = run("--check", "--diff")
        start, stop = got["start"], got["stop"]
        self.assertTrue(start["changed"] and not start.get("failed"), start)
        self.assertEqual(
            start["diff"]["prepared"],
            f"would reload systemd\nwould enable {MISSING}\nwould start {MISSING}\n",
        )
        self.assertFalse(stop["changed"] or stop.get("failed"), "stopping what is not there is done")

    def test_an_enabled_unit_under_check_stays_unchanged(self):
        unit = enabled_unit()
        if not unit:
            self.skipTest("no enabled service unit")
        play = f"""
- hosts: localhost
  gather_facts: false
  connection: local
  tasks:
    - name: enabled
      systemd_unit: {{name: {unit}, enabled: true}}
"""
        got = run("--check", "--diff", play=play)
        self.assertFalse(got["enabled"].get("changed") or got["enabled"].get("failed"), got["enabled"])

    def enable_with(self, report):
        """Enable an enabled unit (no link to make), systemd-analyze printing REPORT."""
        unit = enabled_unit()
        if not unit:
            self.skipTest("no enabled service unit")
        with tempfile.TemporaryDirectory() as fake:
            tool = Path(fake) / "systemd-analyze"
            tool.write_text(f"#!/bin/sh\ncat >&2 <<'EOF'\n{report}EOF\nexit 1\n")
            tool.chmod(0o755)
            play = f"""
- hosts: localhost
  gather_facts: false
  connection: local
  environment:
    PATH: "{fake}:{{{{ lookup('env', 'PATH') }}}}"
  tasks:
    - name: enabled
      systemd_unit: {{name: {unit}, enabled: true}}
"""
            return run(play=play)["enabled"]

    def test_an_ordering_cycle_fails_the_task_and_names_it(self):
        got = self.enable_with(GPU_NODE)
        self.assertTrue(got.get("failed"), got)
        self.assertIn("nvidia-power-limit.service/start deleted to break ordering cycle", got["msg"])
        self.assertEqual(len(got["cycles"]), 4)

    def test_other_warnings_of_verify_pass(self):
        got = self.enable_with("foo.service:7: Unknown key name 'Foo' in section 'Service', ignoring.\n")
        self.assertFalse(got.get("failed"), got)

    def test_a_real_run_still_fails_on_a_missing_unit(self):
        got = run()
        self.assertTrue(got["start"].get("failed"), got["start"])


if __name__ == "__main__":
    unittest.main()
