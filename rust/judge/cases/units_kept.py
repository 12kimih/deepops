"""units_kept: a snapshot taken and judged on hosts whose units came back, or did not."""

import json
import random

from hosts import Host
from judge import NOW, Case

NAME = "units_kept"
FILE = "/run/state/units.json"
# fmt: off
TREE = "default.target\n  docker.service\n● nvidia-persistenced.service\n  slurmd.service\n  ssh.socket\n  system.slice\n  fwupd.service\n  home.mount\n  gone.service\n"
KEYS = ("Id", "Names", "LoadState", "ActiveState", "UnitFileState", "Job", "InvocationID", "TriggeredBy", "BusName", "Slice", "Transient", "FragmentPath", "SourcePath", "PartOf", "Type", "ConditionResult")


def unit(name, **more):
    fields = {"Id": name, "Names": name, "LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled", "InvocationID": "aa", "Slice": "system.slice",
              "FragmentPath": f"/usr/lib/systemd/system/{name}", **more}
    return "".join(f"{k}={fields[k]}\n" for k in KEYS if fields.get(k) is not None)


def host(units, before=None, boot="boot-2", tree=TREE, script=None):
    """A host with UNITS ({name: what is not as usual}); BEFORE: the snapshot there is."""
    h = Host()
    h.put("proc/sys/kernel/random/boot_id", f"{boot}\n")
    h.put("etc/tree", tree)
    h.put("etc/shown", "\n".join(unit(name, **more) for name, more in units.items()))
    h.put("etc/listed", "".join(f"{name} loaded active running A thing\n" for name, more in units.items() if more.get("ActiveState", "active") == "active") + "\n")
    # The units a unit names that trigger it are asked for by themselves.
    h.put("etc/triggers", "\n".join(unit(name, **more) for name, more in units.items() if name.endswith((".socket", ".timer"))))
    h.program("systemctl", script or 'case "$*" in *list-dep*) cat /etc/tree;; *list-units*) cat /etc/listed;; *) case "${*##*-- }" in *" "*|*.service) cat /etc/shown;; *) cat /etc/triggers;; esac;; esac\n')
    for n, name in enumerate(("org.freedesktop.fwupd.service", "org.x.conf", ".service")):
        h.put(f"dbus/{'system-services' if n < 3 else 'x'}/{name}", "")
    h.spec["mounts"]["/usr/share/dbus-1"] = "dbus"
    if before is not None:
        h.put("run/state/units.json", before)
    return h


def asked(h, conditions, holds=(), manager=None):
    """H with a system manager that gives CONDITIONS of every unit it is asked for by its path, and
    a systemd-analyze by which HOLDS hold; MANAGER: what busctl does instead."""
    h.put("etc/conditions", json.dumps({"type": "a(sbbsi)", "data": conditions}) + "\n")
    h.put("etc/holds", "".join(f"{x}\n" for x in holds))
    h.program("busctl", manager or 'case "$*" in *get-property*/docker_2eservice*Conditions*) cat /etc/conditions;; *) exit 1;; esac\n')
    h.program("systemd-analyze", 'grep -qxF -- "$2" /etc/holds\n')
    return h


def was(boot="boot-1", taken=NOW - 5000, **units):
    names = {name.replace("__", ".").replace("_", "-"): more for name, more in units.items()}
    return {"boot_id": boot, "taken": taken, "units": {n: {"enabled": "enabled", "invocation": "zz", "boot": True, **m} for n, m in names.items()}}


ALL = {"docker.service": {}, "nvidia-persistenced.service": {}, "slurmd.service": {}, "ssh.socket": {}, "fwupd.service": {}, "ssh.service": {}, "home.mount": {}}
BEFORE = was(docker__service={}, slurmd__service={}, ssh__socket={}, fwupd__service={}, ssh__service={"boot": False}, home__mount={})
STATES = [{}, {"ActiveState": "inactive"}, {"ActiveState": "failed"}, {"ActiveState": "activating"}, {"ActiveState": "deactivating"}, {"ActiveState": "reloading"},
          {"ActiveState": "inactive", "Job": "412"}, {"ActiveState": "inactive", "Job": "0"}, {"ActiveState": "failed", "Job": "5"}, {"LoadState": "not-found", "ActiveState": "inactive"},
          {"LoadState": "masked", "ActiveState": "inactive"}, {"LoadState": "masked"}, {"UnitFileState": "disabled"}, {"UnitFileState": "static"}, {"ActiveState": "inactive", "UnitFileState": "disabled"},
          {"ActiveState": "inactive", "TriggeredBy": "ssh.socket"}, {"ActiveState": "inactive", "TriggeredBy": "none.timer other.socket"}, {"ActiveState": "failed", "TriggeredBy": "ssh.socket"},
          {"ActiveState": "inactive", "BusName": "org.freedesktop.fwupd"}, {"ActiveState": "inactive", "BusName": "org.x"}, {"ActiveState": None}, {"LoadState": None}]


IDLE = {"ActiveState": "inactive", "Type": "oneshot", "ConditionResult": "no", "UnitFileState": "static"}
UPDATE, VAR, FIRST = (["ConditionNeedsUpdate", True, False, "/etc"], ["ConditionNeedsUpdate", True, False, "/var"], ["ConditionFirstBoot", False, False, "yes"])
ID, WRITE, DEVICE = (["ConditionPathIsMountPoint", False, False, "/etc/machine-id"], ["ConditionPathIsReadWrite", False, False, "/etc"], ["ConditionPathExists", False, False, "/dev/x%y"])
CACHE = ["ConditionFileNotEmpty", True, True, "/etc/ld.so.cache"]
# What a unit's conditions are, each with the result the manager still has of it.
GIVEN = {
    "none": [], "an update alone": [["ConditionNeedsUpdate", False, False, "/var", 0]], "two updates": [[*UPDATE, 0], [*VAR, 0]], "two updates it knows of": [[*UPDATE, -1], [*VAR, -1]],
    "an update of the two": [[*UPDATE, -1], [*VAR, 1]], "a cache or an update": [[*CACHE, 0], [*UPDATE, 0]], "a cache or an update it knows of": [[*CACHE, 1], [*UPDATE, -1]], "a first boot": [[*FIRST, 0]],
    "the machine's id": [[*ID, 0], [*WRITE, 0]], "another mount": [["ConditionPathIsMountPoint", False, False, "/data", -1]], "no mount": [["ConditionPathIsMountPoint", False, True, "/etc/machine-id", -1]],
    "a device": [[*DEVICE, 0]], "a device it knows of": [[*DEVICE, -1]], "a device and an update": [["ConditionNeedsUpdate", False, False, "/etc", 0], [*DEVICE, 0]],
    "a device and one of two updates": [[*DEVICE, -1], [*UPDATE, 1], [*VAR, 0]], "where nothing was updated": [["ConditionNeedsUpdate", False, True, "/etc", -1]], "a device or an update": [["ConditionPathExists", True, False, "/dev/x%y", 0], [*UPDATE, 0]], "of an odd form": [["ConditionNeedsUpdate", False], [], [*UPDATE, -1]],
}
HOLDS = [(), ("ConditionPathIsReadWrite=/etc", "ConditionPathExists=/dev/x%%y"), ("ConditionNeedsUpdate=/etc",), ("ConditionFileNotEmpty=!/etc/ld.so.cache",)]


class Cases(list):
    def add(self, name, h, args=("verify", FILE), **more):
        self.append(Case(name, NAME, args, **h.case(**more)))


def cases():
    out = Cases()
    for args in ((), ("verify",), ("bogus", FILE), ("snapshot", "a", "b"), ("-h",), ("--help", "x")):
        out.add(f"called with {' '.join(args) or 'nothing'}", host(ALL), args)
    snapshot = ("snapshot", FILE)
    out.add("a snapshot", host(ALL), snapshot)
    out.add("a snapshot over another", host(ALL, BEFORE), snapshot)
    odd = {**ALL, "run-x.mount": {"FragmentPath": ""}, "home.mount": {"FragmentPath": "", "SourcePath": "/proc/self/mountinfo"}, "srv.mount": {"FragmentPath": "", "SourcePath": "/etc/fstab"},
           "job.scope": {}, "x.service": {"Transient": "yes"}, "user@1.service": {"Slice": "user-1.slice"}, "u.service": {"Slice": "user.slice"}, "a.timer": {"ActiveState": "activating"},
           "b.path": {"LoadState": "error"}, "c.automount": {}, "d.service": {"InvocationID": None, "UnitFileState": None}, "한.service": {}}
    out.add("a snapshot of units of every sort", host(odd), snapshot)
    out.add("a snapshot of nothing", host({}, tree=""), snapshot)
    out.add("a snapshot in no directory", host(ALL), ("snapshot", "/run/a/b/c.json"))
    out.add("a snapshot that cannot be written", host(ALL), ("snapshot", "/usr/x/c.json"))
    for name, script in {"fails": "exit 1", "lists and shows nothing": 'case "$*" in *list-dep*) cat /etc/tree;; esac', "fails to show": 'case "$*" in *show*) exit 4;; *) cat /etc/tree;; esac', "is killed": "kill -9 $$"}.items():
        for args in (snapshot, ("verify", FILE)):
            out.add(f"{args[0]} with a systemctl that {name}", host(ALL, BEFORE, script=script + "\n"), args)
    for args in (snapshot, ("verify", FILE)):
        h = host(ALL, BEFORE)
        del h.files["proc/sys/kernel/random/boot_id"]
        out.add(f"{args[0]} without a boot id", h, args)
    out.add("no snapshot", host(ALL))
    out.add("not rebooted", host({}, BEFORE, boot="boot-1"))
    out.add("every unit is back", host(ALL, BEFORE))
    for name, text in {"no JSON": "nope", "empty": "", "without a boot id": {"units": {}}, "without units": {"boot_id": "x"}, "without its time, in order": {**BEFORE, "taken": None}, "of no unit": {"boot_id": "x", "units": {}, "taken": 1}}.items():
        if name == "without its time, in order":
            text = {k: v for k, v in BEFORE.items() if k != "taken"}
        out.add(f"a snapshot {name}", host(ALL, text))
    out.add("a snapshot without its time, a unit down", host({**ALL, "docker.service": STATES[1]}, {k: v for k, v in BEFORE.items() if k != "taken"}))
    out.add("a snapshot that is a directory", host(ALL), ("verify", "/run"))
    old = {"boot_id": "x", "taken": NOW - 9e5, "units": {"docker.service": {}, "ssh.service": {"enabled": "enabled-runtime"}}}
    out.add("a snapshot without marks", host({**ALL, "ssh.service": {"UnitFileState": "disabled"}}, old))
    for n, state in enumerate(STATES):
        for unit_ in ("docker.service", "ssh.service", "home.mount"):
            out.add(f"{unit_} in state {n}", host({**ALL, unit_: state}, BEFORE), env={"TZ": "America/New_York" if n % 2 else "Asia/Seoul"})
    h = host({**ALL, "docker.service": {"ActiveState": "inactive", "TriggeredBy": "docker.socket"}, "docker.socket": {}}, BEFORE)
    h.put("etc/shown", unit("docker.service", ActiveState="inactive", TriggeredBy="docker.socket"))
    out.add("a trigger that was not among them", h)
    for name, conditions in GIVEN.items():
        for n, holds in enumerate(HOLDS):
            out.add(f"a one-shot whose conditions are {name}, {n}", asked(host({**ALL, "docker.service": IDLE}, BEFORE), conditions, holds))
    for more in ({"UnitFileState": "enabled"}, {"UnitFileState": "enabled-runtime"}, {"UnitFileState": "disabled"}, {"ConditionResult": "yes"}, {"ConditionResult": None}, {"Type": "simple"}, {"Type": None}, {"ActiveState": "failed"},
                 {"LoadState": "masked"}, {"LoadState": "not-found"}, {"Job": "7"}, {"ActiveState": "deactivating"}):
        out.add(f"no occasion, and {more}", asked(host({**ALL, "docker.service": {**IDLE, **more}}, BEFORE), GIVEN["two updates"]))
    out.add("no occasion, and another unit down", asked(host({**ALL, "docker.service": IDLE, "slurmd.service": STATES[1]}, BEFORE), GIVEN["two updates"]))
    for name, manager in {"says nothing": "exit 0", "fails": "cat /etc/conditions; exit 1", "answers no JSON": "echo no", "answers something else": "echo '{\"data\": {}}'", "answers without data": "echo '{}'"}.items():
        out.add(f"no occasion, and a manager that {name}", asked(host({**ALL, "docker.service": IDLE}, BEFORE), GIVEN["two updates"], manager=manager + "\n"))
    out.add("no occasion, and nobody to ask", host({**ALL, "docker.service": IDLE}, BEFORE))
    h = asked(host({**ALL, "docker.service": IDLE}, BEFORE), GIVEN["two updates"])
    h.program("systemd-analyze", "exit 2\n")
    out.add("no occasion, and an analyser of another mind", h)
    for seed in range(30):
        r = random.Random(seed)
        names = r.sample(list(ALL), r.randint(1, 7))
        units = {n: r.choice(STATES) for n in names}
        before = {"boot_id": "b", "taken": NOW - r.randint(0, 10**6), "units": {n: {"enabled": r.choice(("enabled", "static", "")), "invocation": "", "boot": r.random() < 0.8} for n in ALL}}
        out.add(f"made up {seed}", host(units, before))
    return out


BREAKS = [
    ("units_kept", "if record[\"boot_id\"] == boot_id(boot):", "if False:"),
    ("units_kept", "os.replace(path, f\"{path}.verified\")", "pass"),
    ("units_kept", "    if waiting:", "    if False:"),
    ("units_kept", "if stopped or disabled:", "if stopped:"),
    ("units_kept", "\"taken\": int(", "\"taken\": 1 + int("),
    ("unit_guard", "if load == \"not-found\":", "if False:"),
    ("unit_guard", "if load != \"masked\" and active != \"failed\" and on_demand(now, shown, buses):", "if on_demand(now, shown, buses):"),
    ("unit_guard", "active != \"active\" and fields.get(\"Job\", \"\") not in (\"\", \"0\")", "False"),
    ("unit_guard", "not rebooted or was.get(\"boot\", True)", "True"),
    ("unit_guard", "if fields.get(\"Transient\") == \"yes\" or _sessions(fields):", "if _sessions(fields):"),
    ("unit_guard", "if fields.get(\"Transient\") == \"yes\" or _sessions(fields):", "if fields.get(\"Transient\") == \"yes\":"),
    ("unit_guard", "if _unowned_mount(name, fields) and name not in boot:", "if _unowned_mount(name, fields):"),
    ("unit_guard", "return bool(fields.get(\"BusName\")) and fields[\"BusName\"] in buses", "return False"),
    ("unit_guard", "    if triggers:", "    if False:"),
    ("unit_guard", "if name in undue:", "if False:"),
    ("unit_guard", "or now.get(\"ConditionResult\") != \"no\"", ""),
    ("unit_guard", "if now.get(\"Type\") != \"oneshot\" or", "if"),
    ("unit_guard", "        if now.get(\"UnitFileState\") in ENABLED:\n            continue\n", ""),
    ("unit_guard", "any(map(_occasion, enough)) and all(", "all("),
    ("unit_guard", "all(_failed(run, c) for c in enough)", "any(_failed(run, c) for c in enough)"),
    ("unit_guard", "    if result:\n        return result < 0\n", ""),
    ("unit_guard", "return not negated and (", "return ("),
    ("unit_guard", ".replace(\"%\", \"%%\")", ""),
    ("unit_guard", "(kind in OCCASIONS or (kind, argument) == MACHINE_ID)", "kind in OCCASIONS"),
]
# fmt: on
