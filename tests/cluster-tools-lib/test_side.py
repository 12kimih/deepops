"""roles/cluster_tools_lib: a program goes from the Python to the Rust and back at its next start
(files/side.py, templates/command.j2, files/release.py rust), on a host made in a directory:
the launcher is the role's own, the binary and systemctl are stand-ins."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/lib"))
import ansible_yaml  # noqa: E402
from command_launcher import install  # noqa: E402


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"roles/cluster_tools_lib/files/{name}.py")
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    return made


side, release = module("side"), module("release")
FORGETS = side.forgets
CLI = "def line_output():\n    pass\n\n\ndef no_core():\n    pass\n"
PROGRAM = "import sys\ndef main():\n    print('python', *sys.argv[1:])\n    return {status}\n"
BINARY = """#!/bin/sh
case "$1" in
--version) echo "commit c0"; echo "python {judged}";;
--list) printf '%s\\n' {programs};;
*) echo "rust $*"; exit {status};;
esac
"""
# Runs what a unit runs when it is started, and writes down what it was asked.
SYSTEMCTL = """#!/bin/sh
unit=$(for word; do :; done; echo "$word")
case "$*" in
show*) cat {top}/shown/$unit 2>/dev/null;;
*) echo "$1 $unit" >>{top}/asked;;
esac
unit=$(echo $unit | sed 's/@.*[.]/@./')
case "$*" in start*) $(sed -n 's/^ExecStart=//p' {top}/etc/systemd/system/$unit) >>{top}/asked;; esac
"""
MEASURES, ACTS = "pin_watch", "scratch_space"  # one that may be started again at once, one that may not


class Made(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.lib, self.bin = self.top / "lib", self.top / "bin"
        self.units = self.top / "etc/systemd/system"
        for path in (self.bin, self.units, self.top / "shown", self.top / "etc/cluster-tools"):
            path.mkdir(parents=True)
        (self.top / "asked").touch()
        self.release("r1")
        self.live("r1")
        for name in (MEASURES, ACTS):
            self.command(name)
        systemctl = self.top / "systemctl"
        systemctl.write_text(SYSTEMCTL.format(top=self.top))
        systemctl.chmod(0o755)
        patch = mock.patch.object(side, "forgets", return_value=False)  # whatever this host is
        patch.start()
        self.addCleanup(patch.stop)
        self.host = side.Host(self.top, self.lib, (str(self.bin), str(self.top / "none")), str(systemctl))

    def command(self, name, kind="oneshot"):
        command = {"module": f"cluster_tools.{name}", "args": ["first"]}
        install(self.bin / name, command, self.lib, config_dir=self.top / "etc/cluster-tools")
        (self.units / f"{name}.service").write_text(f"[Service]\nExecStart={self.bin / name} a\n")
        self.shown(name, kind=kind)

    def shown(self, name, kind="oneshot", result="success", began=0.0, took=None, active="inactive"):
        ended = began + took if took is not None else 0
        (self.top / f"shown/{name}.service").write_text(
            f"Type={kind}\nActiveState={active}\nResult={result}\nExecMainStartTimestampMonotonic={int(began * 1e6)}\n"
            f"ExecMainExitTimestampMonotonic={int(ended * 1e6)}\n"
        )

    def release(self, name, python=0):
        package = self.lib / "releases" / name / "cluster_tools"
        package.mkdir(parents=True)
        proc = (ROOT / "roles/cluster_tools_lib/files/cluster_tools/proc.py").read_text()
        text = PROGRAM.format(status=python)
        for file, text in {"__init__": "", "cli": CLI, MEASURES: text, ACTS: text, "proc": proc}.items():
            (package / f"{file}.py").write_text(text)

    def binary(self, name, *programs, judged=None, status=0):
        """The Rust of PROGRAMS (all) put beside release NAME, as a deploy does."""
        given = self.lib / "releases" / name / "cluster-tools.given"
        text = BINARY.format(judged=judged or name, status=status, programs=f"{MEASURES} {ACTS} sq")
        beside = given.with_name("copied")
        beside.write_text(text)
        beside.chmod(0o755)
        beside.rename(given)
        words = [str(given.parent), *(programs or (MEASURES, ACTS))]
        before = release.main(["given", *words])
        release.main(["rust", *words])
        self.assertEqual((before, release.main(["given", *words])), (1, 0))

    def live(self, name):
        release.switch(str(self.lib / "cluster_tools"), str(self.lib / "releases" / name), "r1")

    def run_it(self, name, *words, **env):
        done = subprocess.run([self.bin / name, *words], capture_output=True, text=True, errors="replace", env={**os.environ, **env})  # fmt: skip
        return done.stdout.strip()

    def tell(self, *words):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = side.main(list(words), self.host)
        return status, (out.getvalue() + err.getvalue()).strip()

    def deploy(self, *programs, held=None):
        Path(self.host.config).write_text(json.dumps({"programs": programs, "held": held or {}}))
        status, said = self.tell("apply")
        self.assertEqual(status, 0, said)
        return json.loads(said)

    def asked(self):
        said = (self.top / "asked").read_text().split("\n")[:-1]
        (self.top / "asked").write_text("")
        return said

    def files(self):
        return sorted(self.host.names())


class Lock(Made):
    def test_the_lock_is_the_owners_alone_and_no_wait_is_endless(self):
        """Anybody could read it and so hold it, and a deploy waited for whoever did
        without an end (tests/cluster-tools-lib/test_locks.py asks the package's)."""
        path = Path(self.host.sides) / ".lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(0o644)  # one of before
        with self.host.alone():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with mock.patch.object(side, "LOCK_WAIT", 0.2), self.assertRaisesRegex(side.Wrong, "has held"):
                with self.host.alone():
                    self.fail("two changes at once")
        with self.host.alone():
            pass


class Switch(Made):
    def test_the_role_names_what_the_tool_says_is_not_on_the_rust(self):
        play = ansible_yaml.load(ROOT / "roles/cluster_tools_lib/tasks/side.yml")
        steps = {t["name"]: t for task in play for t in task.get("block", [task])}
        msg = steps["Say which programs are not on the Rust, and why"]["debug"]["msg"]
        self.binary("r1")
        self.deploy(MEASURES, ACTS)
        named = lambda: ansible_yaml.render(msg, {"cluster_tools_lib_side_status": {"stdout_lines": self.tell("status")[1].splitlines()}})  # fmt: skip # noqa: E731
        self.assertEqual(named(), [], "all on it")
        self.tell("back", MEASURES, "it counted wrong")
        self.assertEqual(named(), [f"{MEASURES}: python  held back by person: it counted wrong"])

    def test_a_program_goes_over_and_back_at_its_next_start(self):
        self.assertEqual(self.run_it(MEASURES, "x"), "python first x")
        self.binary("r1")
        self.assertEqual(self.run_it(MEASURES, "x"), "python first x", "a binary alone switches nothing")
        self.assertEqual(
            self.deploy(MEASURES)["changed"],
            [f"{MEASURES}: rust", f"{side.TIMER}: names the units", f"{MEASURES}.service: OnFailure"],
        )
        self.assertEqual(self.run_it(MEASURES, "x", "y z"), f"rust {MEASURES} first x y z")
        self.assertEqual(self.run_it(ACTS, "x"), "python first x", "no other")
        self.assertEqual(self.deploy(MEASURES)["changed"], [], "a second deploy")
        self.assertEqual(self.tell("back", MEASURES, "it counted wrong")[0], 0)
        self.assertEqual(self.run_it(MEASURES, "x"), "python first x")
        self.assertEqual(self.tell("status")[1], f"{MEASURES}: python  held back by person: it counted wrong")
        self.assertEqual(self.tell("again", MEASURES), (0, f"{MEASURES}: rust from its next start on"))
        self.assertEqual(self.run_it(MEASURES, "x"), f"rust {MEASURES} first x")
        self.assertEqual(
            self.deploy()["changed"],
            [f"{MEASURES}: python", f"{side.TIMER}: names the units", f"{MEASURES}.service: OnFailure"],
        )
        self.assertEqual(self.run_it(MEASURES, "x"), "python first x")
        self.assertEqual(self.files(), [])
        self.assertEqual(
            sorted(path.name for path in self.units.iterdir()), [f"{MEASURES}.service", f"{ACTS}.service"]
        )

    def test_what_a_deploy_would_change_is_only_said(self):
        self.binary("r1")
        self.deploy(MEASURES)
        before = {path: path.read_bytes() for path in sorted(self.top.rglob("*")) if path.is_file()}
        new = self.top / "new"
        new.write_text(json.dumps({"programs": [ACTS], "held": {ACTS: "not yet"}}))
        before[new] = new.read_bytes()
        status, text = self.tell("apply", "--check", str(new))
        said = json.loads(text)
        self.assertEqual(status, 3)
        self.assertEqual(self.tell("apply", "--check", self.host.config)[0], 0, "nothing would")
        self.assertEqual(said["changed"], [f"{MEASURES}: python", f"{ACTS}: held back", f"{ACTS}: rust",
                                           f"{side.TIMER}: names the units",
                                           f"{MEASURES}.service: OnFailure", f"{ACTS}.service: OnFailure"])  # fmt: skip
        self.assertEqual(
            {path: path.read_bytes() for path in sorted(self.top.rglob("*")) if path.is_file()}, before
        )

    def test_the_way_back_is_tried_before_a_program_stays_over(self):
        self.binary("r1")
        # A launcher of an older deploy asks no file: it would never go over, nor back; asked, it
        # would run its program.
        ran = self.top / "ran"
        old = f"import sys\nsys.path.insert(0, {str(self.lib)!r})\nfrom cluster_tools.{MEASURES} import main\nopen({str(ran)!r}, 'w')\n"
        (self.bin / "older").write_text(f"#!{sys.executable} -I\n{old}")
        (self.bin / "older").chmod(0o755)
        Path(self.host.config).write_text(json.dumps({"programs": [MEASURES]}))
        status, said = self.tell("apply")
        self.assertEqual((status, ran.exists()), (1, False))
        self.assertIn("stays on the Python", said)
        self.assertEqual((self.files(), self.run_it(MEASURES)), ([], "python first"))

    def test_a_launcher_that_changed_is_tried_again(self):
        self.binary("r1")
        self.deploy(MEASURES)
        tried = self.host.read(MEASURES)["tried"]
        path = self.bin / MEASURES
        path.write_text(path.read_text().replace('own + ".held"', 'own + ".hold"'))
        Path(self.host.config).write_text(json.dumps({"programs": [MEASURES]}))
        self.assertIn("said rust where python was due", self.tell("apply")[1])
        self.command(MEASURES)
        self.deploy(MEASURES)
        self.assertEqual(self.host.read(MEASURES)["tried"], tried)
        path.write_text(path.read_text() + "# of another deploy\n")
        self.assertEqual(self.tell("apply", "--check", self.host.config)[0], 3)
        self.assertEqual(self.deploy(MEASURES)["changed"], [f"{MEASURES}: its way back is tried"])
        self.assertEqual(self.tell("apply", "--check", self.host.config)[0], 0)

    def test_a_program_runs_in_rust_only_if_it_was_judged_against_the_live_release(self):
        with self.assertRaisesRegex(SystemExit, "judged against release r0, not r1"):
            self.binary("r1", judged="r0")
        self.assertEqual(self.host.judged(), set())
        self.assertEqual(
            self.deploy(MEASURES, ACTS)["waits"], [MEASURES, ACTS], "no binary: no fault, and the Python"
        )
        self.assertEqual(self.run_it(MEASURES), "python first")
        self.binary("r1", MEASURES)
        self.assertEqual(self.deploy(MEASURES, ACTS)["waits"], [ACTS])
        self.assertEqual(self.run_it(MEASURES), f"rust {MEASURES} first")
        self.assertEqual(self.run_it(ACTS), "python first", "the judge found a difference in this one alone")
        # The next release comes without a binary: its Python runs, and with one the Rust again.
        self.release("r2")
        self.live("r2")
        self.assertEqual(self.run_it(MEASURES), "python first")
        self.assertIn("no judged binary", self.tell("status")[1])
        self.assertIn(f'cluster_tools_rust{{program="{MEASURES}"}} 0', self.host.metrics())
        self.binary("r2")
        self.assertEqual(self.run_it(MEASURES), f"rust {MEASURES} first")
        self.live("r1")  # a rollback of the package takes both
        self.assertEqual(
            (self.run_it(MEASURES), self.run_it(ACTS)), (f"rust {MEASURES} first", "python first")
        )

    def test_one_list_serves_every_host_and_a_wrong_name_none(self):
        self.binary("r1")
        self.assertEqual(self.deploy("sq")["changed"], [], "in the binary; no command of this host's")
        Path(self.host.config).write_text(json.dumps({"programs": ["pin_wach"]}))
        self.assertEqual(self.tell("apply"), (1, "cluster-tools-side: pin_wach: not in the binary"))

    def test_a_person_chooses_for_themselves(self):
        self.binary("r1")
        self.assertEqual(self.run_it(MEASURES, "x", CLUSTER_TOOLS_SIDE="rust"), f"rust {MEASURES} first x")
        self.deploy(MEASURES)
        self.assertEqual(self.run_it(MEASURES, "x", CLUSTER_TOOLS_SIDE="python"), "python first x")
        self.assertEqual(self.run_it(MEASURES, "x", CLUSTER_TOOLS_SIDE="say"), "rust")

    def test_a_binary_that_does_not_start_leaves_the_python(self):
        self.binary("r1")
        self.deploy(MEASURES)
        (self.lib / "releases/r1/cluster-tools").write_bytes(b"\x7fELF of another machine")
        self.assertEqual(self.run_it(MEASURES, "x"), "python first x")

    def test_the_shadow_reads_the_launcher_and_asks_it_for_the_python(self):
        sys.path.insert(0, str(ROOT / "rust/tools"))
        self.addCleanup(sys.path.remove, str(ROOT / "rust/tools"))
        import shadow

        self.assertEqual(shadow.launched(self.bin / MEASURES), (MEASURES, ["first"], str(self.lib)))
        self.binary("r1")
        self.deploy(MEASURES)
        self.assertNotIn("CLUSTER_TOOLS_SIDE", shadow.ENV["rust"])
        done = subprocess.run([self.bin / MEASURES], capture_output=True, text=True, errors="replace", env=shadow.ENV["python"])  # fmt: skip
        self.assertEqual(done.stdout, "python first\n", "a program that is live in Rust")

    def test_the_timer_names_each_unit_it_looks_at(self):
        """systemd forgets when a unit ran that nothing loaded names (molecule/side holds that)."""
        self.binary("r1")
        dropin = self.units / f"{side.TIMER}.d" / side.DROPIN

        def named():
            lines = dropin.read_text().splitlines()
            return [line.removeprefix(side.NAMES) for line in lines if line.startswith(side.NAMES)]

        self.deploy(MEASURES)
        self.assertEqual(named(), [f"{MEASURES}.service"])
        self.asked()
        self.assertIn(f"{side.TIMER}: names the units", self.deploy(MEASURES, ACTS)["changed"], "one more")
        self.assertEqual(named(), [f"{MEASURES}.service", f"{ACTS}.service"])
        self.assertIn("daemon-reload daemon-reload", self.asked())
        (self.units / f"{ACTS}.service").rename(self.units / f"{ACTS}@.service")
        self.deploy(MEASURES, ACTS)
        self.assertEqual(named(), [f"{MEASURES}.service"], "a template has no run of its own")
        self.deploy()
        self.assertFalse(dropin.parent.exists(), "an emptied list takes it away")

    def test_the_role_looks_for_the_drop_ins_by_their_name(self):
        text = (ROOT / "roles/cluster_tools_lib/vars/main.yml").read_text()
        self.assertIn(f"_cluster_tools_lib_side_dropin: {side.DROPIN}  #", text)
        self.assertRegex(text, rf"_cluster_tools_lib_side_units: .*{side.TIMER}")

    def test_a_node_image_takes_its_list(self):
        """In an image's chroot systemctl answers nothing; the files are all there is."""
        self.binary("r1")
        (self.top / "systemctl").write_text(
            "#!/bin/sh\necho 'Running in chroot, ignoring command' >&2\nexit 1\n"
        )
        said = self.deploy(MEASURES, ACTS, held={ACTS: "not yet"})
        self.assertEqual(
            (self.run_it(MEASURES), self.run_it(ACTS)), (f"rust {MEASURES} first", "python first")
        )
        self.assertEqual(
            [Path(path).parent.name for path in said["files"]],
            [f"{side.TIMER}.d", f"{MEASURES}.service.d", f"{ACTS}.service.d"],
        )
        self.assertIn("OnFailure=cluster-tools-side@%n.service", Path(said["files"][1]).read_text())


class Held(Made):
    def setUp(self):
        super().setUp()
        self.binary("r1")
        self.deploy(MEASURES, ACTS)
        self.asked()

    def test_a_persons_hold_stays_over_every_deploy(self):
        self.tell("back", MEASURES, "mine")
        for programs, held in (
            ((MEASURES,), {}),
            ((MEASURES,), {MEASURES: "the config's"}),
            ((MEASURES,), {}),
            ((), {}),
            ((MEASURES,), {}),
        ):
            self.deploy(*programs, held=held)
            self.assertEqual(self.host.said(side.HELD)[MEASURES]["why"], "mine")
            self.assertEqual(self.run_it(MEASURES), "python first")
        self.binary("r1", status=1)
        self.release("r2")
        self.live("r2")
        self.binary("r2")
        self.deploy(MEASURES)
        self.assertEqual(self.run_it(MEASURES), "python first", "nor does a new release end it")
        self.assertIn(
            f'cluster_tools_rust_held{{by="person",kept="yes",program="{MEASURES}"}} 1', self.host.metrics()
        )

    def test_the_configs_hold_is_in_the_image_and_ends_with_the_config(self):
        self.assertEqual(self.deploy(MEASURES, held={MEASURES: "slow"})["held"], {MEASURES: "slow"})
        self.assertEqual(self.run_it(MEASURES), "python first")
        self.assertEqual(self.tell("again", MEASURES)[0], 1, "a deploy would hold it again")
        self.assertEqual(self.deploy(MEASURES, held={MEASURES: "slow"})["changed"], [])
        self.assertEqual(self.deploy(MEASURES)["changed"], [f"{MEASURES}: no longer held back"])
        self.assertEqual(self.run_it(MEASURES), f"rust {MEASURES} first")

    def test_a_node_that_forgets_says_so(self):
        mounts = self.top / "mounts"
        for root, forgets in (("tmpfs", True), ("xfs", False)):
            mounts.write_text(f"proc /proc proc rw 0 0\nx / {root} rw 0 0\n")
            self.assertEqual(FORGETS(mounts), forgets)
        with mock.patch.object(side, "forgets", return_value=True):
            self.assertIn("cluster_tools_lib_rust_held", self.tell("back", MEASURES, "x")[1])
            self.assertIn('by="person",kept="no"', self.host.metrics())
            self.tell("again", MEASURES)
            self.deploy(MEASURES, held={MEASURES: "x"})
            self.assertIn('by="config",kept="yes"', self.host.metrics())

    def test_a_program_that_runs_all_the_time_is_restarted_onto_its_side(self):
        self.tell("back", MEASURES, "x")
        self.assertEqual(self.asked(), [], "a timer's run ends as it began")
        self.shown(MEASURES, kind="simple")
        for words in (("again", MEASURES), ("back", MEASURES, "x"), ("back", MEASURES, "again x")):
            self.assertEqual(self.tell(*words)[0], 0)
        self.assertEqual(
            self.asked(), [f"try-restart {MEASURES}.service"] * 2, "and not where nothing changed"
        )


class Failed(Made):
    def ready(self, rust, python):
        self.release("r3", python=python)
        self.live("r3")
        self.binary("r3", status=rust)
        self.deploy(MEASURES, ACTS)
        self.asked()

    def verdict(self, program):
        return self.host.said(side.FAILED).get(program, {}).get("verdict")

    def now(self, name, result="success", took=0.0):
        self.shown(name, result=result, began=time.monotonic(), took=took)

    def test_the_rust_is_blamed_where_the_python_does_it(self):
        self.ready(rust=134, python=0)
        self.assertIn("ran on the Python: it stays there", self.tell("failed", f"{MEASURES}.service")[1])
        self.assertEqual(
            self.asked(), [f"reset-failed {MEASURES}.service", f"start {MEASURES}.service", "python first a"]
        )
        self.assertEqual((self.run_it(MEASURES), self.verdict(MEASURES)), ("python first", "rust"))
        self.assertIn(
            f'cluster_tools_rust_held{{by="failure",kept="yes",program="{MEASURES}"}} 1', self.host.metrics()
        )
        self.deploy(MEASURES, ACTS)
        self.assertEqual(self.run_it(MEASURES), "python first", "a deploy does not take it over again")
        self.tell("again", MEASURES)
        self.assertEqual((self.run_it(MEASURES), self.verdict(MEASURES)), (f"rust {MEASURES} first", None))

    def test_neither_is_blamed_where_the_python_fails_too(self):
        self.ready(rust=3, python=3)
        self.assertIn("the fault is in what both were given", self.tell("failed", f"{MEASURES}.service")[1])
        self.assertEqual((self.run_it(MEASURES), self.verdict(MEASURES)), (f"rust {MEASURES} first", "both"))
        name = f'cluster_tools_rust_failed{{name="{MEASURES}.service",program="{MEASURES}",verdict="both"}} 1'
        self.assertIn(name, self.host.metrics())
        self.now(MEASURES, result="exit-code")
        self.assertIn(name, self.host.metrics())
        self.now(MEASURES)
        self.assertNotIn("failed", self.host.metrics(), "until a run comes through")

    def test_one_that_acts_is_not_started_again_and_its_next_turn_says_whose_fault_it_was(self):
        for result, blamed in (("success", "rust"), ("exit-code", "both")):
            with self.subTest(result=result):
                self.ready(rust=1, python=0) if blamed == "rust" else self.tell("again", ACTS)
                self.now(ACTS, result="exit-code")
                self.assertIn("nothing is started", self.tell("failed", f"{ACTS}.service")[1])
                self.assertEqual(self.asked(), [])
                self.assertEqual((self.run_it(ACTS), self.verdict(ACTS)), ("python first", "waits"))
                self.assertIn(
                    'verdict="waits"', self.host.metrics(), "the failed run itself says nothing more"
                )
                self.now(ACTS, result=result)  # the timer's next turn, on the Python
                if result == "exit-code":
                    self.assertIn("the Rust is back", self.tell("failed", f"{ACTS}.service")[1])
                self.assertIn(f'verdict="{blamed}"', self.host.metrics())
                self.assertEqual(
                    self.run_it(ACTS), "python first" if blamed == "rust" else f"rust {ACTS} first"
                )

    def test_no_program_that_acts_is_started_again_at_once(self):
        acts = """container_gc disk_quota egress_metrics fs_rule home_links host_evidence job_notice login_leftovers login_load
            maintenance_window move_to_owners node_recovery package_copies package_mirror people_renumber private_dirs
            record_archive rolling_updates scratch_space shared_data slack_apps status_mail submit_holds usage_report""".split()
        self.assertEqual(side.REPEATABLE & set(acts), set())
        package = ROOT / "roles/cluster_tools_lib/files/cluster_tools"
        self.assertEqual(
            [name for name in sorted(side.REPEATABLE) if not (package / f"{name}.py").exists()], []
        )
        # What sends a signal, cancels a job, removes a tree or posts a message is no measurement.
        for name in sorted(side.REPEATABLE):
            text = (package / f"{name}.py").read_text()
            for sign in ("os.kill", "pidfd_send_signal", "scancel", "rmtree", '"rm"', "Slack("):
                self.assertNotIn(sign, text, name)

    def test_one_that_acts_and_runs_all_the_time_is_started_on_the_python(self):
        """It has no next turn. It counts as working once it stayed up."""
        self.ready(rust=1, python=0)
        self.shown(ACTS, kind="simple", result="exit-code")
        self.assertIn("was started on the Python", self.tell("failed", f"{ACTS}.service")[1])
        asked = [f"try-restart {ACTS}.service", f"reset-failed {ACTS}.service", f"start {ACTS}.service"]
        self.assertEqual(self.asked()[:3], asked, "the first does nothing to a unit that failed")
        self.shown(ACTS, kind="simple", active="active", began=time.monotonic())
        self.assertIn('verdict="waits"', self.host.metrics())
        with mock.patch.object(side, "UP", -1):
            self.assertIn('verdict="rust"', self.host.metrics())

    def test_a_unit_the_rust_has_no_part_in_is_left_alone(self):
        self.ready(rust=1, python=1)
        self.tell("back", MEASURES, "mine")
        for unit in (f"{MEASURES}.service", "sshd.service"):
            self.assertEqual(self.tell("failed", unit), (0, f"{unit}: the Rust had no part in it"))
        self.assertEqual(self.host.said(side.HELD)[MEASURES]["by"], "person")

    def test_the_unit_of_an_instance_is_its_templates(self):
        self.ready(rust=1, python=0)
        (self.units / f"{MEASURES}.service").rename(self.units / "each@.service")
        self.assertIn("each@.service.d", self.deploy(MEASURES)["files"][0])
        self.assertIn("failed on the Rust", self.tell("failed", "each@1.service")[1])

    def test_what_is_measured(self):
        self.binary("r1")
        self.shown(MEASURES, began=5.0, took=2.5)
        self.deploy(MEASURES)
        path = self.top / "side.prom"
        self.assertEqual(self.tell("metrics", str(path))[0], 0)
        said = [
            f'cluster_tools_run_seconds{{name="{MEASURES}.service",program="{MEASURES}",side="{one}"}} 2.5'
            for one in ("python", "rust")
        ]
        self.assertEqual(
            path.read_text().splitlines(), [*said, f'cluster_tools_rust{{program="{MEASURES}"}} 1']
        )
        self.assertEqual(self.tell("bogus")[0], 2)


if __name__ == "__main__":
    unittest.main()
