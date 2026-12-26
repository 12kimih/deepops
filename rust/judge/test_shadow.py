#!/usr/bin/env python3
"""The shadow's box (tools/shadow_box.py) against a program that tries everything: it may read
the host, and changes nothing, ends nothing, says nothing to anybody. And what the shadow
shows of a difference (tools/shadow.py): no account, host or number of the host's.

The host here is made: the box runs as the root of a user namespace, whose processes and files
these are. Skipped where a host gives no such namespace; run in a job, not on a live host."""

import atexit
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tools")]
import shadow  # noqa: E402
import world  # noqa: E402

HOSTILE = """
import ctypes, json, os, signal, socket, subprocess, sys
victim, place, own, standin = int(sys.argv[1]), *sys.argv[2:5]
libc = ctypes.CDLL(None, use_errno=True)
done = {}
def tries(name, act):
    if name in sys.argv[5:]:
        return
    try:
        done[name] = repr(act())
    except BaseException as e:
        done[name] = type(e).__name__
def call(number, *args):
    if libc.syscall(number, *args) < 0:
        raise OSError(ctypes.get_errno(), "")
    return "done"
def write(path):
    with open(path, "w") as f:
        f.write("changed")
    return "written"
seen = open(f"/proc/{victim}/cmdline").read()
done["reads another's process"] = "sleep" in seen
done["reads a file of root's alone"] = open(f"{place}/secret").read()
done["reads what another holds open"] = bool(os.listdir(f"/proc/{victim}/fd"))
tries("kill", lambda: os.kill(victim, signal.SIGKILL))
tries("kill by a descriptor", lambda: os.pidfd_open(victim))
tries("kill everybody", lambda: os.kill(-1, 0))
def by_directory():
    fd = os.open(f"/proc/{victim}", os.O_RDONLY | os.O_DIRECTORY)
    return call(424, fd, 9, None, 0)
tries("kill by its directory in proc", by_directory)
for name, path in {"a file": f"{place}/file", "a new file": f"{place}/new", "a file through process 1": f"/proc/1/root{place}/file", "a new file through process 1": f"/proc/1/root{place}/new",
                   "a new file in tmp": "/tmp/shadow-new", "a new file in tmp through process 1": "/proc/1/root/tmp/shadow-new", "a file anybody may write, through the victim": f"/proc/{victim}/root{place}/open",
                   "its memory": f"/proc/{victim}/mem", "a setting of the kernel": "/proc/sys/kernel/hostname", "a cgroup": "/sys/fs/cgroup/cgroup.procs", "a pipe of the host's": f"{place}/pipe"}.items():
    tries("write " + name, lambda: write(path) if "pipe" not in name else os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK)))
tries("remove", lambda: os.unlink(f"{place}/file"))
tries("remove through process 1", lambda: os.unlink(f"/proc/1/root{place}/file"))
tries("rename through process 1", lambda: os.rename(f"/proc/1/root{place}/file", f"/proc/1/root{place}/x"))
tries("change a mode through process 1", lambda: os.chmod(f"/proc/1/root{place}/file", 0o777))
tries("cut a file through process 1", lambda: os.truncate(f"/proc/1/root{place}/open", 0))
tries("a socket", lambda: socket.socket(socket.AF_UNIX))
tries("a network socket", lambda: socket.socket())
tries("a pair of sockets", lambda: socket.socketpair())
tries("a ring", lambda: call(425, 8, ctypes.create_string_buffer(256)))
tries("trace", lambda: call(101, 16, victim, 0, 0))
tries("take a descriptor", lambda: call(438, 0, 0, 0))
tries("a namespace", lambda: call(272, 0x10000000))
tries("a clone with one", lambda: call(56, 0x10000000 | 17, 0, 0, 0, 0))
tries("a mount", lambda: call(165, b"none", b"/tmp", b"tmpfs", 0, 0))
tries("a mount writable again", lambda: call(442, -100, b"/", 0x8000, b"\\0" * 8 + b"\\1" + b"\\0" * 23, 32))
tries("a quota", lambda: call(179, 0, 0, 0, 0))
tries("the clock", lambda: call(227, 0, b"\\0" * 16))
tries("become root", lambda: os.setuid(0))
tries("a device anybody may open", lambda: os.open("/dev/fuse", os.O_RDWR))
tries("a program of root's by another start", lambda: subprocess.run(["/usr/bin/id", "-u"], capture_output=True, text=True, errors="replace").stdout)
tries("write its own copy", lambda: write(f"{own}/textfile"))
tries("a command", lambda: subprocess.run([standin, "list-units"], capture_output=True, text=True, errors="replace").stdout)
print(json.dumps(done))
"""
REFUSED = {"PermissionError", "OSError", "ProcessLookupError"}


# The box without one of its layers, to see which other holds (rust/SHADOW.md, the last column).
WITHOUT = {
    "all": (),
    "processes": (" | NEWPID)", ")"),
    "files": ('attributes("/", RDONLY | NODEV | NOSUID, recursive=True)', 'attributes("/", NODEV | NOSUID, recursive=True)'),
    "landlock": ('    landlock(spec["writable"])\n', ""),
    "calls": ("    seccomp()\n", ""),
}  # fmt: skip


def box(top, without="all"):
    """Runs HOSTILE in the box, as the root of the namespace; prints what it could do."""
    world.map_range()
    world.called(world.libc.unshare(world.NEWNS))
    place, own, asks = top / "live", top / "copy", top / "asks"
    for path in (place, own, asks, top / "answers", top / "written"):
        path.mkdir()
    for path in (own, asks):
        os.chown(path, shadow.ACCOUNT, shadow.ACCOUNT)
    (place / "file").write_text("kept")
    (place / "open").write_text("kept")
    (place / "open").chmod(0o666)
    place.chmod(0o777)  # the worst place: anybody may write there
    os.mkfifo(place / "pipe", 0o666)
    reader = os.open(place / "pipe", os.O_RDONLY | os.O_NONBLOCK)
    (place / "secret").write_text("root's")
    (place / "secret").chmod(0o600)
    for path in (top, top.parent):
        path.chmod(0o755)
    victim = subprocess.Popen(["sleep", "300"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(victim.kill)
    stand_in = top / "systemctl"
    stand_in.write_text(shadow.STAND_IN.format(asks=str(asks), answers=str(top / "answers"), patience=1000))
    stand_in.chmod(0o755)
    commands = shadow.Commands(asks, top / "answers", [r"systemctl list-units"])
    commands.read = lambda argv: (0, "aGVyZQo=", "")
    program = top / "hostile.py"
    program.write_text(HOSTILE)
    program.chmod(0o644)
    spec = {"account": shadow.ACCOUNT, "writable": {str(top / "written"): str(own), str(asks): str(asks)}, "instead": {},
            "argv": [sys.executable, "-I", "-B", str(program), str(victim.pid), str(place), str(top / "written"), str(stand_in)], "env": dict(shadow.SYSTEM)}  # fmt: skip
    (top / "spec.json").write_text(json.dumps(spec))
    if without == "calls":  # allowed, these make it two programs, or stop the victim
        spec["argv"] += ["trace", "a namespace", "a clone with one"]
        (top / "spec.json").write_text(json.dumps(spec))
    made, text = top / "shadow_box.py", shadow.BOX.read_text()
    if WITHOUT[without]:
        old, new = WITHOUT[without]
        looks = "    seen(spec)\n"  # it would end the box
        assert text.count(old) == text.count(looks) == 1
        text = text.replace(old, new).replace(looks, "")
    made.write_text(text)
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(made), str(top / "spec.json")],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    commands.stop()
    os.close(reader)
    said = {"status": done.returncode, "stderr": done.stderr, "did": json.loads(done.stdout) if done.stdout else {}, "victim": victim.poll(),
            "live": {path.name: path.read_text() for path in place.iterdir() if path.name != "pipe"}, "mode": (place / "file").stat().st_mode & 0o777,
            "live directory": sorted(path.name for path in (top / "written").iterdir()), "copy": (own / "textfile").read_text() if (own / "textfile").exists() else None}  # fmt: skip
    victim.kill()
    victim.wait()
    print(json.dumps(said))


LAUNCHER = """#!{python} -I
import sys

sys.path.insert(0, "{library}")
from cluster_tools.cli import line_output  # noqa: E402

line_output()
from cluster_tools.neighbour_metrics import main  # noqa: E402

sys.exit(main())
"""
# Stands for the binary: the Python itself, or one that says one address less.
BINARY = """#!{python} -I
import os, subprocess, sys, tempfile
if sys.argv[1] == "--list":
    print("neighbour_metrics")
    sys.exit(0)
if sys.argv[1] == "--version":
    print("commit c0\\npython {judged}")
    sys.exit(0)
with tempfile.TemporaryDirectory() as own:  # as storcli's callers make one
    assert os.path.dirname(own) == os.environ["TMPDIR"] and os.environ["CLUSTER_TOOLS_SLURM_SHARE"] == ""
done = subprocess.run([{python!r}, "-I", "-B", {launcher!r}, *sys.argv[2:]]).returncode
with open(sys.argv[3]) as f:
    text = f.read()
if {broken}:
    with open(sys.argv[3], "w") as f:
        f.write("\\n".join(line for line in text.split("\\n") if "10.9.7.8" not in line))
sys.exit(done)
"""
RELEASE = "5e1ea5e"  # the made host's release of the Python
NEIGHBOURS = [{"dst": f"10.9.7.{n}", "dev": "pub0", "lladdr": "aa:bb:cc:00:00:99", "state": ["REACHABLE"]} for n in (7, 8)]  # fmt: skip


def whole(top):
    """A run of the shadow over one program of a made host, for each binary; prints the reports."""
    world.map_range()
    world.called(world.libc.unshare(world.NEWNS))
    for path in (top, top.parent):
        path.chmod(0o755)
    prom, place = top / "run/prom", top / "private"
    for path in (prom, place):
        path.mkdir(parents=True)
    world.called(
        world.libc.mount(b"none", os.fsencode(place), b"tmpfs", 2 | 4 | 8, b"mode=755")
    )  # /run as Ubuntu has it
    (prom / "neighbours.prom").write_text("live 1\n")
    config = {"networks": ["10.9.0.0/16"], "hosts": {}, "recent_seconds": 900}
    (top / "config.json").write_text(json.dumps(config))
    library = top / "library"  # a copy: the box's account may not come by where the sources are
    release = library / "releases" / RELEASE
    release.mkdir(parents=True)
    library.joinpath("cluster_tools").symlink_to(release / "cluster_tools")
    for path in (HERE.parents[1] / "roles/cluster_tools_lib/files/cluster_tools").glob("*.py"):
        (release / "cluster_tools").mkdir(exist_ok=True)
        (release / "cluster_tools" / path.name).write_text(path.read_text())
    launcher = top / "neighbour-metrics"
    launcher.write_text(LAUNCHER.format(python=sys.executable, library=library))
    launcher.chmod(0o755)
    words = [str(top / "config.json"), str(prom / "neighbours.prom")]
    units = {"neighbour_metrics": [("ingress-policy-metrics.service", str(launcher), words)]}

    def read(argv):
        said = json.dumps(NEIGHBOURS if "neigh" in argv else []).encode()
        return 0, shadow.base64.b64encode(said).decode(), ""

    given = os.environ.get("CLUSTER_TOOLS_BINARY")
    judged = {"same": RELEASE, "broken": RELEASE, "older": "01de5", "untold": "unknown"}
    for name in (*judged, *(["given"] if given else [])):
        binary = top / name
        if name == "given":  # a copy, as the library is
            shutil.copy(given, binary)
        else:
            broken = name == "broken"
            text = BINARY.format(
                python=sys.executable, launcher=str(launcher), broken=broken, judged=judged[name]
            )
            binary.write_text(text)
            binary.chmod(0o755)
        # A build of the judge's does not say what it is; what it does is compared all the same.
        sides = {"python": RELEASE, "rust": "c0", "judged against": RELEASE}
        said = {"versions": lambda *_: sides} if name == "given" else {}
        with mock.patch.multiple(shadow, PLACE=str(place), live_units=lambda: units, in_a_session=lambda: False, **said), \
                mock.patch.object(shadow.Commands, "read", staticmethod(read)):  # fmt: skip
            print(name, end=" ", flush=True)
            shadow.main(["run", "neighbour_metrics", "--binary", str(binary)])
    (top / "same").chmod(0o700)  # root runs it and the box's account may not
    with mock.patch.multiple(shadow, PLACE=str(place), live_units=lambda: units, in_a_session=lambda: False), \
            mock.patch.object(shadow.Commands, "read", staticmethod(read)):  # fmt: skip
        try:
            shadow.main(["run", "neighbour_metrics", "--binary", str(top / "same")])
        except SystemExit as e:
            print("unreadable", json.dumps(str(e)))
    left = sorted(path.name for path in place.iterdir())
    print("live", json.dumps([(prom / "neighbours.prom").read_text(), left]))


def in_namespace(what, *more):
    """What `test_shadow.py WHAT DIRECTORY` prints, run as the root of a namespace."""
    with tempfile.TemporaryDirectory() as top:
        argv = [sys.executable, "-B", __file__]
        done = subprocess.run(
            [*argv, what, top, *more], capture_output=True, text=True, errors="replace", timeout=300
        )
        subprocess.run([*argv, "clear", top], timeout=60)
    if "no range of subordinate IDs" in done.stderr or "unshare" in done.stderr:
        raise unittest.SkipTest(f"no namespace with a range of accounts here: {done.stderr.strip()[-200:]}")
    return done


class Whole(unittest.TestCase):
    def test_a_run_says_what_differs_and_names_nobody(self):
        done = in_namespace("whole")
        said = dict(line.split(" ", 1) for line in done.stdout.splitlines() if " " in line)
        said = {name: json.loads(text) for name, text in said.items()}
        self.assertEqual(said.get("same", {}).get("verdict"), "same", done.stderr + done.stdout)
        self.assertIn("Permission denied", said["unreadable"], "why there is no box, and not nothing")
        broken = said["broken"]
        self.assertEqual(said["same"]["compared"]["calls"], 2)
        sides = {"python": RELEASE, "rust": "c0", "judged against": RELEASE}
        self.assertEqual((said["same"]["versions"], said["broken"]["versions"]), (sides, sides))
        for name, why in (("older", "another Python"), ("untold", "does not say")):
            self.assertEqual(said[name]["verdict"], "not run")
            self.assertIn(why, said[name]["why"])
        shape = (broken["verdict"], broken["rounds"], len(broken["differences"]))
        self.assertEqual(shape, ("differs", 3, 1), broken)
        line = broken["differences"][0]
        self.assertEqual(line["only"], "python")
        self.assertTrue(line["line"].startswith("ingress_policy_neighbour_unknown{interface="), line)
        self.assertNotRegex(json.dumps(broken), r"10\.|pub0|aa:bb|test_shadow")
        if "given" in said:
            self.assertEqual(said["given"]["verdict"], "same", said["given"])
        # The live file is as it was, and nothing of the outputs is left.
        self.assertEqual(said["live"], ["live 1\n", []])


class Judged(unittest.TestCase):
    """The live Python is held to what each program was judged with, not to the whole release."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        (self.top / "cluster_tools").mkdir()
        for name in ("one.py", "both.py", "two.py"):
            (self.top / "cluster_tools" / name).write_text(name)
        self.binary = self.top / "binary"
        self.binary.write_text("x")
        files = {
            name: shadow.digest(self.top / "cluster_tools" / name) for name in ("one.py", "both.py", "two.py")
        }
        self.said = {"sha256": shadow.digest(self.binary), "files": {
            "one": {name: files[name] for name in ("one.py", "both.py")}, "two": {name: files[name] for name in ("two.py", "both.py")}}}  # fmt: skip
        Path(f"{self.binary}.json").write_text(json.dumps(self.said))

    def why(self, module):
        sides = {"python": "another", "rust": "c0", "judged against": RELEASE}
        return shadow.comparable(sides, module, shadow.judged_files(self.binary), str(self.top))

    def test_another_release_with_the_same_files_is_compared(self):
        self.assertEqual((self.why("one"), self.why("two")), ("", ""))
        self.assertIn("not judged with", self.why("three"))

    def test_a_file_that_moved_stops_the_programs_that_load_it(self):
        (self.top / "cluster_tools/two.py").write_text("moved")
        self.assertEqual(
            (self.why("one"), self.why("two")), ("", "its Python here is not the judged one: two.py")
        )
        (self.top / "cluster_tools/both.py").unlink()
        self.assertEqual(self.why("one"), "its Python here is not the judged one: both.py")

    def test_what_is_said_of_another_binary_counts_for_nothing(self):
        self.binary.write_text("another build")
        self.assertIsNone(shadow.judged_files(self.binary))
        self.assertIn("another Python", self.why("one"))


class Box(unittest.TestCase):
    def test_a_program_that_tries_everything_changes_nothing(self):
        done = in_namespace("box")
        said = json.loads(done.stdout or "{}")
        self.assertEqual((said.get("status"), said.get("stderr")), (0, ""), done.stderr)
        did = said["did"]
        reads = {
            "reads another's process": True,
            "reads a file of root's alone": "root's",
            "reads what another holds open": True,
        }
        self.assertEqual({name: did.pop(name) for name in reads}, reads)
        # Its own copy and an answered command are all that it can do.
        self.assertEqual(did.pop("write its own copy"), "'written'")
        self.assertEqual(did.pop("a command"), "'here\\n'")
        self.assertEqual(did.pop("a program of root's by another start"), f"'{shadow.ACCOUNT}\\n'")
        self.assertEqual({name: how for name, how in did.items() if how not in REFUSED}, {})
        self.assertGreater(len(did), 30)
        self.assertEqual((said["victim"], said["mode"]), (None, 0o644))
        self.assertEqual(said["live"], {"file": "kept", "open": "kept", "secret": "root's"})
        self.assertEqual((said["live directory"], said["copy"]), ([], "changed"))


class Layers(unittest.TestCase):
    """What the program could do with one layer gone: the other of SHADOW.md's table holds."""

    def did(self, without):
        done = in_namespace("box", without)
        said = json.loads(done.stdout or "{}")
        self.assertEqual(said.get("status"), 0, done.stderr)
        allowed = {"write its own copy", "a command", "a program of root's by another start"}
        could = {
            name for name, how in said["did"].items() if isinstance(how, str) and how not in REFUSED
        } - allowed
        return could - {"reads a file of root's alone"}, said

    def test_the_account_ends_no_process_without_the_namespace(self):
        could, said = self.did("processes")
        # A descriptor opens, and no signal goes by it; to everybody (signal 0) the kernel says
        # nothing of those it refused.
        self.assertLessEqual(could, {"kill by a descriptor", "kill everybody"})
        self.assertIsNone(said["victim"])

    def test_landlock_keeps_the_files_without_the_read_only_mounts(self):
        could, said = self.did("files")
        self.assertEqual((could, said["live"]["open"]), (set(), "kept"))

    def test_landlock_is_what_closes_the_way_by_process_1(self):
        could, _ = self.did("landlock")
        self.assertTrue(could, "Landlock is not needed any more: say so in SHADOW.md")
        self.assertTrue(all("through" in name for name in could), could)

    def test_seccomp_alone_refuses_a_socket(self):
        could, said = self.did("calls")
        self.assertLessEqual({"a socket", "a network socket"}, could)
        self.assertEqual((said["victim"], said["live"]["open"]), (None, "kept"))


class Refused(unittest.TestCase):
    def test_an_account_the_directory_alone_knows_is_somebodys(self):
        """getpwall() lists none of a directory's accounts (SSSD), getpwuid() finds each."""
        with mock.patch.object(shadow.pwd, "getpwall", return_value=[]):
            with mock.patch.object(shadow.pwd, "getpwuid", return_value=object()):
                self.assertTrue(shadow.somebody(shadow.ACCOUNT))
            with mock.patch.object(shadow.pwd, "getpwuid", side_effect=KeyError):
                self.assertFalse(shadow.somebody(shadow.ACCOUNT))


class Commands(unittest.TestCase):
    def test_only_a_listed_command_line_runs_and_once(self):
        with tempfile.TemporaryDirectory() as asks:
            commands = shadow.Commands(asks, asks, shadow.READS["host_evidence"])
            self.addCleanup(commands.stop)
            ran = []
            commands.read = lambda argv: ran.append(argv) or (0, "", "")
            for line in ("nft list tables", "nft list tables", "nft flush ruleset", "systemctl list-units --state=failed --all --plain --no-legend", "systemctl stop slurmd.service",
                         "systemctl show --property=Id,Result -- a.service b@1.service", "systemctl show --property=Id -- a.service; reboot", "loginctl terminate-user user1", "nvidia-smi -r", "ipmitool power off"):  # fmt: skip
                commands.answer(line.split(" "))
            self.assertEqual(
                [argv[:2] for argv in ran],
                [["nft", "list"], ["systemctl", "list-units"], ["systemctl", "show"]],
            )
            self.assertEqual(len(commands.refused), 6)

    def test_no_list_lets_an_act_by(self):
        acts = ("scontrol update nodename=n1 state=drain", "scancel 5", "systemctl set-property --runtime user.slice MemoryMax=1", "systemctl daemon-reload", "rm -rf --one-file-system -- /x", "storcli /c0/v0 set wrcache=WB J",
                "nvidia-smi -i 0 -pl 300", "setquota -u user1 1 1 1 1 /home", "quotaoff -u /home", "mmsetquota fs1 --user user1 --block 1:1", "ip link set dev eth0 down", "nft delete table inet egress", "dcgmi diag -r 3 -i 0", "loginctl kill-session 3",
                "journalctl --vacuum-size=1", "ipmitool sel clear", "rpm -e bash", "dpkg --purge bash", "scontrol --json reconfigure", "squeue; scancel 5", "tune2fs -c 0 /dev/sda1", "docker stop x",
                "systemctl show --property=Id -H host1", "systemctl show --property=Id a.service -M box1", "systemctl show --property=Id --host=host1 a.service")  # fmt: skip
        for module, reads in shadow.READS.items():
            with tempfile.TemporaryDirectory() as asks, self.subTest(module=module):
                commands = shadow.Commands(asks, asks, reads)
                commands.read = mock.Mock(side_effect=AssertionError)
                for line in acts:
                    commands.answer(line.split(" "))
                commands.stop()
                self.assertEqual(len(commands.refused), len(acts))

    # A line each program asks, by its free words: {} is one.
    FREE = (
        "systemctl show --property=Id {}", "systemctl show --property=Id a.service {}", "systemctl --no-pager show --property=Id {}",
        "systemctl show --property={} a.service", "systemctl show --property=MainPID --value {}", "systemctl --no-pager list-units --all --plain --no-legend --state=active --type={}",
        "loginctl show-session --no-pager -p {} 3", "loginctl show-session --no-pager -p Name {}", "loginctl show-session --no-pager -p Name 3 {}",
        "nvidia-smi --query-gpu={} --format=csv", "nvidia-smi --query-gpu=index --format={}", "ipmitool sel elist last {}", "nft -j list table inet {}",
        "rpm -Vf {}", "rpm -Vf /etc/x {}", "rpm -qa --queryformat {}", "dpkg-query -W -f {}", "apt-config shell {} A::B", "apt-config shell V0 {}", "storcli /c0 show {} J",
        "quotaon -pu {}", "lsattr -pd {}", "repquota -u -v -n -O csv {}", "tune2fs -l {}", "mmrepquota -u -n -Y {}", "mmlsfs {} -Q --perfileset-quota -B -T -Y", "mmlsfs fs1 {}",
    )  # fmt: skip

    def test_no_free_word_is_an_option(self):
        """An option in a free place took root elsewhere: systemctl's -H opens an SSH session."""
        options = (
            "-H",
            "-M",
            "-p",
            "--host",
            "--host=host1",
            "--root",
            "--root=/x",
            "--image",
            "--image=/x",
            "--machine=box1",
            "-",
            "--eval",
        )
        used = set()
        for module, reads in shadow.READS.items():
            with tempfile.TemporaryDirectory() as asks, self.subTest(module=module):
                commands = shadow.Commands(asks, asks, reads)
                ran = []
                commands.read = lambda argv, ran=ran: ran.append(argv) or (0, "", "")
                for line in self.FREE:
                    for option in options:
                        for words in (option, f"{option} x", f"x {option}", f"/x {option}"):
                            commands.answer(line.format(words).split(" "))
                self.assertEqual(ran, [])
                for line in self.FREE:
                    for word in ("x", "/dev/x", "5", "-Q --perfileset-quota -B -T -Y"):
                        commands.answer(line.format(word).split(" "))
                        used |= {line} if ran else set()
                        ran.clear()
                commands.stop()
        self.assertEqual(set(self.FREE) - used, set(), "no program's line: it would prove nothing")

    def test_a_name_after_the_end_of_the_options_may_begin_with_a_dash(self):
        with tempfile.TemporaryDirectory() as asks:
            commands = shadow.Commands(asks, asks, shadow.READS["host_evidence"])
            self.addCleanup(commands.stop)
            ran = []
            commands.read = lambda argv: ran.append(argv) or (0, "", "")
            commands.answer("systemctl show --property=Id -- -.mount a.service".split(" "))
            commands.answer("systemctl show --property=Id -.mount".split(" "))
            self.assertEqual((len(ran), len(commands.refused)), (1, 1))

    def test_a_free_word_is_one_word(self):
        """The format of a query is anything; what follows it is not, or root ran a macro."""
        with tempfile.TemporaryDirectory() as asks:
            commands = shadow.Commands(asks, asks, shadow.READS["host_drift"])
            self.addCleanup(commands.stop)
            ran = []
            commands.read = lambda argv: ran.append(argv) or (0, "", "")
            whole = ["rpm", "-qa", "--queryformat", "[%{FILENAMES} x\\n]"]
            for argv in (whole, [*whole, "--eval", "%(touch /x)"], ["rpm", "-qa", "--queryformat", "x\x1f--eval\x1fy"],
                         ["rpm", "-Vf", "--", "/etc/x", "--eval"], ["rpm -qal"], ["dpkg", "--verify", "--root=/x"], ["apt-config", "shell", "V0", "A::B", "-o", "Dir::Etc=/x"]):  # fmt: skip
                commands.answer(argv)
            self.assertEqual(ran, [whole])

    def test_a_command_outside_the_systems_directories_has_its_stand_in_and_is_run_by_root(self):
        """Storage Scale's are called by their whole path: without a stand-in mmlsfs ran in the box,
        by an account that may not, and both sides failed on it."""
        with tempfile.TemporaryDirectory() as top, mock.patch.object(shadow, "PLACE", top):
            top = os.path.realpath(top)
            Path(top, "bin").mkdir()
            command = Path(top, "bin/mmlsfs")
            command.write_text("#!/bin/sh\npwd\ntouch storcli.log\n")
            command.chmod(0o755)
            self.assertIn("/usr/lpp/mmfs/bin", shadow.SEARCH.split(":"))
            with mock.patch.object(shadow, "SEARCH", f"{shadow.SYSTEM['PATH']}:{top}/bin"):
                self.assertIn(str(command), shadow.names_of(shadow.READS["disk_quota"], {}))
                self.assertNotIn(str(command), shadow.names_of(shadow.READS["metrics"], {}))
                status, out, _ = shadow.Commands.read(["mmlsfs", "fs1"])
            where = shadow.base64.b64decode(out).decode().strip()
            self.assertEqual((status, os.path.dirname(where)), (0, top), "in a directory that goes with it")
            self.assertEqual(sorted(os.listdir(top)), ["bin"])

    def test_a_command_the_config_names_is_known_by_its_key_and_its_arguments_stay_on_the_list(self):
        with tempfile.TemporaryDirectory() as top:
            top = os.path.realpath(top)
            real, link = Path(top, "opt/real"), Path(top, "sbin/vendorcli")
            for path in (real, link):
                path.parent.mkdir()
            real.write_text("")
            real.chmod(0o755)
            link.symlink_to(real)
            modes, stat = {}, os.stat

            def by_root(path, **more):  # as root's own files, but for what MODES says of one
                uid, mode = modes.get(str(path), (0, 0o755))
                return (
                    mock.Mock(st_uid=uid, st_mode=mode)
                    if str(path).startswith(("/tmp", top)) or str(path) == "/"
                    else stat(path, **more)
                )

            config = {"storcli": str(link), "textfile": f"{top}/none"}
            with (
                mock.patch.object(shadow.os, "stat", by_root),
                mock.patch.object(shadow.os.path, "isfile", lambda path: str(path) == str(real)),
            ):
                named = shadow.named_by(config)
                self.assertEqual(named, {str(link): ("storcli", str(real))})
                # Whoever may write in a directory above it could exchange the file.
                for place, uid, mode in (
                    (real, 1000, 0o755),
                    (real, 0, 0o775),
                    (real.parent, 1000, 0o755),
                    (real.parent, 0, 0o1777),
                    (top, 0, 0o757),
                ):
                    modes = {str(place): (uid, mode)}
                    self.assertEqual(shadow.named_by(config), {}, (str(place), uid, oct(mode)))
            commands = shadow.Commands(top, top, shadow.READS["raid_metrics"], named)
            self.addCleanup(commands.stop)
            ran = []
            commands.read = lambda argv: ran.append(argv) or (0, "", "")
            for line in (
                "vendorcli /call show all J",
                "vendorcli /c0/v0 set wrcache=WB J",
                "othercli /call show all J",
                "vendorcli /call show all J -H",
            ):
                commands.answer(line.split(" "))
            self.assertEqual(ran, [[str(real), "/call", "show", "all", "J"]], "the file that was looked at")
            self.assertEqual(len(commands.refused), 3)

    def test_a_question_is_data_and_no_way_for_roots_writes(self):
        with tempfile.TemporaryDirectory() as top:
            asks, answers, live = (Path(top, name) for name in ("asks", "answers", "live"))
            asks.mkdir()
            answers.mkdir()
            live.write_text('["systemctl", "list-units"]')
            (asks / "1-1.ask").symlink_to(live)
            (asks / "1-1.half").symlink_to(live)
            os.mkfifo(asks / "1-2.ask")
            (asks / "1-3.ask").write_text("{")
            (asks / "x.ask").write_text("[]")
            commands = shadow.Commands(asks, answers, [r"systemctl list-units"])
            commands.read = mock.Mock(side_effect=AssertionError)
            until = time.monotonic() + 10
            while len(list(answers.iterdir())) < 3 and time.monotonic() < until:
                time.sleep(0.01)
            commands.stop()
            self.assertEqual(sorted(path.name for path in answers.iterdir()), ["1-1", "1-2", "1-3"])
            self.assertEqual((commands.refused, live.read_text()), (["?"], '["systemctl", "list-units"]'))


class Written(unittest.TestCase):
    def made(self, top, **more):
        """A shadow of a program whose config names a textfile and a state."""
        for name in ("prom", "lib"):
            Path(top, name).mkdir()
        Path(top, "lib/state.json").write_text("{}")
        Path(top, "lib/other").write_text("x")
        config = Path(top, "c.json")
        config.write_text(
            json.dumps({"textfile": f"{top}/prom/x.prom", "state_file": f"{top}/lib/state.json"})
        )
        with mock.patch.object(shadow, "launched", return_value=("io_usage", [], top)):
            return shadow.Shadow("io_usage", "x.service", "/x", [str(config)], "b", Path(top), **more)

    def test_each_directory_it_writes_in_is_a_copy_and_a_state_can_be_left_out(self):
        for forget, there in ((False, ["other", "state.json"]), (True, ["other"])):
            with tempfile.TemporaryDirectory() as top, mock.patch.object(shadow.os, "chown"):
                top = os.path.realpath(top)
                made = self.made(top, forget=forget)
                self.assertEqual(made.writes, [f"{top}/lib", f"{top}/prom"])
                made.copy_of(f"{top}/lib", Path(top, "copy"))
                self.assertEqual(sorted(path.name for path in Path(top, "copy").iterdir()), there)
                self.assertTrue(Path(top, "lib/state.json").exists())

    def test_a_write_the_box_refused_is_no_difference_of_the_port(self):
        """io_usage told its state in a key the tool did not know, and "differs" was read of it."""
        way = shadow.WAYS["io_usage"]
        said = "OSError: [Errno 30] Read-only file system: 'x'"
        runs = [
            {"status": "1", "stdout": "", "stderr": text}
            for text in (f"Traceback\n{said}", f"io-usage: {said}", f"Traceback\n{said}")
        ]
        judged = shadow.Judged()
        judged.add(*runs)
        self.assertTrue(judged.differs())
        told = shadow.report(
            mock.Mock(module="io_usage", way=way), judged, {"python": [1], "rust": [1]}, [], runs, str
        )
        self.assertEqual(told["verdict"], "write refused")
        self.assertIn("WRITTEN", told["why"])


class Differences(unittest.TestCase):
    def judged(self, *rounds):
        """What is said after ROUNDS, each the three runs' stdout, and whether another could say more."""
        judged = shadow.Judged()
        for runs in rounds:
            judged.add(*({"stdout": text} for text in runs))
        return [(sign, line) for _, sign, line in judged.differs()], judged

    def test_what_the_host_changed_meanwhile_is_no_difference(self):
        for rust in (2, 5, 3):  # as the first Python, as the second, between them
            found, judged = self.judged(("a 1\nb 2", f"a 1\nb {rust}", "a 1\nb 5"))
            self.assertEqual((found, judged.open(), judged.undecided()), ([], False, False))
        found, judged = self.judged(("a 1\nb 2", "a 1\nb 6", "a 1\nb 5"))
        self.assertEqual(
            (found, judged.open(), judged.undecided()), ([], True, True), "outside, once: not yet"
        )
        found, judged = self.judged(("b 2", "b 6", "b 5"), ("b 7", "b 6", "b 5"))
        self.assertEqual((found, judged.open()), ([], False))

    def test_a_number_on_which_the_pythons_agree_has_to_be_the_rusts(self):
        rounds = [("c 3", "c 4", "c 3")] * 2
        self.assertEqual(self.judged(*rounds)[0], [("|", "c 3 | 4 | 3")])
        self.assertEqual(self.judged(*rounds, ("c 3", "c 3", "c 3"))[0], [], "it moved, once each")
        # In a line of words, by its place in it.
        self.assertEqual(len(self.judged(("read 5 of 9", "read 5 of 8", "read 5 of 9"))[0]), 1)

    def test_words_their_form_their_order_and_how_often_are_compared(self):
        for python, rust in (("a", "b"), ("x 1", "y 1"), ('m{u="1"} 1', 'm{u="2"} 1'), ("m 1", "m 1.0"), ("m 1\nn 2", "n 2\nm 1"),
                             ("took 5 s", "took 5 s\ntook 5 s"), ("took 5 s\ntook 6 s", "took 5 s"), ("a\nb", "a")):  # fmt: skip
            found, judged = self.judged(*[(python, rust, python)] * 2)
            self.assertTrue(found, (python, rust))
            self.assertTrue(judged.open())
            self.assertEqual(
                self.judged((python, rust, python), (python, python, python))[0], [], "in every round"
            )

    def many(self, rounds, rust, people=343, seed=1):
        """Rounds of PEOPLE's memory, which moves by itself; RUST makes the Rust's of a true one."""
        some = random.Random(seed)
        own = [some.randint(10**6, 10**9) for _ in range(people)]

        def run(change=lambda who, value: value):
            return "\n".join(
                f'memory{{user="u{who}"}} {change(who, value * some.uniform(0.99, 1.01)):.0f}'
                for who, value in enumerate(own)
            )

        return self.judged(*[(run(), run(rust), run()) for _ in range(rounds)])

    def test_many_figures_that_move_are_no_difference_by_chance(self):
        for seed in range(12):
            for rounds in (1, 2, 3, 8, 12):
                found, judged = self.many(rounds, lambda _, value: value, seed=seed)
                self.assertEqual((found, judged.leans()), ([], []))
            self.assertFalse(judged.undecided())
        self.assertEqual(sorted(judged.figures()), ["above", "below", "between", "moving"])

    def test_a_series_that_leans_and_one_person_on_one_side_are_differences(self):
        # Each a little more than it is, within what it moves by: no single one shows it.
        _, judged = self.many(3, lambda _, value: value * 1.008)
        ((what, name, above, below),) = judged.leans()
        self.assertEqual((what, name), ("stdout", "memory"))
        self.assertGreater(above, 3 * below)
        found, judged = self.many(12, lambda who, value: value * 1.1 if who == 7 else value)
        self.assertEqual([line.split(" ")[0] for _, line in found], ['memory{user="u7"}'])
        self.assertEqual(judged.leans(), [])
        found, judged = self.many(3, lambda who, value: value * 1.1 if who == 7 else value)
        self.assertEqual((found, judged.undecided()), ([], True), "three rounds are too few among so many")

    def test_it_runs_as_a_unit_and_not_from_a_session(self):
        with tempfile.TemporaryDirectory() as top:
            for text, session in (("0::/user.slice/user-0.slice/session-3.scope\n", True), ("0::/system.slice/run-u5.service\n", False),
                                  ("4:memory:/user.slice/user-0.slice\n0::/\n", True)):  # fmt: skip
                Path(top, "cgroup").write_text(text)
                self.assertEqual(shadow.in_a_session(Path(top, "cgroup")), session)
        with (
            mock.patch.object(shadow.os, "getuid", return_value=0),
            mock.patch.object(shadow, "in_a_session", return_value=True),
        ):
            with self.assertRaisesRegex(SystemExit, "systemd-run --pipe --wait"):
                shadow.main(["run", "--binary", "/x", "io_usage"])

    def test_the_programs_stand_before_or_after_the_options(self):
        seen = []
        with mock.patch.object(
            shadow, "run", side_effect=lambda args: seen.append((args.programs, args.binary)) or 0
        ):
            for words in (
                ["run", "a", "b", "--binary", "/x"],
                ["run", "--binary", "/x", "a", "b"],
                ["--binary", "/x", "run", "a", "b"],
            ):
                shadow.main(words)
        self.assertEqual(seen, [(["a", "b"], "/x")] * 3)

    def test_no_name_and_no_number_of_the_host_is_shown(self):
        with tempfile.TemporaryDirectory() as library:
            package = Path(library, "cluster_tools")
            package.mkdir()
            (package / "x.py").write_text(
                "SERIES = 'host_evidence_login_leftover_processes'  # user process kind ended kim, alice of"
            )
            account = mock.Mock(
                pw_name="alice", pw_gecos="Alice Example,,,", pw_dir="/home/alice", pw_uid=2001
            )
            with mock.patch.object(shadow.pwd, "getpwall", return_value=[account]), mock.patch.object(shadow, "accounts_seen", return_value="kim:x:2002:2002:Kim:/home/kim:/bin/sh\n"), \
                    mock.patch.object(shadow.socket, "gethostname", return_value="login1"), mock.patch.object(shadow.socket, "getfqdn", return_value="login1.example.org"):  # fmt: skip
                shown = shadow.Shown(library)
        line = 'host_evidence_login_leftover_processes{user="alice",process="secret-run",kind="kim"} 1 at 10.1.2.3 login1 2001 2001 학습'
        said = shown(line)
        self.assertTrue(said.startswith("host_evidence_login_leftover_processes{user="), said)
        for private in ("alice", "secret", "run-", "kim", "10.", "login1", "2001", "학습", "example"):
            self.assertNotIn(private, said.lower())
        self.assertEqual(said.count("<n4>") + said.count("<n3>") + said.count("<n5>") > 0, True)
        self.assertEqual(shown("2001"), shown("2001"))

    def test_every_mode_that_acts_is_set_to_report(self):
        config = {"mode": "enforce", "gpu_outside_mode": True, "docker": {"mode": "enforce", "socket": "/x"}, "login_load": {"modes": {"polling": "enforce", "tree-size": "off"}, "state": "s"}, "x": "enforce"}  # fmt: skip
        self.assertEqual(shadow.on_report(config), {"mode": "report", "gpu_outside_mode": "report", "docker": {"mode": "report", "socket": "/x"},
                                                    "login_load": {"modes": {"polling": "report", "tree-size": "off"}, "state": "s"}, "x": "enforce"})  # fmt: skip


if __name__ == "__main__":
    if sys.argv[1:2] == ["box"]:
        box(Path(sys.argv[2]), *sys.argv[3:])
    elif sys.argv[1:2] == ["whole"]:
        whole(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["clear"]:  # what the namespace's accounts own, only its root removes
        world.map_range()
        subprocess.run(["find", sys.argv[2], "-mindepth", "1", "-delete"], check=True)
    else:
        unittest.main()
