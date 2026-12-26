#!/usr/bin/env python3
"""The Python that is live on a host and the Rust, on the same moment of it, neither able to act.

    shadow.py plan --binary PATH                 what would run here, and what a run would settle
    shadow.py run [PROGRAM ...] --binary PATH    runs them; the differences on standard output,
                  [--rounds N] [--keep]          with nothing in them of a person or the host

Each program is run as its unit on this host runs it: the unit's command line, the config
that is live, with every mode in it that ends or removes something set to report. Three times
in turn: Python, Rust, Python. What the Rust does otherwise than both Pythons, in every round,
is a difference; what changes between the Pythons is the host's own. Both run in a box
(shadow_box.py) that lets them read the host and change nothing. The commands a program starts
are stand-ins: this program runs a command that reads once, where it is on the list of
the program's (READS), and gives all three the same answer; any other is refused, and written
down.

What leaves the host is the report alone (`shown`): a word stands in it only if the package's
own source has it and no account, host or home of this one is called so; every other word
and every number is a sign, the same for the same word. The outputs themselves stay in a
directory of root's, and go when the run ends unless --keep is given.

rust/SHADOW.md has the design, and what a run settles for each program. Run by root, on a
host of the cluster; it needs rust/tools/shadow_box.py beside it. Python 3.9 or newer, standard
library only.
"""

import argparse
import base64
import difflib
import hashlib
import json
import math
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BOX = Path(__file__).resolve().with_name("shadow_box.py")
PLACE = "/run"  # in memory, where the outputs are until the run ends
LIMIT = 180  # seconds for one run of a program
COMMAND_LIMIT = 60  # and for one command that reads
SYSTEM = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
# Where the commands are that have a stand-in: the system's, and Storage Scale's, which its callers
# name by their whole path. One left out here runs in the box itself, by an account that may not.
SEARCH = f"{SYSTEM['PATH']}:/usr/lpp/mmfs/bin"
# What each side is given. No share of Slurm's answers: it is asked by a socket, and the box has none.
# A program that is live in Rust is run in Python all the same (command.j2).
ENV = {"rust": {**SYSTEM, "HOME": "/", "LANG": "C.UTF-8", "CLUSTER_TOOLS_SLURM_SHARE": ""}}
ENV["python"] = {**ENV["rust"], "CLUSTER_TOOLS_SIDE": "python"}
COPY_FILES, COPY_BYTES = 2000, 256 << 20  # of a directory a program writes
# An account number that no account has, from here down: it owns no file and no process.
ACCOUNT = 64998

# A free word never begins with "-", where the command would read an option in it (systemctl's -H
# goes to another host): only after "--" may a name (the unit `-.mount`).
ANY_NAME = r"[\w@:.\\-]+"
NAME = rf"(?!-){ANY_NAME}"
UNITS = rf"(-- {ANY_NAME}( {ANY_NAME})*|{NAME}( {NAME})*)"
FORMAT = r"(?!-)[^\x1f]+"
PATHS = r"(-- )?/\S+( /\S+)*"
# The commands that read, by program: each whole command line, its name without a directory.
SYSTEMCTL = (r"systemctl list-units --state=failed --all --plain --no-legend", r"systemctl list-dependencies --plain --all --no-pager default\.target",
             r"systemctl --no-pager list-dependencies --plain --all default\.target", rf"systemctl (--no-pager )?show (--no-pager )?--property=[\w,]+ {UNITS}",
             r"systemctl --no-pager list-units --all --plain --no-legend --state=active --type=[\w,]+", rf"systemctl show --property=MainPID --value {NAME}")  # fmt: skip
READS = {
    "host_evidence": (*SYSTEMCTL, r"loginctl list-sessions --no-legend --no-pager", r"loginctl show-session --no-pager( -p \w+)+( \w+)+",
                      r"nvidia-smi --query-(compute-apps|gpu)=[\w.,]+ --format=[\w,]+", r"ipmitool sel elist last \d+", r"nft list tables",
                      r"journalctl --quiet --no-pager --output=json --list-boots", r"journalctl --quiet --no-pager --output=json --output-fields=_BOOT_ID _PID=1 UNIT=shutdown\.target MESSAGE_ID=[0-9a-f]{32}"),
    "egress_metrics": (rf"nft -j list table inet {NAME}", r"ip -j addr"),
    "neighbour_metrics": (r"ip -j -s neigh show", r"ip -j addr( show)?"),
    "host_drift": (r"rpm -qal", r"rpm -Va --configfiles", rf"rpm -Vf {PATHS}", rf"rpm -qa --queryformat {FORMAT}", rf"dpkg-query -W -f {FORMAT}", r"dpkg --verify",
                   r"debconf-show libpam-runtime", r"authselect check", r"apt-config shell( \w+ [\w:/]+)+"),
    "package_copies": (r"rpm -qal", rf"rpm -qa --queryformat {FORMAT}", rf"dpkg-query -W -f {FORMAT}"),
    "units_kept": SYSTEMCTL,
    "metrics": (r"scontrol --all -d --json show jobs", r"scontrol --all --json show nodes", r"scontrol --all show partition -o", r"scontrol --json show config"),
    "io_usage": (r"scontrol listpids",),
    "journald": (r"journalctl --system --header --no-pager",),
    "raid_metrics": (r"storcli(64)? /c(all|\d+)(/(vall|eall/sall|sall|cv|bbu))? show( \w+)? J",),
    "raid_policy": (r"storcli(64)? /c(all|\d+)(/vall)? show( \w+)? J",),
    "power_policy": (r"nvidia-smi --query-gpu=[\w.,]+ --format=[\w,]+",),
    "disk_quota": (r"quotaon -p[uP] /\S+", r"lsattr -pd /\S+", r"repquota (-u -v|-P -v|-v -u|-v -P) -n -O csv /\S+", r"tune2fs -l /dev/\S+", r"mmrepquota -u -n -Y \w+", r"mmlsfs \w+ -Q --perfileset-quota -B -T -Y"),
}  # fmt: skip


class Way:
    """How a program is run in the shadow. WORDS changes the unit's arguments; WRITES: which of
    them, by place, are files it writes, beside those its config names (WRITTEN)."""

    def __init__(self, settles, *, words=lambda words: words, writes=(), masks=(), never=""):
        self.settles, self.words, self.writes, self.masks, self.never = settles, words, writes, masks, never


# What the configs name of the files a program writes, and of those what it remembers from one run
# to the next (tests/cluster-tools-lib/test_shadow_config.py: every path a role writes in one).
STATE = ("state", "state_file", "history")
WRITTEN = ("textfile", "textfile_kept", "scan_textfile", "scan_textfile_kept", *STATE)
REFUSED_WRITE = "Read-only file system"  # how a write in the box ends that has no copy to go to
BUDGET = (r"timed out after \d+(\.\d+)? seconds", "timed out after N seconds")
WAYS = {
    "host_evidence": Way("the real answers of nvidia-smi, systemctl, loginctl, ipmitool and nft; the size, the order and the odd names of a whole /proc; cgroup files of the kernel that runs; how long a run takes on them",
                         masks=(BUDGET,), never="dockerd's list and the kernel stacks: no socket and no CAP_SYS_ADMIN in the box"),
    "egress_metrics": Way("nft's own JSON of the loaded tables, ip's of the addresses, /proc/net with every socket of the host, and which process holds each", writes=(1,),
                          never="a tailscaled's answers: no socket in the box, so each is held to share"),
    "neighbour_metrics": Way("ip's own JSON of the neighbour table, with the states and ages the kernel gives", writes=(1,)),
    "host_drift": Way("the package database, the changed files, the histories of apt and dnf and the audit log as they are on a host that has lived", words=lambda words: ["run", *words[1:]]),
    "container_gc": Way("the stores there are, with the times and owners the filesystem gives, and what it would remove"),
    "package_copies": Way("the package database, and the copies packages left on the host"),
    "metrics": Way("slurmctld's JSON of every job and node there is", writes=(-1,)),
    "io_usage": Way("io.stat, diskstats and the counters of every process, twice", never="the parallel filesystem's own counters: its commands are not on the list"),
    "journald": Way("journalctl's header of the journals there are", writes=(0,)),
    "log_search": Way("rsyslog's own queue files", writes=(0,)),
    "pin_watch": Way("the pins that are declared", writes=(1, 2), never="the servers' answers: no network in the box"),
    "tls_expiry": Way("the certificates that are declared", writes=(1, 2)),
    "raid_metrics": Way("storcli's JSON of the controllers there are"),
    "raid_policy": Way("storcli's JSON, and what the policy would set", words=lambda words: ["check", *words[1:]]),
    "power_policy": Way("nvidia-smi's words for the cards there are, and what the policy would set", words=lambda words: ["check", *words[1:]]),
    "io_fairness": Way("the disks and the iocost files of the kernel that runs", words=lambda words: ["show", *words[1:]]),
    "disk_quota": Way("the quota tools' own words", words=lambda words: words if words[1:] == ["metrics"] else None, never="the folders' sizes: `scan` walks every home"),
    "scratch_space": Way("the folders there are, with their times and owners", words=lambda words: [*words[:1], "purge", "--check"]),
    "home_links": Way("the homes there are, and what a run would move", words=lambda words: ["plan", *words[1:]]),
}  # fmt: skip
# The programs with no way to run without acting, or none that says anything, and what says it.
INSTEAD = {
    "container_conf": "it prints one value of two files: both by hand, their outputs compared",
    "bmc_reachability": "it only asks the network, which the box refuses: both by hand, one after the other",
    "login_reserve": "`login-reserve --dry-run` prints the figures it would set: compare that output of both by hand",
    "service_budget": "it only sets a slice: its judged cases, and `systemctl show` of the slice after the first live run",
    "boots": "it writes down the boot it runs in: by hand on one host, `boots unclean` of both, which must print one number",
    "units_kept": "`snapshot` writes one file and `verify` waits for units: run both `snapshot`s to a file of one's own and compare",
    "fs_usage": "it loads a program into the kernel (bpftrace) for a minute: the two one after the other on a quiet host, by an administrator",
    "nfsd_usage": "as fs_usage",
    "dcgm_diag": "its diagnosis takes the GPUs: in a job of its own on a drained node, both on the same card",
    "user_path_check": "it starts jobs and logins of its own: the first live run",
    "gres_topology": "it prints from slurm.conf and /sys: both by hand, their outputs compared",
    "cpus": "it prints the CPUs of its own cgroup: both by hand, their outputs compared",
    "sq": "it asks slurmctld and only prints: both by hand, by an ordinary user",
    "unix_http": "the child of egress_metrics; judged alone",
    "alert_notices": "its output is a message to people: the judge's stand-in for Slack, then a channel of one's own",
    "alert_acknowledged": "as alert_notices",
    "slack_apps": "it changes the apps at Slack: its judged cases, then the first live run by an administrator",
    "bot_serve": "it becomes another program on a request: its judged cases",
    "private_dirs": "it moves a person's files at a login: its `plan` by hand, then a test account",
    "move_to_owners": "it changes the owner of files: its `plan`, once it is needed",
    "people_renumber": "it changes numbers all over a host, once: its `plan`",
    "shared_data": "its requests come from people through the bot: `metrics` alone could run here, once its store may be read",
}


def refuse(why):
    sys.exit(f"shadow: {why}")


# --- what is live here ---------------------------------------------------------------------


def launched(path):
    """(the module, its first arguments, the package's directory) of a command of ours at PATH
    (roles/cluster_tools_lib, command.j2), or None."""
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        return None
    module = re.search(r"^from cluster_tools\.(\w+) import main", text, re.M)
    library = re.search(r'^sys\.path\.insert\(0, "([^"]+)"\)', text, re.M)
    first = re.search(r"^sys\.argv\[1:1\] = (\[.*\])$", text, re.M)
    if not module or not library:
        return None
    return module[1], json.loads(first[1]) if first else [], library[1]


def live_units():
    """{module: [(unit, the command, its arguments)]} of the units of this host that run one of
    our commands."""
    listed = subprocess.run(["systemctl", "list-unit-files", "--type=service", "--plain", "--no-legend", "--no-pager"],
                            capture_output=True, text=True, errors="replace", timeout=COMMAND_LIMIT, env=SYSTEM, check=True).stdout  # fmt: skip
    units = [line.split()[0] for line in listed.splitlines() if line.strip() and "@." not in line.split()[0]]
    shown = subprocess.run(["systemctl", "show", "--no-pager", "--property=Id,ExecStart", "--", *units],
                           capture_output=True, text=True, errors="replace", timeout=COMMAND_LIMIT, env=SYSTEM, check=True).stdout  # fmt: skip
    found = {}
    for block in shown.split("\n\n"):
        unit = re.search(r"^Id=(.*)$", block, re.M)
        for line in re.findall(r"^ExecStart=.*?argv\[\]=(.*?) ;", block, re.M):
            words = line.split()
            ours = launched(words[0]) if words and words[0].startswith("/") else None
            if unit and ours:
                found.setdefault(ours[0], []).append((unit[1], words[0], words[1:]))
    return found


def on_report(value, name=""):
    """VALUE (a config) with every mode that acts set to report."""
    if isinstance(value, dict):
        under = name == "modes"
        return {key: on_report(one, "mode" if under else key) for key, one in value.items()}
    if (name == "mode" or name.endswith("_mode")) and value in ("enforce", True):
        return "report"
    return value


# --- the commands ----------------------------------------------------------------------------

STAND_IN = """#!/usr/bin/python3 -I
import base64, json, os, sys, time
name = f"{{os.getpid()}}-{{time.monotonic_ns()}}"
ask, answer = os.path.join({asks!r}, name), os.path.join({answers!r}, name)
with open(ask + ".new", "w") as f:
    json.dump([os.path.basename(sys.argv[0]), *sys.argv[1:]], f)
os.rename(ask + ".new", ask + ".ask")
for _ in range({patience}):
    if os.path.exists(answer):
        with open(answer) as f:
            status, out, err = json.load(f)
        sys.stdout.buffer.write(base64.b64decode(out))
        sys.stdout.flush()
        sys.stderr.buffer.write(base64.b64decode(err))
        sys.exit(status)
    time.sleep(0.01)
sys.exit(124)
"""
APART = "\x1f"  # between the words of a command line: no word of a pattern reaches over it
MOST_ASKED = 1 << 20  # bytes of one question


def pattern(words):
    """A line of READS, matched word by word: what may be free in one is free within one word."""
    return re.compile(words.replace(" ", APART))


class Commands:
    """Answers the stand-ins: a command that reads (READS) is run once, by root and outside the
    box, and its answer given to whoever asks the same; any other is refused. Both are kept.

    The questions come from the box, in a directory its account writes: each is read as data, a
    regular file and no link. The answers go to a directory of root's, so nothing there can
    lead a write of root's elsewhere. NAMED (named_by): where a command is that is in none of the system's
    directories, by the live config."""

    def __init__(self, asks, answers, reads, named=None):
        self.asks, self.answers = str(asks), str(answers)
        self.reads = [pattern(one) for one in reads]
        self.paths = {os.path.basename(name): path for name, (_, path) in (named or {}).items()}
        # A vendor's build of storcli has another name: the config's key says what it is.
        self.known_as = {
            os.path.basename(name): key.replace("_", "-") for name, (key, _) in (named or {}).items()
        }
        self.given, self.refused, self.asked, self.over = {}, [], [], False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.over:
            for name in sorted(os.listdir(self.asks)):
                if re.fullmatch(r"\d+-\d+\.ask", name):
                    argv = self.question(os.path.join(self.asks, name))
                    os.unlink(os.path.join(self.asks, name))
                    self.tell(name[: -len(".ask")], self.answer(argv))
            time.sleep(0.005)

    @staticmethod
    def question(path):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return ["?"]
        with open(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ["?"]
            try:
                said = json.loads(f.read(MOST_ASKED))
            except ValueError:
                return ["?"]
        return said if isinstance(said, list) and said and all(isinstance(w, str) for w in said) else ["?"]

    def tell(self, name, answer):
        beside = os.path.join(self.answers, f".{name}")
        with open(beside, "x") as f:
            json.dump(answer, f)
        os.chmod(beside, 0o644)
        os.rename(beside, os.path.join(self.answers, name))

    def answer(self, argv):
        line = APART.join(argv)
        self.asked.append(" ".join(argv))
        if line not in self.given:
            known = APART.join([self.known_as.get(argv[0], argv[0]), *argv[1:]])
            if not any(APART in word or "\0" in word for word in argv) and any(
                one.fullmatch(asked) for one in self.reads for asked in (line, known)
            ):
                self.given[line] = self.read([self.paths.get(argv[0], argv[0]), *argv[1:]])
            else:
                self.refused.append(" ".join(argv))
                self.given[line] = (
                    1,
                    "",
                    base64.b64encode(b"shadow: this command is not run here\n").decode(),
                )
        return self.given[line]

    @staticmethod
    def read(argv):
        try:
            # storcli writes its log where it runs.
            with tempfile.TemporaryDirectory(prefix="shadow-", dir=PLACE) as cwd:
                done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=COMMAND_LIMIT, cwd=cwd,
                                      env={**SYSTEM, "PATH": SEARCH}, start_new_session=True)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as e:
            return 127, "", base64.b64encode(f"{e}\n".encode()).decode()
        status = done.returncode if done.returncode >= 0 else 128 - done.returncode
        return status, base64.b64encode(done.stdout).decode(), base64.b64encode(done.stderr).decode()

    def taken(self):
        """What was asked since the last look."""
        asked, self.asked = self.asked, []
        return asked

    def stop(self):
        self.over = True
        self.thread.join()


# Stand-ins too, on every program's list or not: the commands that act or speak.
ALWAYS = (
    "rm nft ip systemctl loginctl scontrol squeue scancel docker nvidia-smi ipmitool mail sendmail curl ssh"
)


def roots_alone(path):
    """Whether root alone can change what is at PATH, a path without links: the file and every
    directory above it are root's and nobody else may write in them. In a sticky directory another
    may not move root's file, but could have put this one there."""
    return all(
        one.st_uid == 0 and not one.st_mode & 0o022 for one in map(os.stat, [path, *Path(path).parents])
    )


def named_by(config):
    """{a command as CONFIG names it, by its whole path: (the config's key, the file it leads to)},
    where root alone can change that file. Root runs the file that was looked at, not the name."""
    found = {}
    for key, value in config.items():
        if isinstance(value, str) and value.startswith("/"):
            path = os.path.realpath(value)
            if os.path.isfile(path) and os.access(path, os.X_OK) and roots_alone(path):
                found[value] = (key, path)
    return found


def names_of(reads, config):
    """Every path at which a command of READS or one CONFIG names is on this host."""
    names = {re.match(r"\w[\w-]*", one)[0] for one in reads} | set(ALWAYS.split())
    paths = {Path(directory, name) for directory in SEARCH.split(":") for name in names}
    paths |= {Path(value) for value in named_by(config)}
    return sorted({os.path.realpath(path) for path in paths if path.is_file()})


# --- one run ------------------------------------------------------------------------------


def accounts_seen():
    """/etc/passwd as a program in the box needs it: with whoever runs something here, from the
    directory service too, which it could not ask itself."""
    uids = set()
    for status_ in Path("/proc").glob("[0-9]*/status"):
        try:
            uids |= {
                int(word)
                for line in status_.read_bytes().split(b"\n")
                if line.startswith(b"Uid:")
                for word in line.split()[1:]
            }
        except OSError:
            continue
    lines = Path("/etc/passwd").read_text(errors="surrogateescape").splitlines()
    known = {line.split(":")[2] for line in lines if line.count(":") >= 6}
    for uid in sorted(uids):
        if str(uid) not in known:
            try:
                one = pwd.getpwuid(uid)
            except KeyError:
                continue
            lines.append(
                ":".join(
                    (
                        one.pw_name,
                        "x",
                        str(one.pw_uid),
                        str(one.pw_gid),
                        one.pw_gecos,
                        one.pw_dir,
                        one.pw_shell,
                    )
                )
            )
    return "\n".join(lines) + "\n"


def copied(directory, into, account):
    """A copy of the files of DIRECTORY, ACCOUNT's own, for a program to write in."""
    into.mkdir(parents=True)
    files = size = 0
    for entry in os.scandir(directory):
        st = entry.stat(follow_symlinks=False)
        if stat.S_ISREG(st.st_mode):
            files, size = files + 1, size + st.st_size
            if files > COPY_FILES or size > COPY_BYTES:
                refuse(f"{directory} holds too much to copy: is it a directory of its own?")
            shutil.copy2(entry.path, into / entry.name)
            os.chown(into / entry.name, account, account)
        elif stat.S_ISDIR(st.st_mode):
            (into / entry.name).mkdir()  # there, and empty: a mount may stand on it
    shutil.copystat(directory, into)
    os.chown(into, account, account)


def files_of(top):
    """{name: (mode, content, when it was written)} of the files a program left: a link is told as
    one, as it may lead root to a file the program could not read."""
    found = {}
    for path in sorted(top.rglob("*")):
        st = path.lstat()
        if stat.S_ISREG(st.st_mode):
            found[str(path.relative_to(top))] = (
                stat.S_IMODE(st.st_mode),
                path.read_bytes(),
                (st.st_ino, st.st_mtime_ns),
            )
        elif not stat.S_ISDIR(st.st_mode):
            found[str(path.relative_to(top))] = (0, b"no regular file", None)
    return found


class Shadow:
    """The runs of one program of this host."""

    def __init__(self, module, unit, command, words, binary, private, forget=False):
        self.module, self.unit, self.way = module, unit, WAYS[module]
        self.binary, self.private = binary, private
        self.scratch = private / "scratch"
        self.scratch.mkdir(exist_ok=True)
        _, first, self.library = launched(command)
        self.command, self.words = command, self.way.words([*first, *words])
        if self.words is None:
            raise LookupError(f"{unit} does something else than what is run here")
        self.first = first
        self.config, self.config_path = self.read_config()
        self.states, self.forget = set(), forget
        self.writes = self.written()

    def read_config(self):
        for word in self.words:
            if word.startswith("/") and word.endswith((".json", ".yml")) and os.path.isfile(word):
                try:
                    return on_report(json.loads(Path(word).read_text())), word
                except ValueError:
                    break
        return {}, None

    def written(self):
        """The directories it writes in."""
        named = [self.words[place] for place in self.way.writes if len(self.words) > place]

        def look(config):
            for key, value in config.items():
                if isinstance(value, dict):
                    look(value)
                elif key in WRITTEN and isinstance(value, str) and value.startswith("/"):
                    named.append(value)
                    if key in STATE:
                        self.states.add(os.path.realpath(value))

        look(self.config if isinstance(self.config, dict) else {})
        directories = {os.path.realpath(os.path.dirname(path)) for path in named}
        for directory in directories:
            if directory.count("/") < 2 or not os.path.isdir(directory):
                raise LookupError(f"{directory} is no directory of its own here")
        # One inside another is in the other's mount: the outer one first.
        return sorted(directories)

    def copy_of(self, directory, into):
        copied(directory, into, ACCOUNT)
        for path in self.states if self.forget else ():
            if os.path.dirname(path) == directory:
                (into / os.path.basename(path)).unlink(missing_ok=True)

    def argv(self, side):
        # The launcher puts its own first words before these, the binary is given them.
        given = self.words[len(self.first):] if self.words[: len(self.first)] == self.first else self.words  # fmt: skip
        if side == "python":
            return [sys.executable, "-I", "-B", self.command, *given]
        return [str(self.binary), self.module, *self.words]

    def run(self, side, commands, asks, number):
        place = self.private / f"{self.module}-{number}-{side}"
        place.mkdir()
        # An empty directory of its own for what it makes meanwhile, by one name in every run.
        (place / "scratch").mkdir()
        os.chown(place / "scratch", ACCOUNT, ACCOUNT)
        writable, instead = {str(asks): str(asks), str(self.scratch): str(place / "scratch")}, {}
        before = {}
        for n, directory in enumerate(self.writes):
            copy = place / f"written-{n}"
            self.copy_of(directory, copy)
            writable[directory] = str(copy)
            before[n] = files_of(copy)
        if self.config_path:
            mild = place / "config"
            mild.write_text(json.dumps(self.config))
            instead[os.path.realpath(self.config_path)] = str(mild)
        instead["/etc/passwd"] = str(self.private / "passwd")
        for path in names_of(
            READS.get(self.module, ()), self.config if isinstance(self.config, dict) else {}
        ):
            instead[path] = str(self.private / "stand-ins" / os.path.basename(path))
        spec = {
            "account": ACCOUNT, "writable": writable, "instead": instead, "argv": self.argv(side),
            "env": {**ENV[side], "TMPDIR": str(self.scratch)},
        }  # fmt: skip
        told = place / "spec.json"
        told.write_text(json.dumps(spec))
        commands.taken()
        began = time.time()
        with open(place / "out", "wb") as out, open(place / "err", "wb") as err:
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", str(BOX), str(told)],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            try:
                status = child.wait(LIMIT)
            except subprocess.TimeoutExpired:
                status = "hung"
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
        took = time.time() - began
        files = {}
        for n, directory in enumerate(self.writes):
            after = files_of(place / f"written-{n}")
            for name, what in after.items():
                if before[n].get(name) != what:  # written, be it with what stood there before
                    files[f"{directory}/{name}"] = what
        seen = {"status": str(status).encode(), "stdout": (place / "out").read_bytes(), "stderr": (place / "err").read_bytes(),
                "calls": "\n".join(commands.taken()).encode()}  # fmt: skip
        for path, (mode, content, _) in files.items():
            seen[path] = f"mode {mode:o}\n".encode() + content
        return {what: self.masked(text, began, time.time()) for what, text in seen.items()}, took

    def masked(self, raw, began, ended):
        """RAW as text, without what cannot be equal: this moment, and the masks of the judge."""
        text = raw.decode("utf-8", "backslashreplace")

        def moment(found):
            return "MOMENT" if began - 2 <= float(found[0]) <= ended + 2 else found[0]

        text = re.sub(r"\b\d{10}(\.\d+)?\b", moment, text)
        for pattern, stands in self.way.masks:
            text = re.sub(pattern, stands, text)
        return text


# --- what differs, and what of it may be shown ---------------------------------------------


def apart(one, other):
    """{(what, sign, line)} of the lines the two runs do not share."""
    found = set()
    for what in {*one, *other}:
        old, new = (run.get(what, "") for run in (one, other))
        if old != new:
            for line in difflib.unified_diff(old.split("\n"), new.split("\n"), lineterm="", n=0):
                if line[:3] not in ("---", "+++") and line[:2] != "@@":
                    found.add((what, line[0], line[1:]))
    return found


NUMBER = re.compile(r"\d+(?:\.\d+)?")
SERIES = re.compile(r"([A-Za-z_:][\w:]*)(?:\{.*\})? (\S+)")
ENOUGH = 3  # rounds that a difference has to stand in
CHANCE = 0.01  # how likely, at most, chance alone put one figure on one side in every round
LEAN = 0.001  # and how likely, at most, it put so many of one series' figures on one side


def shape(row):
    what, _, line = row
    return what, NUMBER.sub("#", line)


def figures_of(run):
    """{the place of each number in what RUN wrote: the number}: a series by its name and labels,
    any other number by its line without the numbers, which of these lines it is, and which number
    in it."""
    found = {}
    for what, text in run.items():
        nth = {}
        for line in text.split("\n"):
            places, numbers = places_of(what, line, nth)
            found.update(zip(places, numbers))
    return found


def places_of(what, line, nth):
    series = SERIES.fullmatch(line)
    if series:
        try:
            return [(what, line[: series.start(2)], series[1])], [float(series[2])]
        except ValueError:
            pass
    name = shape((what, "", line))
    nth[name] = nth.get(name, 0) + 1
    numbers = [float(number) for number in NUMBER.findall(line)]
    return [(*name, nth[name], index) for index in range(len(numbers))], numbers


class Judged:
    """What the rounds say of the Rust, each a run of it between two of the Python.

    A line is a difference if both Pythons have it and the Rust does not, or the other way round,
    in every round. So is a number on which the Pythons agree and the Rust does not. A number
    that moves by itself (a person's memory) is judged by its side: with no fault it lies above
    both Pythons in a third of the rounds, below both in a third. So one that is on one side in every
    round is a difference once that many rounds make it unlikely for any of the numbers there are;
    and where many of one series are, each a little, their lean to one side is one."""

    def __init__(self):
        self.rounds, self.lasting, self.lines, self.sides, self.moving = 0, None, {}, {}, set()

    def add(self, first, rust, second):
        self.rounds += 1
        runs = [figures_of(run) for run in (first, rust, second)]
        shared = set(runs[0]) & set(runs[1]) & set(runs[2])
        apart_from_both, rows = apart(first, rust) & apart(second, rust), set()
        odd = {place[:2] for run in runs for place in set(run) - shared}  # not as many of them in each
        for row in apart_from_both:
            what, sign, line = row
            places, numbers = places_of(what, line, {})
            same = all(
                runs[side].get(place) == number for side in (0, 2) for place, number in zip(places, numbers)
            )
            moved_line = all(line in run.get(what, "").split("\n") for run in (first, rust, second))
            # Its numbers are judged below; its words, their form, their place and how often are here.
            if not places or places[0][:2] in odd or moved_line or (sign == "+" and same):
                rows.add(row)
        for place in shared:
            before, own, after = (run[place] for run in runs)
            if before != after:
                self.moving.add(place)
            side = (own > max(before, after)) - (own < min(before, after))
            self.sides.setdefault(place, []).append(side)
            if side:
                self.lines[place] = (
                    place[0],
                    f"{place[1]}{'' if len(place) == 3 else ' '}{before:g} | {own:g} | {after:g}",
                )
        found = {(row[1], shape(row)): row for row in rows}
        kept = (
            found if self.lasting is None else {key: row for key, row in found.items() if key in self.lasting}
        )
        self.lasting = kept

    def one_sided(self):
        """The numbers on one side in every round there was."""
        return {
            place
            for place, sides in self.sides.items()
            if len(sides) == self.rounds and sides[0] and len(set(sides)) == 1
        }

    def certain(self):
        """Whether chance is unlikely to have put any moving number on one side in every round."""
        return 2 * len(self.moving) * 3.0**-self.rounds < CHANCE

    def leans(self):
        """[(file, series, how many of it above, how many below)] of those that lean."""
        counts = {}
        for place in self.moving:
            if len(place) == 3:
                lean = sum(self.sides.get(place, ()))
                above, below = counts.get((place[0], place[2]), (0, 0))
                counts[place[0], place[2]] = (above + (lean > 0), below + (lean < 0))
        return [
            (*name, above, below)
            for name, (above, below) in sorted(counts.items())
            if by_chance(max(above, below), above + below) * len(counts) < LEAN
        ]

    def open(self):
        """Whether another round could still say something: what stood in ENOUGH rounds stands, but
        for the numbers that move, among which chance has to be ruled out."""
        return self.undecided() or (self.rounds < ENOUGH and bool(self.lasting or self.one_sided()))

    def differs(self):
        """[(file, sign, line)]: the lasting differences, a number as Python | Rust | Python."""
        sided = {place for place in self.one_sided() if place not in self.moving or self.certain()}
        return [
            *sorted(self.lasting.values()),
            *sorted((what, "|", line) for what, line in map(self.lines.get, sided)),
        ]

    def undecided(self):
        return bool(self.one_sided() & self.moving) and not self.certain()

    def figures(self):
        """How the numbers that move by themselves lay, over all rounds."""
        sides = [side for place in self.moving for side in self.sides[place]]
        return {
            "moving": len(self.moving),
            "above": sides.count(1),
            "between": sides.count(0),
            "below": sides.count(-1),
        }


def by_chance(most, of):
    """How likely it is that of so many, each as likely above as below, MOST or more are on one side."""
    return min(1.0, 2 * sum(math.comb(of, count) for count in range(most, of + 1)) / 2**of) if of else 1.0


class Shown:
    """Text that may leave the host: a word stands only if the package's source has it and it
    names no account, host or home here; any other is a sign, the same for the same word."""

    def __init__(self, library):
        sources = [path.read_text(errors="replace") for path in Path(library, "cluster_tools").glob("*.py")]
        self.words = {word for text in sources for word in re.findall(r"\w+", text) if not word.isdigit()}
        self.words |= {"MOMENT", "N", "mode", "status", "stdout", "stderr", "calls"}
        self.private = {
            part.lower()
            for name in (socket.gethostname(), socket.getfqdn())
            for part in re.findall(r"\w+", name)
        }
        for one in pwd.getpwall():
            self.private |= {
                part.lower()
                for text in (one.pw_name, one.pw_gecos, os.path.basename(one.pw_dir))
                for part in re.findall(r"\w+", text)
            }
        for line in accounts_seen().splitlines():
            self.private |= {
                part.lower()
                for part in re.findall(r"\w+", " ".join(line.split(":")[:1] + line.split(":")[4:6]))
            }
        # Said by programs about themselves, and accounts of every system: they name nobody.
        self.private -= {"root", "nobody", "mode", "status", "calls", "n", "run", "var", "home"}
        self.signs = {}

    def sign(self, kind, word):
        known = self.signs.setdefault(kind, {})
        return f"<{kind}{known.setdefault(word, len(known) + 1)}>"

    def __call__(self, text):
        def one(found):
            word = found[0]
            if word in ("0", "1"):
                return word
            if re.fullmatch(r"\d+", word):
                return self.sign("n", word)
            return word if word in self.words and word.lower() not in self.private else self.sign("w", word)

        return re.sub(r"\w+", one, text)


def nothing_in(seen):
    """Why runs that are alike show nothing of the program: it did not start, or did nothing."""
    if any(
        "Traceback (most recent" in one["stderr"] or one["status"] in ("125", "126", "127", "hung")
        for one in seen
    ):
        return "a run did not start, or did not come to its end"
    # A file is told with its mode first: one written empty says no more than none.
    if not any(
        re.sub(r"\Amode \d+\n", "", one[what])
        for one in seen
        for what in one
        if what not in ("status", "stderr")
    ):
        return "no run said, asked or wrote anything"
    return ""


def report(shadow, judged, took, refused, last, shown):
    """The verdict on a program, with nothing of a person or the host in it. LAST: the runs of
    the last round."""
    rows, leans = judged.differs(), judged.leans()
    empty = "" if rows or leans else nothing_in(last)
    # A program whose write has nowhere to go says so in its own words, which differ: that is no
    # difference of the port, and a run that ended there showed nothing.
    if any(REFUSED_WRITE in text for one in last for text in one.values()):
        verdict, empty = (
            "write refused",
            "the box refused a write: the tool does not know a file it writes (WRITTEN)",
        )
    elif rows or leans:
        verdict = "differs"
    else:
        verdict = "nothing compared" if empty else "moved" if judged.undecided() else "same"
    side = {"-": "python", "+": "rust", "|": "python | rust | python"}
    said = {
        "program": shadow.module,
        "verdict": verdict,
        "why": empty,
        "rounds": judged.rounds,
        "seconds": {side: round(min(times), 2) for side, times in took.items()},
        "compared": {shown(what): text.count("\n") + bool(text) for what, text in last[1].items()},
        "differences": [{"in": shown(what), "only": side[sign], "line": shown(line)[:400]} for what, sign, line in rows[:60]],
        "more": max(0, len(rows) - 60),
        "leans": [{"in": shown(what), "series": shown(name), "above": above, "below": below} for what, name, above, below in leans],
        "figures": judged.figures() if judged.moving else {},
        "refused": sorted({shown(line)[:200] for line in refused}),
        "not settled": shadow.way.never,
    }  # fmt: skip
    return {key: value for key, value in said.items() if value or key == "differences"}


def compared(shadow, private, most):
    """The report on one program of this host, after at most MOST rounds."""
    reads, config = READS.get(shadow.module, ()), shadow.config if isinstance(shadow.config, dict) else {}
    asks, answers, stand_ins = (private / name for name in ("asks", "answers", "stand-ins"))
    for path in (asks, answers, stand_ins):
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir()
    os.chown(asks, ACCOUNT, ACCOUNT)
    for path in names_of(reads, config):
        one = stand_ins / os.path.basename(path)
        one.write_text(
            STAND_IN.format(asks=str(asks), answers=str(answers), patience=(COMMAND_LIMIT + 5) * 100)
        )
        one.chmod(0o755)
    judged, took, refused, seen = Judged(), {"python": [], "rust": []}, [], []
    for number in range(most):
        commands, seen = Commands(asks, answers, reads, named_by(config)), []
        try:
            for side in ("python", "rust", "python"):
                result, seconds = shadow.run(side, commands, asks, f"{number}-{len(seen)}")
                seen.append(result)
                took[side].append(seconds)
        finally:
            commands.stop()
        refused += commands.refused
        none = [one["stderr"].strip() for one in seen if "shadow-box: no box here" in one["stderr"]]
        if none:
            refuse(none[0])
        judged.add(*seen)
        if not judged.open():
            break
    return report(shadow, judged, took, refused, seen, Shown(shadow.library))


def in_a_session(cgroup="/proc/self/cgroup"):
    """Whether this runs in a person's slice: what it reads and uses is then counted as theirs, by
    the very programs it compares, and it moves their figures."""
    with open(cgroup) as f:
        return any("/user.slice" in line for line in f)


def somebody(number):
    """Whether an account has NUMBER: asked for by it too, as a directory lists none of its own."""
    try:
        pwd.getpwuid(number)
    except KeyError:
        return any(one.pw_uid == number for one in pwd.getpwall())
    return True


def versions(binary, library):
    """What the two sides are: the live package's release (its directory's name, the content's),
    the binary's commit, and the release that was judged against."""
    live = Path(os.path.realpath(Path(library, "cluster_tools"))).parent
    done = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, errors="replace", timeout=COMMAND_LIMIT
    )
    said = (
        dict(line.split(" ", 1) for line in done.stdout.splitlines() if " " in line)
        if done.returncode == 0
        else {}
    )
    return {
        "python": live.name if live.parent.name == "releases" else "unknown",
        "rust": said.get("commit", "unknown"),
        "judged against": said.get("python", "unknown"),
    }


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def judged_files(binary):
    """{program: {file of the package it can load: its content's digest}} as each was judged, from what
    rust/tools/release_build.py writes beside the binary; None where nothing of this binary is there."""
    try:
        said = json.loads(Path(f"{binary}.json").read_text())
    except (OSError, ValueError):
        return None
    return said["files"] if said.get("sha256") == digest(binary) else None


def comparable(sides, module="", files=None, library=""):
    """Why the two SIDES (versions()) are no comparison of the program MODULE, or "": a difference
    between two versions of the Python would be read as one of the port. FILES: judged_files(), by which
    the live Python has to be the judged one in the files that MODULE can load, whatever else moved;
    without them the whole release has to be."""
    if "unknown" in sides.values():
        return "a side does not say what it is"
    if files is None:
        same = sides["python"] == sides["judged against"]
        return "" if same else "the binary was judged against another Python than the live one"
    if module not in files:
        return "it is not judged with the Python and the Rust of this binary's commit"
    here = Path(library, "cluster_tools")
    other = [name for name, said in files[module].items() if not (here / name).is_file() or digest(here / name) != said]  # fmt: skip
    return f"its Python here is not the judged one: {', '.join(sorted(other))}" if other else ""


def run(args):
    if os.getuid() != 0:
        refuse("run by root: it reads what only root may, and gives that up before a program starts")
    if in_a_session():
        again = shlex.join([sys.executable, "-I", "-B", os.path.abspath(sys.argv[0]), *sys.argv[1:]])
        refuse("not from a session, whose slice its own work would count for. As a unit: "
               f"systemd-run --pipe --wait --collect --quiet -- {again}")  # fmt: skip
    if somebody(ACCOUNT):
        refuse(f"the account number {ACCOUNT} is somebody's here")
    private = Path(tempfile.mkdtemp(prefix="shadow-", dir=PLACE))
    worst = 0
    try:
        for said in reports(Path(args.binary).resolve(), args.programs, args.rounds, private, args.forget):
            worst = max(worst, said["verdict"] in ("differs", "nothing compared", "write refused") or "versions" in said and said["verdict"] == "not run")  # fmt: skip
            print(json.dumps(said, ensure_ascii=False), flush=True)
    finally:
        if args.keep:
            print(
                f"shadow: the outputs, with every name in them, are in {private}: root's alone, in memory",
                file=sys.stderr,
            )
        else:
            shutil.rmtree(private, ignore_errors=True)
    return worst


def reports(binary, programs, rounds, private, forget=False):
    """The report on each of PROGRAMS (every one there is a way for), a unit of this host at a time."""
    has, units, files = programs_of(binary), live_units(), judged_files(binary)
    os.umask(0o077)
    (private / "passwd").write_text(accounts_seen(), errors="surrogateescape")

    def none(module, why, **more):
        return {"program": module, "verdict": "not run", "why": why, **more}

    for module in programs or sorted(set(units) & set(WAYS) & set(has)):
        if module not in WAYS or module not in has:
            yield none(module, INSTEAD.get(module, "not known here"))
            continue
        if module not in units:
            yield none(module, "no unit of this host runs it")
        for unit, command, words in units.get(module, ()):
            try:
                shadow = Shadow(module, unit, command, words, binary, private, forget)
            except LookupError as e:
                yield none(module, Shown(launched(command)[2])(str(e)))
                continue
            sides = versions(binary, shadow.library)
            why = comparable(sides, module, files, shadow.library)
            if why:
                yield none(module, why, versions=sides)
            else:
                yield {**compared(shadow, private, rounds), "versions": sides}


def programs_of(binary):
    said = subprocess.run(
        [str(binary), "--list"],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=COMMAND_LIMIT,
        check=True,
    )
    return said.stdout.split()


def plan(args):
    has, units, files = programs_of(args.binary), live_units(), judged_files(args.binary)
    libraries = {module: launched(found[0][1])[2] for module, found in units.items() if found}
    for library in sorted(set(libraries.values())):
        sides = versions(args.binary, library)
        print(", ".join(f"{side}: {name}" for side, name in sides.items()) + ".")
    for module in has:
        if module in INSTEAD:
            print(f"{module}: not run. {INSTEAD[module]}")
        elif module not in WAYS:
            print(f"{module}: not known to this tool")
        else:
            here = ", ".join(unit for unit, *_ in units.get(module, ())) or "no unit of this host"
            never = f" Not settled: {WAYS[module].never}." if WAYS[module].never else ""
            library = libraries.get(module)
            why = comparable(versions(args.binary, library), module, files, library) if library else ""
            print(
                f"{module}: {here}. Settles {WAYS[module].settles}.{never}"
                + (f" No comparison: {why}." if why else "")
            )
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("programs", nargs="*")
    parser.add_argument("--binary", required=True, help="the Rust binary")
    parser.add_argument(
        "--rounds",
        type=int,
        default=12,
        help="at most so many of Python, Rust, Python (12): it ends as soon as nothing is open",
    )
    parser.add_argument("--forget", action="store_true", help="without what each remembers of its last run")
    parser.add_argument("--keep", action="store_true", help="leave the outputs in a directory of root's")
    args = parser.parse_intermixed_args(argv)  # the programs before or after the options
    return {"plan": plan, "run": run}[args.action](args)


if __name__ == "__main__":
    sys.exit(main())
