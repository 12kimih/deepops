"""host_evidence on made-up hosts: what a login node, a GPU node and a controller show, whom
its rules end and whom they spare (login_leftovers, login_load, docker_containers and
forbidden, which it alone runs)."""

import random

from hosts import ACCOUNTS, JOB, SERVICE, WAITING, Host, journal, login, manager
from judge import NOW, Case, unreadable

NAME = "host_evidence"
HOUR, DAY = 3600, 86400
PROM = "run/prom/he.prom"
LABEL = "deepops.unit"
KINDS = ("former", "stopped", "ide", "multiplexer", "idle", "zombie")
MIB = 2**20


def config(h, **more):
    """The config of H with MORE over what every host's has."""
    cfg = {"proc_root": "/proc", "cgroup_root": "/sys/fs/cgroup", "textfile": "/run/prom/he.prom",
           "nvidia_smi": "nvidia-smi", "systemctl": "systemctl", "site_info": "/etc/cluster.json",
           **more}  # fmt: skip
    h.put("etc/he.json", {k: v for k, v in cfg.items() if v is not None})
    if "etc/cluster.json" not in h.files:
        h.put("etc/cluster.json", {"service_uids": []})
    h.spec["programs"].setdefault("systemctl", "")
    return h


def leftovers(mode="report", **more):
    modes = mode if isinstance(mode, dict) else {k: mode for k in KINDS}
    return {
        "modes": {**{k: "report" for k in KINDS}, **modes},
        "state": "/run/left.json",
        "people_uids": [1000, 60000],
        **more,
    }


def load(mode="report", **more):
    modes = mode if isinstance(mode, dict) else {"polling": mode, "tree-size": mode}
    return {
        "modes": {"polling": "off", "tree-size": "off", **modes},
        "state": "/run/load.json",
        "people_uids": [1000, 60000],
        "filesystems": ["gpfs", "nfs4"],
        **more,
    }


def remembered(
    h,
    keys,
    seen_ago=0,
    busy_ago=0,
    since_ago=0,
    st="S",
    clients=None,
    cpu=0.0,
    at=60,
    uids=(2001,),
    told=None,
):
    """The state a run before this one left (login_leftovers)."""
    h.put("run/left.json", {
        "seen": {str(uid): NOW - seen_ago for uid in uids}, "clients": clients or {}, "told": told or {},
        "procs": {k: {"cpu": cpu, "at": NOW - at, "busy": NOW - busy_ago, "since": NOW - since_ago, "st": st}
                  for k in keys},
    })  # fmt: skip


def sessions(*rows):
    """A loginctl that shows ROWS: (id, uid, state, remote, tty, type)."""
    listed = "".join(f"{i:>7} {uid} user seat0 pts/1\n" for i, uid, *_ in rows)
    shown = "\n".join(f"Id={i}\nUser={uid}\nState={state}\nRemote={remote}\nTTY={tty}\nType={kind}\n"
                      for i, uid, state, remote, tty, kind in rows)  # fmt: skip
    return (
        f"case \"$1\" in list-sessions) cat <<'E'\n{listed}E\n;; show-session) cat <<'E'\n{shown}E\n;; esac\n"
    )


HERE = ("3", 2001, "active", "yes", "pts/1", "tty")


class Cases(list):
    def add(self, name, h, args=("/etc/he.json",), **more):
        self.append(Case(name, NAME, args, **h.case(**more)))


def cases():
    out = Cases()
    configs(out)
    gpus(out)
    outside(out)
    forbidden_ends(out)
    docker(out)
    memory(out)
    units(out)
    boots(out)
    tables(out)
    servers(out)
    journals(out)
    left_behind(out)
    left_behind_ended(out)
    loads(out)
    made_up(out)
    return out


def configs(out):
    out.add("a plain host", config(Host()))
    for args in ((), ("-h",), ("--x",), ("a", "b"), ("/etc/none.json",), ("/etc",)):
        out.add(f"called with {' '.join(args) or 'nothing'}", config(Host()), args)
    wrong = {
        "no JSON": "{nope", "a list": "[]", "empty": "", "no textfile": {"textfile": None}, "a number for a path": {"textfile": 5},
        "an unknown key": {"nvidia": "x", "abc": 1}, "a retired key": {"exempt_uids": [1]}, "a comment": {"_comment": "x"},
        "a mode without people": {"gpu_outside_mode": "report"}, "a mode with one uid": {"gpu_outside_mode": "report", "people_uids": [1]},
        "a wrong mode": {"gpu_outside_mode": "maybe", "people_uids": [1, 2]}, "a mode true": {"gpu_outside_mode": True, "people_uids": [1, 2]},
        "a mode off": {"gpu_outside_mode": "off", "people_uids": [1, 2]}, "docker short": {"docker": {"socket": "x"}},
        "docker a number": {"docker": {"socket": "x", "label": 1, "mode": "report"}},
        "docker mode": {"docker": {"socket": "x", "label": "l", "mode": "no"}, "people_uids": [1, 2]},
        "docker without people": {"docker": {"socket": "x", "label": "l", "mode": "report"}},
        "docker a list": {"docker": []}, "outside_mode unknown": {"outside_mode": "strange"}, "outside_mode off": {"outside_mode": "off"},
        "leftovers empty": {"login_leftovers": {}, "login_load": {}},
        "leftovers without a state": {"login_leftovers": {"modes": {}, "people_uids": []}},
        "leftovers a kind short": {"login_leftovers": {"modes": {"idle": "report"}, "state": "/run/x", "people_uids": [1, 2]}},
        "leftovers an unknown key": {"login_leftovers": leftovers(zzz=1, aaa=2)},
        "leftovers a wrong mode": {"login_leftovers": leftovers({"idle": "yes"})},
        "leftovers a mode null": {"login_leftovers": leftovers({"idle": None})},
        "leftovers zero hours": {"login_leftovers": leftovers(idle_hours=0)}, "leftovers true hours": {"login_leftovers": leftovers(ide_hours=True)},
        "leftovers hours as text": {"login_leftovers": leftovers(ide_hours="5'\"")}, "leftovers negative": {"login_leftovers": leftovers(cpu_percent=-0.5)},
        "leftovers null": {"login_leftovers": leftovers(cpu_percent=None)}, "leftovers a list": {"login_leftovers": leftovers(cpu_percent=[1, "a", None, {"b": 1.0}])},
        "leftovers modes a list": {"login_leftovers": {**leftovers(), "modes": []}},
        "load a wrong mode": {"login_load": load({"polling": "x"})}, "load an unknown key": {"login_load": load(b=1)},
        "load retired": {"login_load": load("off", polling_per_minute=3)}, "load no filesystems": {"login_load": {**load(), "filesystems": None}},
        "load zero": {"login_load": load("off", size_seconds=0)}, "load modes short": {"login_load": {**load(), "modes": {"polling": "off"}}},
    }  # fmt: skip
    for name, change in wrong.items():
        h = config(Host(), **(change if isinstance(change, dict) else {}))
        if isinstance(change, str):
            h.put("etc/he.json", change)
        out.add(f"config: {name}", h)
    h = config(Host(), textfile="/proc/none/he.prom")
    out.add("a textfile that cannot be written", h)
    for place in ("/tmp", "/home", "/usr/share/x"):
        h = config(Host(), textfile=f"{place}/he.prom")
        out.add(f"a textfile in {place}, which is no place of the run", h)
    h = config(Host(), textfile="/run/new/deep/he.prom")
    out.add("a textfile whose directory is to be made", h)
    h = config(Host())
    h.put(
        PROM, 'nonsense\nhost_evidence_x{a="b"} 1\nrule_ended_timestamp_seconds{rule="gpu-outside-job"} x y\n'
    )
    out.add("a last textfile of nonsense", h)
    for name, rule in {"none": None, "no JSON": "{", "a list": "[]", "no uid_min": {"uid_max": 1, "exempt": []},
                       "a text": {"uid_min": "1", "uid_max": 2, "exempt": []}, "null exempt": {"uid_min": 1, "uid_max": 2, "exempt": None},
                       "exempt an object": {"uid_min": 1, "uid_max": 2, "exempt": {}}, "right": {"uid_min": 1000, "uid_max": 60000, "exempt": []},
                       "a number": "5", "empty": ""}.items():  # fmt: skip
        h = config(Host(), jobs_only="/etc/jobs-only.json")
        if rule is not None:
            h.put("etc/jobs-only.json", rule)
        out.add(f"jobs-only rule: {name}", h)
    h = config(Host())
    h.put("etc/deepops/jobs-only.json", {"uid_min": 1000, "uid_max": 60000, "exempt": ["user2"]})
    h.put("etc/subuid", "user3:200000:65536\n")
    h.process(900, uid=2001, comm="python")
    h.process(901, uid=2002, comm="python")
    h.process(902, uid=200005, comm="podman")
    out.add("the roles' own paths", h)


SMI = """case "$*" in
  *--query-gpu=uuid,index*) printf 'GPU-aaa, 0\\nGPU-bbb, 1\\nGPU-ccc, x\\nbroken\\n' ;;
  *--query-gpu=index,pci.bus_id,name*) printf '0, 00000000:3D:00.0, NVIDIA A40\\n1, 00000000:41:00.0, Tesla V100-SXM2-32GB\\n2\\nx, 1, y\\n' ;;
  *--query-compute-apps=*) cat /etc/apps ;;
esac
"""


def cards(h, *rows, smi=SMI):
    """Two cards the driver numbered out of order, and nvidia-smi's ROWS of processes."""
    for place, uuid, minor in (("0000:3d:00.0", "GPU-aaa", 1), ("0000:41:00.0", "GPU-bbb", 0)):
        h.put(f"proc/driver/nvidia/gpus/{place}/information",
              f"Model: \t\t NVIDIA X\nIRQ:   \t\t 90\nGPU UUID: \t {uuid}\nBus Location: \t {place}\nDevice Minor: \t {minor}\n")  # fmt: skip
    h.put("etc/apps", "".join(f"{row}\n" for row in rows))
    h.program("nvidia-smi", smi)
    return h


def crowd(h):
    """Processes of every sort, only told of in /proc; nvidia-smi's rows of them."""
    h.process(900, uid=2001, comm="python")
    h.process(901, uid=2001, comm="python", age=600)
    h.process(902, uid=2001, comm="torchrun", cgroup=JOB)
    h.process(903, uid=0, comm="dcgmi", cgroup=SERVICE)
    h.process(904, uid=2002, comm="a b)\n(c", age=59)
    h.process(905, uid=22078, comm="slurmd", cgroup=SERVICE)
    h.process(906, uid=200005, comm="학습", cgroup=login(2003))
    h.process(907, uid=300000, comm="x", cgroup=WAITING)
    h.process(908, uid=65534, comm='q"\\', cgroup="nonsense")
    h.process(909, uid=5555, comm="a\rb")
    h.put("etc/subuid", "user3:200000:65536\n# x\nbad\n2002:265536:65536\nuser1:x:1\n4242:300000:10\n:1:2\n")
    h.put("etc/cluster.json", {"service_uids": [22078, "77"]})
    return ["GPU-aaa, 900, 1024", "GPU-aaa, 901, 512", "GPU-bbb, 900, 10", "GPU-bbb, 902, 2048", "GPU-bbb, 903, [N/A]",
            "GPU-bbb, 904, 1", "GPU-aaa, 905, 2", "GPU-aaa, 906, 3", "GPU-aaa, 907, 4", "GPU-aaa, 908, 5", "GPU-aaa, 909, 6",
            "GPU-bbb, 999, 7", "GPU-zzz, 900, 1", "", "GPU-aaa", "GPU-aaa, x, 1"]  # fmt: skip


GRES = """# the cluster's
AutoDetect=nvml
NodeName=n[1,5] Name=gpu Type=v100 Count=1
NodeName=n1 Name=gpu Type=v100-sxm2 Count=1
NodeName=n1 name=gpu TYPE=a40 FILE=/dev/nvidia1
NodeName=n1 Name=shard Count=4
NodeName=n2 Name=gpu Type=a40 Count=2
NodeName=n4 AutoDetect=off
NodeName=n4 Name=gpu Type=a40 Count=2
NodeName=n6 Name=gpu Type=all File=/dev/nvidia[0-3]
"""


def gpus(out):
    for mode in (None, "report", "off"):
        h = Host()
        config(cards(h, *crowd(h)), gpu_outside_mode=mode, people_uids=[1000, 60000] if mode else None)
        out.add(f"GPU processes, mode {mode}", h)
    h = Host()
    config(cards(h, *crowd(h)), gpu_outside_mode="report", people_uids=[2002, 2002], subuid="/etc/none")
    out.add("GPU processes, one person and no subordinate IDs", h)
    h = Host()
    h.put("etc/apps", "")
    h.program("nvidia-smi", SMI)
    out.add("nvidia-smi without a card", config(h))
    h.put("proc/driver/nvidia/gpus/x", "")  # the directory, with something in it
    out.add("nvidia-smi and what is no card", config(h))
    for name, smi in {"fails": "echo 'no devices' >&2; exit 9", "says nothing": "", "says odd bytes": "printf 'GPU-aaa, 900, 1\\377\\n\\r\\nGPU\\r, 1'",
                      "is killed": "kill -9 $$"}.items():  # fmt: skip
        h = Host()
        crowd(h)
        out.add(
            f"nvidia-smi {name}",
            config(cards(h, smi=smi + "\n"), gres={"conf_dir": "/etc/slurm", "node": "n1"}),
        )
    h = Host()
    crowd(h)
    config(cards(h, "GPU-aaa, 900, 1", smi="sleep 40\n"), nvidia_smi="/etc/nvidia-smi")
    out.add("nvidia-smi at a path that is not there", h)
    h = Host()
    crowd(h)
    cards(h, "GPU-aaa, 900, 1", smi="sleep 40\n")
    h.put("etc/gres.conf", GRES)
    config(h, gres={"conf_dir": "/etc", "node": "n1"})
    out.add(
        "nvidia-smi that hangs costs the budget",
        h,
        masks=(
            (
                r"timed out after \d+\.\d+ seconds",
                "timed out after SOME seconds",
                "what is left of the budget is a measured time",
            ),
        ),
    )
    for node in ("n1", "n2", "n3", "n4", "n5", "n6"):
        h = cards(Host())
        h.put("etc/slurm/slurm.conf", "ClusterName=c\n")
        h.put("etc/slurm/gres.conf", GRES)
        out.add(f"card types on {node}", config(h, gres={"conf_dir": "/etc/slurm", "node": node}))
    h = cards(Host())
    h.put("run/slurm/conf/slurm.conf", "ClusterName=c\n")
    h.put("run/slurm/conf/gres.conf", "Name=gpu Type=a40 File=/dev/nvidia0,/dev/nvidia1\n")
    out.add("card types of a configless node", config(h, gres={"conf_dir": "/etc/slurm", "node": "n1"}))
    h = cards(Host())
    h.put("etc/other/gres.conf", "AutoDetect=NVML\nName=gpu Type=A40\nName=gpu Type=V100\nName=gpu Type=\n")
    out.add("card types by SLURM_CONF", config(h, gres={"conf_dir": "/etc/slurm", "node": "n1"}), env={"SLURM_CONF": "/etc/other/slurm.conf"})  # fmt: skip
    h = cards(Host())
    out.add("card types without a gres.conf", config(h, gres={"conf_dir": "/etc/slurm", "node": "n1"}))
    # When a part last answered is kept while it does not.
    for name, last in {"kept": f"{NOW - 700}", "a fraction": f"{NOW - 700}.75"}.items():
        h = cards(Host(), smi="exit 2\n")
        h.program("systemctl", "exit 1\n")
        h.put(PROM, f'host_evidence_part_last_success_timestamp_seconds{{part="nvidia-smi"}} {last}\n')
        out.add(f"the time of a part that fails: {name}", config(h))


RULE = {"uid_min": 1000, "uid_max": 60000, "exempt": ["admin1"]}


def outside(out):
    """A jobs-only host, on report."""
    h = Host()
    crowd(h)
    h.process(910, uid=2004, comm="top")
    h.process(911, uid=2001, comm="python", cgroup="0::/user.slice/user-2001.slice\n1:name=x:/y")
    h.process(912, uid=2001, comm="python", cgroup="0::/system.slice/node1_slurmstepd.scope/job_9/step_0")
    h.process(913, uid=2001, comm="python", cgroup="5:cpuset:/slurm/uid_2001/job_3/step_1\n0::/")
    h.process(914, uid=2001, comm="python", cgroup="0:no")
    h.put("etc/deepops/jobs-only.json", RULE)
    for mode in (None, "report", "off", "maybe"):
        config(h, outside_mode=mode)
        out.add(f"a jobs-only host, mode {mode}", h)
    h = Host()
    h.process(900, uid=2001, comm="ended")
    h.put(PROM, "".join(f'rule_ended_timestamp_seconds{{process="{p}",rule="{r}",user="user1"}} {at}\n' for p, r, at in (
        ("a", "process-outside-job", NOW - 10), ("b", "process-outside-job", NOW - 3600), ("c", "process-outside-job", NOW - 3599),
        ("d", "process-outside-job", NOW + 5), ("e", "gpu-outside-job", f"{NOW - 5}.9"), ("f", "login-limits", NOW - 1), ("g", "other", NOW),
        ("한", "process-outside-job", NOW - 1), ('q\\"\\\\', "process-outside-job", NOW - 1))))  # fmt: skip
    h.put("etc/deepops/jobs-only.json", RULE)
    out.add("ends told for an hour", config(h))
    h.files.pop("etc/deepops/jobs-only.json")
    out.add("ends of a rule that is no more", config(h))


KNOWN = {"service_uids": [22078]}


def forbidden_ends(out):
    """Real processes: whom the rules of GPUs and of a jobs-only host end, and whom they spare."""

    def both(name, build, facts=KNOWN):
        """The host BUILD makes, by the rule of GPUs and by the jobs-only rule, with the site's FACTS."""
        for kind in ("gpu", "outside"):
            h = Host()
            pids = build(h)
            if kind == "gpu":
                cards(
                    h, *(f"GPU-aaa, {pid}, 100" for pid in pids), *(f"GPU-bbb, {pid}, 50" for pid in pids[:1])
                )
                config(h, gpu_outside_mode="enforce", people_uids=[1000, 60000])
            else:
                h.put("etc/deepops/jobs-only.json", RULE)
                config(h, outside_mode="enforce")
            h.put("etc/subuid", "user3:200000:65536\n")
            if facts is None:
                h.files.pop("etc/cluster.json")
            else:
                h.put("etc/cluster.json", facts)
            out.add(f"{kind}: {name}", h)

    for name, facts in {
        "broken": "{", "no object": "[]", "an older role's": {"name": "x-cluster"}, "of no numbers": {"service_uids": [22078, None]}, "missing": None,
    }.items():  # fmt: skip
        both(f"site facts, {name}", lambda h: [h.real(uid=2001, comm="python")], facts=facts)
    both("one that ends at SIGTERM", lambda h: [h.real(uid=2001, comm="python")])
    both("one that ignores SIGTERM", lambda h: [h.real("ignore", uid=2001, comm="python")])
    both("one that ends in its own way", lambda h: [h.real("exit", uid=2001, comm="python")])
    both("one that becomes a zombie", lambda h: [h.real(end="zombie", uid=2001, comm="python")])
    both("one no signal ends", lambda h: [h.real(end="stay", uid=2001, comm="python")])
    both("one whose pid another has at once", lambda h: [
        h.real(end={"stat": f"2 (new) S 1 2 2 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 {int(h.uptime * 100)} 0 0\n"}, uid=2001, comm="python")])  # fmt: skip
    both("one gone before it is looked at", lambda h: [h.process(900, uid=2001) and 900])
    for name, cgroup in {
        "in a job's directory of their own": manager(2001, "app.slice/slurmstepd.scope/job_1"),
        "in a container's tree with a job in it": "0::/system.slice/docker-x.scope/system.slice/slurmstepd.scope/job_1",
        "in a cgroup whose name adds a line": login(2001) + "/a\x0b0::/system.slice/slurmstepd.scope/job_1",
        "in a person's slice as if in a job": "0::/user.slice/user-2001.slice/slurmstepd.scope/job_1",
        "in a slice of the site's own": "0::/jobs.slice/jobs-gpu.slice/slurmstepd.scope/job_12/step_0",
    }.items():
        both(f"one {name}", lambda h, cgroup=cgroup: [h.real(uid=2001, cgroup=cgroup)])
    both(
        "ones whose names pass for root's",
        lambda h: [
            h.real(uid=2001, comm="x\x0bUid:\t0\t0"),
            h.real(uid=2001, comm=b"\xed\x95\x99\xec"),
        ],
    )
    both("one 59 seconds old", lambda h: [h.real(uid=2001, age=59.5), h.real(uid=2001, age=60.5)])
    both("those of nobody's", lambda h: [
        h.real(uid=0, comm="root"), h.real(uid=74, comm="sshd"), h.real(uid=22078, comm="slurmd"), h.real(uid=65534, comm="nobody"),
        h.real(uid=2001, comm="job", cgroup=JOB), h.real(uid=2001, comm="unread", cgroup=""), h.real(uid=300000, comm="unmapped"),
        h.real(uid=200007, comm="subordinate"), h.real(uid=2004, comm="exempt"), h.real(uid=2001, comm="step", cgroup=WAITING),
        h.real(uid=0, comm="setuid", ids=[2002, 0, 0, 0]), h.real(uid=2002, comm="dropped", ids=[0, 2002, 2002, 2002])])  # fmt: skip
    both(
        "twenty at once",
        lambda h: [h.real("die" if n % 3 else "exit", uid=2001 + n % 3, comm=f"p{n}") for n in range(20)],
    )

    def unnamed(h, *lost):
        """The directory names nobody of LOST: the exempt administrator, or a person."""
        h.put(
            "etc/passwd",
            "".join(f"{row}\n" for row in ACCOUNTS.splitlines() if row.split(":")[0] not in lost),
        )
        return [h.real(uid=uid, comm=f"of{uid}") for uid in (2001, 2002, 2004)]

    both("while the directory names not the exempt", lambda h: unnamed(h, "admin1"))
    both("while it names nobody", lambda h: unnamed(h, "admin1", "user1", "user2"))

    def moved(h, path, *texts, **what):
        pid = h.real(uid=2001, **what)
        h.changes(f"proc/{pid}/{path}", *texts)
        return [pid]

    mine, job = login(2001) + "\n", JOB + "\n"
    # What a process is may change between any two looks at it.
    for n in range(1, 5):
        both(f"one in a job from look {n} on", lambda h, n=n: moved(h, "cgroup", *[mine] * n, job))
        both(
            f"another's from look {n} on",
            lambda h, n=n: moved(h, "status", *["Uid:\t2001\t2001\n"] * n, "Uid:\t0\t0\n"),
        )
        both(
            f"an exempt account's from look {n} on",
            lambda h, n=n: moved(h, "status", *["Uid:\t2001\t2001\n"] * n, "Uid:\t2004\t2004\n"),
        )
    # The ends are carried out before they are said: once each, and published, though nobody
    # reads what is said (judge.py's `unread`).
    for name in ("outside", "gpu"):
        h = Host()
        pids = [h.real(uid=2001, comm="python"), h.real("ignore", uid=2002, comm="sh")]
        if name == "gpu":
            cards(h, *(f"GPU-aaa, {pid}, 100" for pid in pids))
            config(h, gpu_outside_mode="enforce", people_uids=[1000, 60000])
        else:
            h.put("etc/deepops/jobs-only.json", RULE)
            config(h, outside_mode="enforce")
        out.add(f"{name}: two that end, said to nobody", h, unread=True)
    old, new = (
        "2 (python) S 1 2 2 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 %d 0 0\n" % at for at in (49000000, 49999999)
    )
    for n in range(1, 4):
        both(f"another process from look {n} on", lambda h, n=n: moved(h, "stat", *[old] * n, new))
    both("a stat of no fields", lambda h: moved(h, "stat", ""))
    # A process on two cards is one process, ended once.
    h = Host()
    pid, stays = h.real(uid=2001, comm="python"), h.real(uid=2001, comm="python", cgroup=JOB)
    cards(h, f"GPU-aaa, {pid}, 1", f"GPU-bbb, {pid}, 2", f"GPU-aaa, {stays}, 4", f"GPU-aaa, {pid}, 8")
    h.put(
        PROM,
        f'rule_ended_timestamp_seconds{{device="nvidia0",process="python",rule="gpu-outside-job",user="user1"}} {NOW - 60}\n',
    )
    out.add("gpu: one on two cards", config(h, gpu_outside_mode=True, people_uids=[1000, 60000]))
    # The numbers of the config are the people of the GPU rule.
    h = Host()
    a, b = h.real(uid=2001), h.real(uid=2002)
    cards(h, f"GPU-aaa, {a}, 1", f"GPU-aaa, {b}, 1")
    out.add("gpu: people from 2002 to 2002", config(h, gpu_outside_mode="enforce", people_uids=[2002, 2002]))


def container(id_, state="running", ago=300, labels=None, mounts=(), names=None, kind="bind"):
    return {"Id": id_ * 64, "Names": [f"/{names or 'c' + id_}"], "State": state, "Created": NOW - ago, "Labels": labels,
            "Mounts": [{"Type": kind, "Source": m} for m in mounts]}  # fmt: skip


def docker(out):
    rows = [
        container("a", mounts=["/home/user1/work"], names="web"),
        container("b", ago=10, mounts=["/home/user1/work"]),
        container("c", labels={LABEL: "x"}, mounts=["/home/user1"]),
        container("d", mounts=[]),
        container("e", state="exited", mounts=["/home/user1/x"]),
        container("f", mounts=["/home/user1/a", "/home/user2/b"]),
        container("0", mounts=["/home/user10/a", "/etc/localtime"], labels={}),
        container("1", mounts=["/home/user2/../user2/x/", "/data"], names="두번째"),
        container("2", mounts=["/home/slurm/x"]),
        container("3", mounts=["/run/homes/user3"], state="paused"),
        container("4", mounts=["/home/user1/v"], kind="volume"),
        container("5", mounts=["/home/user1", "/"], ago=60),
        container("6", mounts=["/home/user1", "relative", ""], ago=61),
        {"Id": "7" * 64, "State": "running"},
        {"Id": "8" * 64, "State": "running", "Created": NOW - 100, "Mounts": [{"Type": "bind", "Source": "/home/admin1"}, {}], "Names": []},
    ]  # fmt: skip
    listing = {"asked": "GET /containers/json?all=1", "body": rows}
    done = [listing, {"asked": "POST", "status": 204}, {"asked": "DELETE", "status": 204}]

    def add(name, answers, mode="enforce", fill=lambda h: None, **more):
        """FILL(h) puts in the host what else there is: a case holds what stood there as it was made."""
        h = Host()
        h.put("etc/cluster.json", {"service_uids": [22078]})
        if answers is not None:
            h.spec["sockets"]["run/docker.sock"] = answers
        fill(h)
        config(
            h,
            docker={"socket": "/run/docker.sock", "label": LABEL, "mode": mode},
            people_uids=[1000, 60000],
            **more,
        )
        out.add(f"docker: {name}", h)

    for mode in ("enforce", "report", "off", True):
        add(f"mode {mode}", done, mode)
    add("no dockerd", None)
    before = f'rule_ended_timestamp_seconds{{process="old",rule="container-outside-slurm",user="user2"}} {NOW - 60}\n'
    add("the person's end of before", done, fill=lambda h: h.put(PROM, before))
    add("a file for a socket", None, fill=lambda h: h.put("run/docker.sock", ""))
    for name, answer in {
        "status 500": {"status": 500, "body": "down"}, "no JSON": {"body": "nope"}, "null": {"body": "null"}, "nothing listed": {"body": "[]"},
        "hangs": {"hang": True}, "closes": {"raw": ""}, "no HTTP": {"raw": "hello\r\n\r\n"}, "short": {"raw": "HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n[]"},
        "no length": {"raw": "HTTP/1.1 200 OK\r\n\r\n[]"}, "HTTP/1.0": {"raw": "HTTP/1.0 200 OK\r\nX: y\r\n\r\n[]"},
        "chunks": {"raw": "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\n[\r\n1;x=y\r\n]\r\n0\r\n\r\n"},
        "a chunk cut": {"raw": "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n[]"},
        "a chunk of no number": {"raw": "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n[]"},
        "a status of no number": {"raw": "HTTP/1.1 abc OK\r\n\r\n[]"}, "a status of 99": {"raw": "HTTP/1.1 99 OK\r\n\r\n[]"},
        "an empty line": {"raw": "\r\n\r\n[]"}, "100 first": {"raw": "HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]"},
        "a length of no number": {"raw": "HTTP/1.1 200 OK\r\nContent-Length: x\r\n\r\n[]"}, "no reason": {"raw": "HTTP/1.1 200\r\nContent-Length: 2\r\n\r\n[]"},
        "Korean": {"body": [container("a", mounts=["/home/user1/학습"], names="학습")]},
    }.items():  # fmt: skip
        add(f"a dockerd that says {name}", [{"asked": "GET", **answer}], "report")
    for name, answers in {
        "stop: already": [{"asked": "POST", "status": 304}, {"asked": "DELETE", "status": 204}],
        "stop: gone": [{"asked": "POST", "status": 404}, {"asked": "DELETE", "status": 404}],
        "stop fails": [{"asked": "POST", "status": 500}], "removal fails": [{"asked": "POST", "status": 204}, {"asked": "DELETE", "status": 409}],
        "stop hangs": [{"asked": f"POST /containers/{'a' * 64}", "hang": True}, *done[1:]],
        "stop breaks": [{"asked": f"POST /containers/{'a' * 64}", "raw": "x"}, *done[1:]],
    }.items():  # fmt: skip
        add(name, [listing, *answers])

    # A container that holds a GPU goes by the rule of GPUs; its processes are root's.
    def held(h, shape):
        for pid, comm, container_id in ((900, "python", "a"), (901, "worker", "a"), (902, "owned by two", "f"), (903, "young", "b"), (904, "unknown", "9")):  # fmt: skip
            h.process(pid, uid=0, comm=comm, cgroup="0::" + shape % (container_id * 64))
        h.process(905, uid=2001, comm="plain")
        cards(h, *(f"GPU-aaa, {pid}, 5" for pid in range(900, 906)), "GPU-bbb, 900, 7")

    def one(h):
        h.process(900, uid=0, comm="python", cgroup="0::/docker/" + "a" * 64)
        cards(h, "GPU-aaa, 900, 5")

    for mode in ("enforce", "report"):
        for shape in (
            "/system.slice/docker-%s.scope",
            "/docker/%s",
            "/docker/%s/init",
            "/x/docker-%s.scopes",
        ):
            add(f"a GPU held in {shape} on {mode}", done, "report", lambda h, shape=shape: held(h, shape), gpu_outside_mode=mode)  # fmt: skip
    for name, answer in {"fails": {"status": 500}, "is null": {"body": "null"}}.items():
        add(
            f"a GPU held and a dockerd that {name}",
            [{"asked": "GET", **answer}],
            "report",
            one,
            gpu_outside_mode="enforce",
        )
    for name, answers in {"stop fails": [{"asked": "POST", "status": 500}],
                          "removal fails": [{"asked": "POST", "status": 204}, {"asked": "DELETE", "status": 409}]}.items():  # fmt: skip
        add(f"a GPU held, {name}", [listing, *answers], "report", one, gpu_outside_mode="enforce")
    h = Host()
    one(h)
    out.add(
        "docker: a GPU held and no docker in the config",
        config(h, gpu_outside_mode="enforce", people_uids=[1000, 60000]),
    )


def group(h, path, anon=None, max_=None, kills=None, **more):
    base = f"sys/fs/cgroup/{path}"
    if anon is not None:
        stat = {"anon": anon, "file": 10**12, "shmem": 7, **more}
        h.put(f"{base}/memory.stat", "".join(f"{k} {v}\n" for k, v in stat.items() if v is not None))
    if max_ is not None:
        h.put(f"{base}/memory.max", f"{max_}\n")
    if kills is not None:
        h.put(f"{base}/memory.events", f"low 0\nhigh 0\nmax 3\noom 1\noom_kill {kills}\n")


def memory(out):
    slurm = "system.slice/slurmstepd.scope"

    def host(
        everyone=None,
        meminfo="MemTotal: 1000000 kB\nMemFree: 1 kB\nMemAvailable: 400000 kB\nHugePages_Total: 5\nbad\n",
    ):
        h = Host()
        h.put("proc/meminfo", meminfo)
        group(
            h,
            "user.slice/user-2001.slice",
            100,
            5000,
            2,
            kernel=50,
            slab_reclaimable=20,
            sock=3,
            hugetlb=2097152,
        )
        group(
            h,
            "user.slice/user-2002.slice",
            100,
            "max",
            1,
            kernel_stack=5,
            pagetables=6,
            slab_unreclaimable=7,
            vmalloc=1,
        )
        group(h, "user.slice/user-9999.slice", 10, 77, 0, kernel=5, slab_reclaimable=20)
        group(h, "user.slice/user-2003.slice", "x", "odd", "x")
        group(h, "user.slice/user-x.slice", 100, 1, 1)
        group(h, "user.slice/user-0.slice", 1, None, 4, shmem=None)
        if everyone is not None:
            h.put("sys/fs/cgroup/user.slice/memory.max", f"{everyone}\n")
        group(h, f"{slurm}/job_7", 1000, kernel=0)
        group(h, f"{slurm}/job_8", 2000)
        group(h, f"{slurm}/system", 4000)
        h.process(900, uid=2001, cgroup=JOB)
        h.process(901, uid=0, cgroup=JOB)
        h.process(902, uid=0, cgroup=JOB)
        h.process(903, uid=2002, cgroup=f"0::/{slurm}/job_8/step_0")
        h.process(904, uid=0, cgroup=f"0::/{slurm}/job_9/step_0")
        return h

    out.add("memory of logins and jobs", config(host()))
    out.add("memory with everyone's limit", config(host(123456)))
    out.add("memory with everyone unlimited", config(host("max")))
    for name, last in {
        "grew": {"user1": 1, "user2": 0, "root": 4}, "did not": {"user1": 2, "user2": 1, "root": 4}, "a new slice": {"root": "4.0"},
    }.items():  # fmt: skip
        for everyone in (None, 5):
            h = host(everyone)
            h.put(PROM, "".join(f'host_evidence_user_oom_kills{{user="{u}"}} {n}\n' for u, n in last.items()))
            out.add(f"kills that {name}, everyone's limit {everyone}", config(h))
    h = host()
    h.put(PROM, "")
    out.add("kills after an empty textfile", config(h))
    for name, text in {"no meminfo": None, "MemTotal alone": "MemTotal: 5 kB\n", "more held than used": "MemTotal: 5 kB\nMemAvailable: 5\n",
                       "bytes": "MemTotal: 10000000\nMemAvailable: 5 kB x\n"}.items():  # fmt: skip
        h = host(meminfo=text or "")
        if text is None:
            h.files.pop("proc/meminfo")
        out.add(f"memory: {name}", config(h))
    h = host()
    h.spec["dirs"].append(f"sys/fs/cgroup/{slurm}/job_10")
    out.add("a job without memory.stat", config(h))
    h = Host()
    h.put("proc/meminfo", "MemTotal: 1000000 kB\nMemAvailable: 400000 kB\n")
    h.spec["dirs"] += [
        f"sys/fs/cgroup/a.slice/a-b.slice/node_{'slurmstepd'}.scope/system",
        "sys/fs/cgroup/x/slurmstepd.scope/job_1",
    ]
    out.add("Slurm's scope in a nested slice, no job", config(h))


STOPPED = "Id LoadState ActiveState Type RemainAfterExit ExecStop ExecStopPost TriggeredBy ActiveEnterTimestampMonotonic InactiveEnterTimestampMonotonic NRestarts"


def unit(
    name,
    state="inactive",
    began=5,
    ended=7205,
    kind="notify",
    remain="no",
    load_="loaded",
    restarts=0,
    by="",
    **more,
):
    fields = {"Id": name, "LoadState": load_, "ActiveState": state, "Type": kind, "RemainAfterExit": remain, "TriggeredBy": by,
              "ActiveEnterTimestampMonotonic": int(began * 10**6), "InactiveEnterTimestampMonotonic": int(ended * 10**6), "NRestarts": restarts,
              **more}  # fmt: skip
    return "".join(f"{k}={v}\n" for k, v in fields.items() if v is not None)


def systemctl(listed="", shown="", tree="", states=""):
    return f"""case "$*" in
  list-units*) cat <<'E'\n{listed}E\n;;
  *ExecMainCode*) cat <<'E'\n{shown}E\n;;
  list-dependencies*) cat <<'E'\n{tree}E\n;;
  *LoadState*) cat <<'E'\n{states}E\n;;
esac
"""


def units(out):
    failed = ("Id=train.service\nResult=exit-code\nExecMainCode=1\nExecMainStatus=203\n\nResult=timeout\nId=home.mount\n\n"
              "Result=signal\nExecMainCode=2\nExecMainStatus=9\nId=killed.service\n\nResult=core-dump\nExecMainCode=3\nExecMainStatus=11\nId=dumped.service\n\n"
              "Id=\nResult=x\n\nResult=x\n\nId=none.service\n\nId=odd@\\x2d한.service\nResult=a=b\nExecMainCode=9\n")  # fmt: skip
    listed = "train.service loaded failed failed A run\n  home.mount loaded failed failed /home\n\nkilled.service x\n"
    states = "\n".join((
        unit("mariadb.service", ended=9 * DAY), unit("nfs-server.service", "active", kind="oneshot", remain="yes"),
        unit("exports.service", kind="oneshot", remain="yes", ExecStop="{ path=/x }"), unit("post.service", kind="oneshot", remain="yes", ExecStopPost="{ path=/x }"),
        unit("wait-online.service", kind="oneshot", remain="yes"), unit("dmesg.service", ended=6), unit("reap.service", kind="oneshot"),
        unit("io.service", by="io.timer"), unit("io.timer", kind=""), unit("never.service", began=0, ended=0), unit("broken.service", "failed"),
        unit("ufw.service", load_="masked"), unit("gone.service", load_="not-found", began=0, ended=0),
        unit("just.service", ended=605), unit("short.service", ended=604.9), unit("odd.service", ActiveEnterTimestampMonotonic="x"),
        unit("lacking.service", InactiveEnterTimestampMonotonic=None), unit("again.service", "active", began=400000.24, restarts=1),
        unit("deployed.service", "active", began=400000.24), unit("waited.service", "active", began=599, restarts=3),
        unit("late.service", "active", began=600.95, restarts=3), unit("getty@tty1.service", "active", began=400000.24, restarts=3),
        unit("serial-getty@ttyS0.service", "active", began=400000.24, restarts=3), unit("console-getty.service", "active", began=400000.24, restarts=3),
        unit("agetty.service", "active", began=400000.24, restarts=3), unit("dead.service", "failed", began=400000.24, restarts=3),
        unit("x.service", "active", began=400000.24, NRestarts="-1"), unit("y.service", "active", began=400000.24, NRestarts=None),
    ))  # fmt: skip
    tree = "default.target\n  mariadb.service\n● ├─nfs-server.service\n  system.slice\n    io.timer\n  -.mount\n  ssh.socket  \n  a b.path\n  mariadb.service\n"
    h = Host()
    h.program("systemctl", systemctl(listed, failed, tree, states))
    still = {"JUDGE_MONOTONIC": str(h.uptime)}  # when a unit began is told by this clock
    out.add("failed, stopped and restarted units", config(h), env=still)
    for name, script in {"fails": "echo no >&2; exit 1", "lists and shows nothing": systemctl(listed, "", tree, ""),
                         "is missing": None}.items():  # fmt: skip
        h = Host()
        config(h, systemctl="no-systemctl" if script is None else "systemctl")
        h.program("systemctl", (script or "") + "\n")
        out.add(f"a systemctl that {name}", h)
    h = Host()
    h.program("systemctl", "case \"$1\" in list-units) echo 'a.service x';; show) sleep 40;; esac\n")
    out.add("a systemctl that hangs once", config(h))


SEL = """ 19c | 11/23/26 | 01:35:14 KST | Unknown #0xfe |  | Asserted
 19d | Pre-Init  |0000000012| Unknown #0xff |  | Asserted
 1a0 | 12/07/26 | 16:39:16 KST | Unknown #0xff |  | Asserted

 1a3 | 12/07/26 | 16:45:29 KST | Power Supply PS1 Status | Presence detected () | Asserted
 1a4 | 12/07/26 | 16:45:29 KST | Power Supply PS2 Status | Presence detected () | Asserted
 1a4 | 12/07/26 | 16:45:29 KST | Power Supply PS2 Status | Presence detected () | Asserted
 1a5 | 12/07/26 | 16:45:29 KST | Power Supply PS3 Status | Presence detected () | Deasserted
 1a6 | 12/06/26 | 16:45:29 KST | A day before | x
 1a7 | 12/06/26 | 16:45:30 | Not a day before | "q\\" | y
 1a8 | 13/45/26 | 16:45:30 KST | No day
 1a9 | 02/29/26 | 24:00:00 KST | No clock
 1aa | short
 1ab |  |  | Nothing
no bar
"""


def lost(h, **more):
    """H, which was back from a crash as it booted, a crash before it too."""
    return journal(h, (NOW - 3 * DAY, True), (NOW - 2 * DAY, False), (NOW - h.uptime, False), **more)


def boots(out):
    day = NOW - 2 * DAY
    ends = {
        "power lost": (True, False), "shut down": (False, True), "shut down once, then lost": (True, True, False), "no earlier boot": (),
    }  # fmt: skip
    for name, clean in ends.items():
        for uptime in (60.5, 86399.5, 86400, 90000.5):
            h = Host(uptime)
            journal(h, *((day + n, one) for n, one in enumerate(clean)), (NOW - uptime, False))
            out.add(f"boot: {name}, up {uptime}", config(h))
    for name, more in {
        "in memory": {"kept": False}, "that fails": {"listed": "echo no >&2; exit 1"}, "that says nothing": {"listed": ":"}, "that is no JSON": {"listed": "echo {"},
        "whose shutdowns fail": {"down": "exit 2"}, "whose shutdowns are no JSON": {"down": "echo x"}, "without a boot": {"listed": "echo '[]'"},
    }.items():  # fmt: skip
        for uptime in (60.5, 90000.5):
            out.add(f"boot: a journal {name}, up {uptime}", config(lost(Host(uptime), **more)))
    for says in (
        "Journal file x is truncated, ignoring file.\n",
        "Journal file x corrupted\nJournal file y corrupted\n",
        "\n",
    ):
        for uptime in (60.5, 90000.5):
            out.add(f"boot: files of the journal left out, {says.split()}, up {uptime}", config(lost(Host(uptime), says=says)))  # fmt: skip
    out.add("boot: files of the journal left out, no earlier boot", config(journal(Host(60.5), (NOW - 60, False), says="x\n")))  # fmt: skip
    for name, record in {
        "one the journal lost": {"x": day + 9, "b0": 5, "y": 5, "z": NOW}, "nothing": {}, "no JSON": "{", "no object": "[1]", "odd values": {"x": "1", "y": None, "z": True, "v": day + 1.5}, "nobody can read": unreadable,
    }.items():  # fmt: skip
        h = journal(Host(60.5), (day, True), (NOW - 60, False))
        h.put("var/lib/deepops/boots.json", record)
        out.add(f"boot: a record of {name}", config(h))
    h = lost(Host(60.5))
    h.put("etc/machine-id", "another\n")
    out.add("boot: another machine's journal", config(h))
    h = Host(60.5)
    h.put("run/id", "m\n")
    h.spec["dirs"].append("run/log/m")
    one = f'[{{"index": 0, "boot_id": "a", "first_entry": {NOW * 10**6}}}]'
    h.program("jctl", f"case \"$*\" in *--list-boots*) echo '{one}';; esac\n")
    out.add(
        "boot: a journal elsewhere", config(h, journalctl="jctl", journal="/run/log", machine_id="/run/id")
    )
    h = lost(Host(60.5))
    out.add("boot: no journalctl", config(h, journalctl="no-journalctl"))
    out.add("boot: the login records of before", config(lost(Host(60.5)), wtmp="/var/log/wtmp"))
    for name, uptime, change in (
        ("while it boots", 179.0, {}), ("the first time", 180.5, {}), ("within the hour", 3590.5, {}), ("after the hour", 3601.0, {}),
        ("without a BMC", 300.5, {"ipmi_device": "/run/none"}), ("without ipmitool", 300.5, {"ipmitool": "no-ipmitool"}),
    ):  # fmt: skip
        h = Host(uptime)
        lost(h)
        h.put("run/ipmi0", "")
        h.program("ipmitool", f"cat <<'E'\n{SEL}E\n")
        out.add(f"the BMC's log {name}", config(h, **{"ipmi_device": "/run/ipmi0", **change}))
    for name, script in {
        "nothing": "",
        "a failure": "exit 1\n",
        "no date": "echo ' 1 | a | b | c'\n",
    }.items():
        h = Host(300.5)
        lost(h)
        h.put("run/ipmi0", "")
        h.program("ipmitool", script)
        out.add(f"the BMC's log says {name}", config(h, ipmi_device="/run/ipmi0"))
    h = Host(900.5)
    lost(h)
    h.put("run/ipmi0", "")
    h.program("ipmitool", "echo asked again >&2\n")
    h.put(PROM, "".join(f'host_evidence_sel_event_info{{event="{e}",place="{n:02}"}} 1\n' for n, e in enumerate(
        ("x Power Supply PS1 Status, Presence detected (), Asserted", "y Power Supply PS1, Status, Presence detected, Asserted", "z Power Supply A, Presence detectedx, Asserted",
         "Power Supply 한 Presence detected, Asserted", "Power Supply B, Presence detected Asserted"), 1)))  # fmt: skip
    out.add("the BMC's log read before", config(h, ipmi_device="/run/ipmi0"))


RULESET = """# roles/x
table inet ingress {}
delete table inet ingress
table arp ingress {}
destroy table arp ingress
table inet ingress {
  chain x { }
}
 table inet indented {
table ip6 bare
table inet other { }
"""


def tables(out):
    def host(held, notes):
        h = Host()
        for name, text in notes.items():
            h.put(f"run/{name}.loaded", text)
        h.put("etc/in.nft", RULESET)
        h.put("etc/nat.nft", "table inet nat {}\ndelete table inet nat\ntable inet nat {\n}\n")
        h.program("nft", held)
        return config(h, nft="nft", run="/run")

    both = {
        "in": f"{'0' * 64}  /etc/in.nft\n",
        "nat": "1  /etc/nat.nft",
        "other": "yes\n",
        "gone": "1  /etc/none.nft\n",
        "text": "1  /etc/passwd\n",
    }
    for name, held in {
        "all": "table inet ingress\\ntable ip6 bare\\ntable inet nat\\ntable ip filter\\n",
        "none": "",
        "some": "table inet ingress\\n",
    }.items():
        out.add(f"tables: {name} held", host(f"printf '{held}'\n", both))
    out.add("tables: nft fails", host("exit 1\n", both))
    out.add("tables: notes nobody may list", host("echo asked\n", both), host=["at\tlist\trun\t1\terrno\t13"])
    out.add("tables: nothing loaded", host("echo asked\n", {"other": "yes"}))


def servers(out):
    def host(conf, **udp):
        h = Host()
        h.put("etc/resolv.conf", conf)
        h.spec["udp"] = udp.pop("udp", {})
        h.spec["addresses"] = ["10.1.2.3/24"]
        return config(h)

    conf = "search x\n# nameserver 9.9.9.9\nnameserver 127.0.0.1\n  nameserver\t10.1.2.3 # x\nnameserver 127.0.0.1\nnameserver\n10.9.9.9\nxnameserver 1.1.1.1\nnameserver 10.77.0.1\n"
    out.add("DNS servers that answer", host(conf, udp={"127.0.0.1:53": ["echo"], "10.1.2.3:53": ["echo"]}))
    out.add("DNS servers with nothing there", host(conf))
    out.add(
        "a DNS server that answers the third time",
        host("nameserver 127.0.0.1\n", udp={"127.0.0.1:53": ["", "0000", "echo"]}),
    )
    out.add("a silent DNS server", host("nameserver 127.0.0.1\n", udp={"127.0.0.1:53": [""]}))
    out.add(
        "DNS servers that are none",
        host(
            "nameserver dns.example\nnameserver ::1\nnameserver 300.1.1.1\nnameserver fe80::1%lo\nnameserver 127.1\n"
        ),
    )


IDLE = "[<0>] kjournald2+0x26d/0x280\n[<0>] kthread+0xf2/0x120\n"
COMMIT = "[<0>] jbd2_journal_commit_transaction+0x7ef/0x1a40\n[<0>] kjournald2+0xab/0x280\n"
ORDERED = (
    "[<0>] folio_wait_bit_common+0x13d/0x350\n[<0>] folio_wait_writeback+0x2c/0x90\n[<0>] io_schedule+0x46/0x80\n"
    + COMMIT
)
LOG = "[<0>] io_schedule+0x46/0x80\n[<0>] __wait_on_buffer+0x33/0x50\n" + COMMIT
HANDLES = "[<0>] jbd2_journal_wait_updates+0x9a/0x100\n" + COMMIT
CHECKPOINT = "[<ffffffff81>] jbd2_log_do_checkpoint+0x1/0x2 [jbd2]\n" + COMMIT
NFSD_JOURNAL = "[<0>] wait_transaction_locked+0x8a/0xd0\n[<0>] jbd2__journal_start+0xfb/0x1e0\n[<0>] nfsd_vfs_write+0x2bd/0x6a0 [nfsd]\n"
BITMAP = "[<0>] __wait_on_buffer+0x2d/0x40\n[<0>] ext4_mb_new_blocks+0xa6a/0x1110\n[<0>] ext4_ext_map_blocks+0x5c8/0x9b0\n"
MOUNTINFO = """29 1 8:4 / / rw,relatime shared:1 - ext4 /dev/sda4 rw,errors=remount-ro
95 29 8:17 / /home rw,relatime shared:42 - ext4 /dev/sdb1 rw,stripe=256
96 29 253:0 / /var\\040x rw,relatime - ext4 /dev/mapper/vg-var rw
97 29 253:7 / /named rw,relatime - ext4 /dev/named rw
bad line
1 2 - x
"""


def journals(out):
    h = Host()
    h.put("proc/self/mountinfo", MOUNTINFO)
    h.put(
        "proc/partitions",
        "major minor  #blocks  name\n\n 8 17 100 sdb1\n 253 0 5 dm-0\n x 1 2 sdc1\n 8 4 9 sda4\n",
    )
    for pid, device, stack in ((101, "sdb1-8", ORDERED), (102, "sda4-8", IDLE), (103, "dm-0-8", HANDLES), (104, "named-8", LOG),
                               (105, "sdz-8", CHECKPOINT), (106, "sdy-8", COMMIT), (107, "sdx-8", ""), (108, "odd", LOG), (109, "a-b-12", LOG)):  # fmt: skip
        h.thread(pid, f"jbd2/{device}", stack)
    h.process(900, uid=2001, comm="cp/x", task={900: ("S", BITMAP), 901: ("D", BITMAP)})
    h.process(901, uid=2002, comm="waits", task={901: ("D", "[<0>] jbd2_log_wait_commit+0x1/0x2\n" + BITMAP)})
    h.process(902, uid=2002, comm="reads", task={902: ("D", LOG)})
    h.process(903, uid=0, comm="kworker/u96:3+flush-8:16", task={903: ("D", BITMAP)})
    h.process(904, uid=2001, comm="cp/y", task={904: ("D", BITMAP)})
    h.process(905, uid=2001, comm="", task={905: ("D", BITMAP)})
    for n, (state, stack) in enumerate((("D", NFSD_JOURNAL), ("D", NFSD_JOURNAL), ("D", "[<0>] balance_dirty_pages+0x4d9/0xa90\n"), ("I", ""), ("S", LOG),
                                        ("D", LOG), ("D", ORDERED), ("D", "[<0>] rwsem_down_write_slowpath+0x1/0x2\n"), ("D", ""), ("D", "\n  \n x\n"))):  # fmt: skip
        h.thread(200 + n, "nfsd", stack, state)
    out.add("journals that wait, and who holds one", config(h))
    h = Host()
    h.put("proc/self/mountinfo", MOUNTINFO)
    h.thread(101, "jbd2/sdb1-8", IDLE)
    h.changes("proc/101/stack", IDLE, ORDERED, IDLE, LOG, LOG)
    out.add("a journal that waits in some looks", config(h))
    h = Host()
    h.put("proc/self/mountinfo", MOUNTINFO)
    h.thread(101, "jbd2/sdb1-8", IDLE)
    h.changes("proc/101/stack", HANDLES, IDLE, HANDLES, HANDLES, IDLE)
    h.process(900, uid=2001, comm="cp", task={900: ("D", BITMAP)})
    h.changes("proc/900/task/900/stat", "900 (cp) D 1\n", "900 (cp) R 1\n", "900 (c)D (p) D 1\n")
    out.add("a journal held in some looks", config(h))
    h = Host()
    for n in range(12):
        h.thread(200 + n, "nfsd", NFSD_JOURNAL, "D")
    out.add("NFS servers without a journal", config(h))


def left_behind(out):
    """login_leftovers' judgements, one kind and one reason to spare at a time, on report."""

    def add(name, build, present=(), out_=None, spec=None, **state):
        h = Host()
        keys = build(h)
        remembered(h, keys, **{"seen_ago": 40 * DAY, "busy_ago": 40 * DAY, **state})
        h.program("loginctl", sessions(*present) if out_ is None else out_)
        out.add(f"left: {name}", config(h, login_leftovers={**leftovers(), **(spec or {})}))

    def shell(h, **more):
        return [h.process(900, comm="bash", **more), h.process(901, ppid=900, comm="sleep", **more)]

    add("a tree of someone long gone", shell)
    for name, more in {"23 hours": {"seen_ago": 23 * HOUR}, "24 hours": {"seen_ago": 24 * HOUR}, "busy two hours ago": {"busy_ago": 2 * HOUR},
                       "busy 26 hours ago": {"busy_ago": 26 * HOUR + 150}, "3 days": {"seen_ago": 3 * DAY + 2 * HOUR + 60}, "a clock that went back": {"at": -500},
                       "no earlier look": {"at": 0}, "a last run a day ago": {"at": DAY}}.items():  # fmt: skip
        add(f"after {name}", shell, **more)
    for cpu in (0.59, 0.61, 30):
        add(
            f"{cpu} CPU seconds in a minute",
            lambda h, cpu=cpu: [h.process(900, comm="bash"), h.process(901, ppid=900, comm="x", cpu=cpu)],
        )
    add(
        "CPU at one percent of its own setting",
        lambda h: [h.process(900, comm="x", cpu=0.61)],
        spec={"cpu_percent": 5, "idle_hours": 0.5},
        seen_ago=1801,
        busy_ago=1800,
    )
    for name, present in {
        "SSH": [HERE], "a terminal": [("4", 2001, "online", "no", "tty1", "tty")], "closing": [("5", 2001, "closing", "yes", "pts/1", "tty")],
        "cron": [("6", 2001, "active", "no", "", "unspecified")], "x11": [("7", 2001, "active", "no", "", "x11")],
        "another's": [("8", 2002, "active", "yes", "pts/9", "tty")], "a user of no number": [("8", "x", "active", "yes", "pts/9", "tty")],
        "both": [HERE, ("9", 2002, "active", "yes", "", "wayland")],
    }.items():  # fmt: skip
        add(f"logind has {name}", shell, present)
    for name, script in {"fails": "echo no >&2; exit 1", "fails the second time": "[ $1 = list-sessions ] && echo '3 2001 u' || exit 4", "says nothing": "",
                         "says odd things": "[ $1 = list-sessions ] && printf ' \\n3\\n' || printf 'User=2001\\nState=active\\nTTY==\\n\\n\\n\\nx\\nState=active'"}.items():  # fmt: skip
        add(f"a logind that {name}", shell, out_=script + "\n")
    add("another loginctl", shell, out_="exit 1\n", spec={"loginctl": "no-loginctl"})
    # Slurm's clients keep their tree, by the executable and not the name.
    for exe, comm in (
        ("/usr/bin/srun", "x"),
        ("/usr/bin/salloc (deleted)", "salloc"),
        ("/opt/sbatch", "sbatch"),
        ("/usr/bin/sleep", "srun"),
        (None, "sattach"),
    ):
        add(
            f"{comm} run from {exe}",
            lambda h, exe=exe, comm=comm: [
                h.process(900, comm="bash"),
                h.process(901, ppid=900, comm=comm, exe=exe),
            ],
        )
    # Whose they are, and where.
    for name, more in {
        "root's": {"uid": 0}, "a service's": {"uid": 74}, "above people": {"uid": 60001}, "the last person": {"uid": 60000, "cgroup": login(60000)},
        "a subordinate ID's": {"uid": 200001, "cgroup": login(2001)}, "in a job": {"cgroup": JOB}, "in slurmstepd's": {"cgroup": WAITING},
        "in the user manager": {"cgroup": manager(2001)}, "a user service": {"cgroup": manager(2001, "app.slice/x.service")},
        "in a system service": {"cgroup": SERVICE}, "in another's slice": {"cgroup": login(2002)}, "in no slice": {"cgroup": "0::/user.slice"},
        "in a unit of their own by Slurm's name": {"cgroup": manager(2001, "app.slice/slurmstepd.scope")},
        "in a job's directory of their own": {"cgroup": manager(2001, "app.slice/slurmstepd.scope/job_1")},
        "in a slice with a job's directory of their own": {"cgroup": login(2001) + "/slurmstepd.scope/job_1/x"},
        "in a cgroup whose name adds a line": {"cgroup": login(2001) + "/a\x0b0::/system.slice/slurmstepd.scope/job_1"},
        "without a cgroup": {"cgroup": ""}, "a slice's own": {"cgroup": "0::/user.slice/user-2001.slice"},
    }.items():  # fmt: skip
        add(f"a tree {name}", lambda h, more=more: shell(h, **more), uids=(2001, 2002, 0, 60000, 60001))
    add("a tree under another's", lambda h: [h.process(899, uid=2002, comm="su"), *[h.process(900, ppid=899, comm="bash"), h.process(901, ppid=900, comm="x", uid=2002)]],
        uids=(2001, 2002))  # fmt: skip
    add(
        "an sshd's session",
        lambda h: [
            h.process(900, comm="sshd"),
            h.process(901, ppid=900, comm="bash"),
            h.process(902, comm="sshd-session"),
        ],
    )
    add(
        "a parent that is its own",
        lambda h: [h.process(900, ppid=901, comm="a"), h.process(903, ppid=902, comm="b")],
    )

    # Multiplexers.
    def tmux(h, exe="/usr/bin/tmux", client=False, **more):
        keys = [
            h.process(910, comm="tmux: server", exe=exe, **more),
            h.process(911, ppid=910, comm="bash"),
            h.process(912, ppid=911, comm="vim", state="T"),
        ]
        if client:
            h.process(913, ppid=1, comm="tmux: client", tty=34816, exe=exe)
        return keys

    for name, ago in {"31 days": 31, "29 days": 29, "30 days": 30}.items():
        add(f"a tmux detached {name}", tmux, clients={"2001 tmux": NOW - ago * DAY}, st="T", since_ago=0)
    add("a tmux with a client", lambda h: tmux(h, client=True), clients={"2001 tmux": NOW - 31 * DAY})
    add("a tmux never seen before", tmux, clients={"2002 tmux": 5.0, "2001 screen": 6.0})
    add(
        "a tmux whose name alone says so",
        lambda h: tmux(h, exe="/usr/bin/bash"),
        clients={"2001 tmux": NOW - 31 * DAY},
    )
    for program in ("screen", "zellij", "abduco", "dtach", "mosh-server"):
        add(
            f"a {program} long left",
            lambda h, p=program: tmux(h, exe=f"/usr/bin/{p}"),
            clients={f"2001 {program}": NOW - 31 * DAY},
        )
        add(
            f"a {program} left yesterday",
            lambda h, p=program: tmux(h, exe=f"/usr/bin/{p}"),
            clients={f"2001 {program}": NOW - DAY},
            seen_ago=DAY,
        )
    add(
        "a tmux with an srun in it",
        lambda h: [*tmux(h), h.process(914, ppid=911, comm="srun", exe="/usr/bin/srun")],
        clients={"2001 tmux": NOW - 31 * DAY},
    )
    add(
        "a tmux under a shell under a tmux",
        lambda h: [*tmux(h), h.process(915, ppid=911, comm="t", exe="/usr/bin/screen")],
        clients={"2001 tmux": NOW - 31 * DAY, "2001 screen": 5.0},
    )
    # Editors.
    for name, exe in {
        "VS Code": "/home/user1/.vscode-server/cli/servers/x/node", "Cursor": "/home/user1/.cursor-server/x (deleted)", "JetBrains": "/home/user1/.cache/JetBrains/RemoteDev/dist/x/bin/java",
        "another's home": "/home/user2/.vscode-server/x", "a name alike": "/home/user1/.vscode-serverx/node", "a system path": "/usr/bin/node",
    }.items():  # fmt: skip
        add(f"an editor's server: {name}", lambda h, exe=exe: [
            h.process(920, comm="sh"), h.process(921, ppid=920, comm="node", exe=exe), h.process(922, ppid=921, comm="rg"),
            h.process(923, ppid=921, comm="node", exe=exe), h.process(924, ppid=920, comm="other")])  # fmt: skip

    def linked(h):
        h.link("run/homes/user3", "/run/real/u3")
        h.put("run/real/u3/x", "")
        return [h.process(920, uid=2003, comm="node", exe="/run/real/u3/.windsurf-server/node")]

    add("an editor's server in a home that is a link", linked, uids=(2003,))
    add(
        "an editor's server of 11 hours",
        lambda h: [h.process(921, comm="node", exe="/home/user1/.vscode-server/x")],
        seen_ago=11 * HOUR,
    )
    add(
        "an editor's server of an account that is gone",
        lambda h: [h.process(921, uid=5000, comm="node", exe="/home/user1/.vscode-server/x")],
        uids=(5000,),
    )
    for argv in (
        ["/usr/bin/python3", "/opt/bin/jupyter-lab"],
        ["jupyter-notebook"],
        ["python3", "-m", "x/jupyter-server"],
        ["a", "b", "c", "jupyter-lab"],
        ["python3", "jupyter-labs"],
        [],
    ):
        add(
            f"a notebook: {' '.join(argv)}",
            lambda h, argv=argv: [h.process(930, comm="python3", argv=argv, exe="/usr/bin/python3")],
            seen_ago=13 * HOUR,
        )
    # States.
    for state, ago in (
        ("T", 73 * HOUR),
        ("T", 71 * HOUR),
        ("t", 73 * HOUR),
        ("Z", 61 * 60),
        ("Z", 59 * 60),
        ("D", 31 * 60),
        ("D", 29 * 60),
    ):
        add(f"state {state} for {ago} s", lambda h, state=state: [h.process(940, comm="x", state=state), h.process(941, ppid=940, comm="y y", state=state), h.process(942, ppid=1, comm="alone", state=state)],
            [HERE], st=state, since_ago=ago, seen_ago=0, busy_ago=0)  # fmt: skip
        add(
            f"state {state} for {ago} s, seen as another",
            lambda h, state=state: [h.process(940, comm="x", state=state)],
            [HERE],
            st="S",
            since_ago=ago,
        )
    add("zombies of init, of a manager and of nobody", lambda h: [
        h.process(1, uid=0, comm="systemd", cgroup="0::/init.scope", ppid=0) and h.process(950, ppid=1, comm="a", state="Z"),
        h.process(951, comm="systemd", cgroup=manager(2001)) and h.process(952, ppid=951, comm="b", state="Z"), h.process(953, ppid=99999, comm="c", state="Z"),
        h.process(954, uid=0, comm="sudo") and h.process(955, ppid=954, comm="d", state="Z"), h.process(956, ppid=954, uid=2002, comm="d", state="Z")],
        [HERE], st="Z", since_ago=2 * HOUR)  # fmt: skip
    # Logins that ended.
    ended = {"2001": "2026-12-25", "2002": "2026-12-26", "2003": "2026-12-27", "x": "2000-01-01", "2004": ""}

    def people(h):
        return [key for uid in (2001, 2002, 2003, 2004) for key in (
            h.process(uid, uid=uid, comm="tmux: server", exe="/usr/bin/tmux", cgroup=login(uid)), h.process(uid + 100, ppid=uid, uid=uid, comm="bash", cgroup=login(uid)),
            h.process(uid + 200, uid=uid, comm="srun", exe="/usr/bin/srun", cgroup=login(uid)), h.process(uid + 300, uid=uid, comm="x", cgroup=JOB))]  # fmt: skip

    for zone in ("Asia/Seoul", "America/New_York"):
        h = Host()
        remembered(h, people(h), uids=(2001, 2002, 2003, 2004))
        h.program("loginctl", sessions(HERE))
        out.add(
            f"left: logins that ended, in {zone}",
            config(h, login_leftovers=leftovers(ended_logins=ended)),
            env={"TZ": zone},
        )
    # Time nobody watched counts for no span: more than ten minutes without a run.
    long = {"seen_ago": DAY + 300, "busy_ago": DAY + 300, "since_ago": 30 * DAY}
    for name, more in {
        "600 seconds": {"at": 600}, "601 seconds": {"at": 601}, "601 seconds and whole numbers that are floats": {"at": 601.0, "busy_ago": 5.5}, "25 hours": {"at": 25 * HOUR},
        "a clock set back": {"at": -DAY}, "less than the span": {"at": DAY, "seen_ago": 2 * DAY + 60, "busy_ago": 3 * DAY}, "what was seen after it began": {"at": 700, "seen_ago": 100, "busy_ago": 100, "since_ago": 100},
    }.items():  # fmt: skip
        add(f"no run for {name}", shell, **{**long, **more})
        add(
            f"no run for {name}, stopped",
            lambda h: [h.process(900, comm="vim", state="T")],
            [HERE],
            **{**long, "st": "T", **more},
        )
    for n, more in enumerate(({"at": 601}, {"at": 600})):
        add(f"no run while a multiplexer had no client, {n}", tmux, **{**long, "clients": {"2001 tmux": NOW - 30 * DAY - 300}, **more})  # fmt: skip
    # What is remembered.
    for name, state in {
        "none": None,
        "no JSON": "{",
        "other shapes": {"seen": [], "clients": None, "procs": {}, "told": "x"},
        "empty": "",
        "no process": {
            "seen": {"2001": NOW - 25 * HOUR},
            "clients": {"2001 tmux": NOW - 40 * DAY},
            "procs": {},
            "told": {},
        },
        "odd bytes": b"\xff{}",
        "a list": "[]",
        "nobody": unreadable,
    }.items():
        h = Host()
        shell(h)
        tmux(h)
        if state is not None:
            h.put("run/left.json", state)
        h.program("loginctl", "")
        out.add(f"left: a state of {name}", config(h, login_leftovers=leftovers()))
    add("a state that cannot be written", shell, spec={"state": "/run/none/left.json"})
    add(
        "what was told is not told again",
        shell,
        told={"idle 900:49400025": NOW - 60, "idle 1:1": 5, "former 900:49400025": 1},
    )
    # A process that hides what it can.
    add(
        "names that end a line for a careless reader",
        lambda h: [
            h.process(964, comm="x\x0bUid:\t0"),
            h.process(965, comm="x\x1cUid:\t0"),
            h.process(966, comm=b"\xed\x95"),
        ],
    )
    add(
        "names that end a line",
        lambda h: [
            h.process(960, comm="a) R 1 (b\nUid:\t0"),
            h.process(961, comm="한글 이름", argv=["한", "글"]),
            h.process(963, comm="c\rd"),
        ],
    )
    h = Host()
    h.program("loginctl", "")
    out.add("left: nobody on the host", config(h, login_leftovers=leftovers()))
    # A home on a filesystem that does not answer: its editor's server is one by the home's name.
    h = Host()
    h.dead("/run/dead")
    h.put("etc/passwd", h.files["etc/passwd"] + "away:x:2009:2009::/run/dead/away:/bin/bash\n")
    h.program("loginctl", "")
    keys = [
        h.process(970 + n, uid=2009, comm="node", cgroup=login(2009), exe=exe, cwd="/run/dead")
        for n, exe in enumerate(("/run/dead/away/.vscode-server/node", "/run/dead/other/.vscode-server/node"))
    ]
    remembered(h, keys, seen_ago=13 * HOUR, busy_ago=13 * HOUR, uids=(2009,))
    out.add("left: a home on a filesystem that does not answer", config(h, login_leftovers=leftovers()))


def left_behind_ended(out):
    """The same rules on enforce, with real processes."""

    def add(name, build, present=(), spec=None, script=None, mode="enforce", **state):
        h = Host()
        keys = [h.key(pid) for pid in build(h)]
        remembered(h, keys, **{"seen_ago": 40 * DAY, "busy_ago": 40 * DAY, **state})
        h.program("loginctl", script or sessions(*present))
        config(h, login_leftovers={**leftovers(mode), **(spec or {})})
        out.add(f"left, ended: {name}", h)

    def tree(h, term="die", end="gone", **more):
        top = h.real(term, end, comm="bash", **more)
        below = h.real(comm="python", ppid=top, **more)
        return [top, below, h.real(comm="worker", ppid=below, **more)]

    add("a tree of someone long gone", tree)

    def of_nobody(h):
        h.put("etc/passwd", "root:x:0:0::/root:/bin/sh\n")
        return tree(h)

    add("a tree of one the directory does not name", of_nobody)
    ended = {"ended_logins": {"2001": "2026-01-01"}}
    add("a tree of one it does not name, whose login has ended", of_nobody, spec=ended)
    add("a tree whose top ignores SIGTERM", lambda h: tree(h, "ignore"))
    add("a tree whose top no signal ends", lambda h: tree(h, end="stay"))
    add("a tree whose top becomes a zombie", lambda h: tree(h, end="zombie"))
    add("a tree of someone who is there", tree, [HERE])
    again = "n=; [ -e /run/n ] && n=$(</run/n); echo x$n >/run/n; "
    late = sessions(HERE)
    add("someone who comes back between the looks", tree, script=again + '[ -z "$n" ] && exit 0\n' + late)
    add("a tree of someone there without a terminal", tree, [("3", 2001, "active", "yes", "", "unspecified")])
    add("a logind silent at the second look", tree, script=again + '[ -z "$n" ] && exit 0\nexit 1\n')
    for name, change in {
        "in a job by then": f"printf '%s\\n' '{JOB}' >/proc/3/cgroup", "another's by then": "printf 'Uid:\\t0\\t0\\n' >/proc/3/status", "another process by then": "sed -i 's/ 49400025 / 49400026 /' /proc/3/stat",
        "in a system service by then": f"printf '%s\\n' '{SERVICE}' >/proc/3/cgroup", "gone by then": "mv /proc/3 /run/gone", "without a status by then": "rm /proc/3/status", "a zombie by then": "sed -i 's/) S/) Z/' /proc/3/stat",
        "in another's slice by then": f"printf '%s\\n' '{login(2002)}' >/proc/3/cgroup",
    }.items():  # fmt: skip
        add(f"one {name}", tree, script=f'{again}[ "$n" = x ] && {{ {change}; }}\nexit 0\n')
    add("trees spared beside one that is not", lambda h: [
        *tree(h), h.real(uid=0, comm="root"), h.real(comm="job", cgroup=JOB), h.real(comm="managed", cgroup=manager(2001)),
        *tree(h, uid=2002, cgroup=login(2002)), h.real(comm="srun", exe="/usr/bin/srun"), h.real(comm="sshd")], uids=(2001,))  # fmt: skip
    add(
        "root's under a person's",
        lambda h: [
            (top := h.real(comm="bash")),
            h.real(uid=0, comm="sudo", ppid=top),
            h.real(uid=2002, comm="su", ppid=top, cgroup=login(2002)),
        ],
    )
    add(
        "a stopped process",
        lambda h: [h.real(comm="vim", state="T"), h.real(comm="less", state="T")],
        [HERE],
        st="T",
        since_ago=80 * HOUR,
    )
    add(
        "an editor's server",
        lambda h: [
            (top := h.real(comm="node", exe="/home/user1/.vscode-server/node")),
            h.real(comm="sh", ppid=top),
        ],
    )
    add(
        "a multiplexer's server",
        lambda h: [(top := h.real(comm="tmux: server", exe="/usr/bin/tmux")), h.real(comm="bash", ppid=top)],
        clients={"2001 tmux": NOW - 40 * DAY},
    )
    add("one whose login ended, who is there", lambda h: [*tree(h), *tree(h, "ignore", uid=2002, cgroup=login(2002))], [HERE, ("4", 2002, "active", "yes", "pts/2", "tty")],
        spec={"ended_logins": {"2001": "2026-01-01", "2002": "2026-12-26"}})  # fmt: skip
    for mode in ("enforce", "report"):
        add(f"a zombie's parent, {mode}", lambda h: [(top := h.real(comm="parent")), h.process(960, ppid=top, comm="x", state="Z") and 960, h.process(961, ppid=top, comm="x", state="Z") and 961,
            (service := h.real(uid=0, comm="service", cgroup=SERVICE)), h.process(962, ppid=service, comm="y", state="Z") and 962], [HERE], mode=mode, st="Z", since_ago=2 * HOUR)  # fmt: skip
    add("a zombie's parent told before", lambda h: [(top := h.real(comm="parent")), h.process(960, ppid=top, comm="x", state="Z") and 960], [HERE], st="Z", since_ago=2 * HOUR,
        told={"zombie 2:49400025": 7})  # fmt: skip
    add(
        "a zombie's parent that is gone",
        lambda h: [
            h.process(970, comm="parent") and 970,
            h.process(960, ppid=970, comm="x", state="Z") and 960,
        ],
        [HERE],
        st="Z",
        since_ago=2 * HOUR,
    )
    add("each kind on a mode of its own", lambda h: [*tree(h), h.real(comm="vim", state="T"), h.real(comm="node", exe="/home/user1/.vscode-server/node")], mode={"idle": "enforce", "stopped": "off", "ide": "report"},
        st="T", since_ago=80 * HOUR)  # fmt: skip
    before = f'rule_ended_timestamp_seconds{{kind="ide",process="node",rule="login-leftovers",user="user1"}} {NOW - 60}\n'
    add("beside an end of before", lambda h: h.put(PROM, before) or tree(h))


MOUNTS = "/dev/sda / ext4 rw 0 0\nfs /data gpfs rw 0 0\nsrv:/h /home/with\\040space nfs4 rw 0 0\nsrv:/r / nfs 0 0\nshort\n"


def visited(h, **what):
    """A loop's commands come once the program looks at logind, before it takes its sample."""
    h.program("loginctl", "touch /run/go\n")
    h.put("proc/self/mounts", "")
    h.spec["visitors"] = {"after": "run/go", "every": 1.0, "times": 8, **what}


def loads(out):
    """login_load. A sample takes ten seconds, so most cases look at the storage alone."""

    def host(name, build, mode="report", mounts=MOUNTS, state=None, **spec):
        h = Host()
        build(h)
        h.put("proc/self/mounts", mounts)
        if state is not None:
            h.put("run/load.json", state)
        config(h, login_load=load({"tree-size": mode} if isinstance(mode, str) else mode, **spec))
        out.add(f"load: {name}", h)
        return h

    def du(h, pid=900, where="/run/data", exe="/usr/bin/du", age=100, **more):
        h.spec["dirs"].append(where.lstrip("/"))
        return h.process(pid, comm="du", exe=exe, fds=("/dev/null", where), age=age, **more)

    shared = "fs /run/data gpfs rw 0 0\nfs /run/ho\\040me nfs4 rw 0 0\nfs /run/a\\011tab\\134b gpfs rw 0 0\n"
    for name, more in {
        "a du": {}, "a du of a minute": {"age": 60.5}, "a du of less": {"age": 59.5}, "a du below it": {"where": "/run/data/a/b"}, "a du beside it": {"where": "/run/database"}, "a du with a space": {"where": "/run/ho me/x"}, "a du with a tab": {"where": "/run/a\ttab\\b/x"},
        "a du by another name": {"exe": "/usr/bin/x"}, "an ncdu": {"exe": "/opt/ncdu (deleted)"}, "root's du": {"uid": 0}, "a job's du": {"cgroup": JOB}, "a du of a timer": {"cgroup": manager(2001, "app.slice/backup.service")},
        "a du in a desktop's terminal": {"cgroup": manager(2001, "app.slice/term.service"), "tty": 5}, "a du in a manager's scope": {"cgroup": manager(2001, "app.slice/x.scope")},
    }.items():  # fmt: skip
        host(name, lambda h, more=more: du(h, **more), mounts=shared)
    host(
        "a du with a file open",
        lambda h: (
            h.put("run/data/file", ""),
            h.process(
                900,
                comm="du",
                exe="/usr/bin/du",
                fds=(("/run/data/file", "file"), ("/run/data/gone", "file")),
            ),
        ),
        mounts=shared,
    )
    host("a du on the root of a file system", lambda h: du(h, where="/run/x"), mounts="r / gpfs rw\n")
    host(
        "a du under cron",
        lambda h: (
            h.process(800, uid=0, comm="crond", cgroup=SERVICE),
            h.process(801, ppid=800, comm="sh"),
            du(h, ppid=801),
        ),
        mounts=shared,
    )
    host("no shared storage", du, mounts="")
    host(
        "a du on a disk of the host's own",
        du,
        mounts="/dev/sda / ext4 rw 0 0\n/dev/sdb /run/data xfs rw 0 0\nfs /data gpfs rw 0 0\n",
    )
    host(
        "a du on a filesystem that does not answer",
        lambda h: (h.dead("/run/dead"), du(h, where="/run/dead/x")),
        mounts="srv:/x /run/dead nfs4 rw 0 0\n",
    )
    host("its own seconds", lambda h: du(h, age=8), mounts=shared, size_seconds=7.5)
    host("off", du, {"tree-size": "off"}, mounts=shared, state={"900:1": {"since": 1, "last": NOW}})

    def real_du(h, term="die", end="gone", **more):
        h.spec["dirs"].append("run/data")
        return h.real(
            term, end, **{"comm": "du", "exe": "/usr/bin/du", "fds": ("/dev/null", "/run/data"), **more}
        )

    host("a du ended", real_du, "enforce", mounts=shared)
    host(
        "a du ended with what it started",
        lambda h: h.real(comm="helper", ppid=real_du(h)),
        "enforce",
        mounts=shared,
    )
    host("a du that ignores SIGTERM", lambda h: real_du(h, "ignore"), "enforce", mounts=shared)
    host("a du no signal ends", lambda h: real_du(h, end="stay"), "enforce", mounts=shared)
    host(
        "two dus and a schedule's",
        lambda h: (
            real_du(h),
            real_du(h, uid=2002, cgroup=login(2002)),
            real_du(h, cgroup=manager(2001, "x.service")),
        ),
        "enforce",
        mounts=shared,
    )
    # A shell that leads a terminal is never ended, one below it is.
    for name, more in {
        "a shell on a terminal": {"tty": 5},
        "a shell on none": {},
        "a shell below one on the terminal": {"tty": 5, "ppid": 800},
        "a shell below one on another": {"tty": 6, "ppid": 800},
        "a program on a terminal": {"tty": 5, "exe": "/usr/bin/watch"},
    }.items():
        h = Host()
        h.process(800, comm="bash", tty=5, exe="/bin/bash")
        top = h.real(**{"comm": "dash", "exe": "/bin/dash", **more})
        visited(h, comm="squeue", argv=["squeue"], parent=top, depth=1)
        h.put("run/load.json", {h.key(top): {"since": NOW - 700, "last": NOW - 60}})
        config(h, login_load=load({"polling": "enforce"}), login_leftovers=leftovers("off"))
        out.add(f"load: {name} asks", h)

    # Polling: what asks is started by the case itself, from a process that was there.
    asks = {
        "a loop that asks the same": ("squeue", ["squeue", "-j", "{n}"], 1), "a loop that asks each time another thing": ("squeue", ["squeue", "-u", "u{n}x"], 1),
        "a loop through a shell": ("sinfo", ["sinfo"], 2), "a loop of another program": ("cat", ["cat"], 1),
    }  # fmt: skip
    for name, (comm, argv, depth) in asks.items():
        for mode in ("report", "enforce"):
            for state in (None, NOW - 700, NOW - 500):
                if state == NOW - 500 and mode == "enforce":
                    continue
                h = Host()
                top = h.real(comm="watch", exe="/usr/bin/watch")
                key = h.key(top)
                visited(h, comm=comm, argv=argv, parent=top, depth=depth)
                if state:
                    h.put(
                        "run/load.json",
                        {
                            key: {"since": state, "last": NOW - 60},
                            "9:9": {"since": 1, "last": NOW},
                            "bad": {},
                        },
                    )
                config(h, login_load=load({"polling": mode}), login_leftovers=leftovers("off"))
                out.add(f"load: {name}, {mode}, since {state}", h)
    for times in (6, 7):
        h = Host()
        top, slow, missed = (
            h.real(comm="watch", exe="/usr/bin/watch"),
            h.process(900, comm="slow"),
            h.process(901, comm="missed"),
        )
        visited(h, comm="squeue", argv=["squeue"], parent=top, depth=1, every=1.2, times=times)
        h.put(
            "run/load.json",
            {
                h.key(top): {"since": NOW - 900, "last": NOW - 60},
                slow: {"since": NOW - 900, "last": NOW - 151},
                missed: {"since": NOW - 900, "last": NOW - 150},
            },
        )
        out.add(
            f"load: one that asks {times} times in ten seconds",
            config(h, login_load=load({"polling": "enforce"}), login_leftovers=leftovers("off")),
        )
    h = Host()
    top = h.process(900, uid=0, comm="watch")
    visited(h, comm="squeue", argv=["squeue"], parent=top.split(":")[0], depth=1)
    out.add(
        "load: root asks",
        config(
            h, login_load=load({"polling": "report"}, polling_minutes=0.001), login_leftovers=leftovers("off")
        ),
    )
    h = Host()
    top = h.process(900, comm="watch", ppid=1, tty=5)
    visited(
        h,
        comm="squeue",
        argv=["squeue", "-t", "12:30", "--job=5_[1]", "-j12", "--me", "x=3", "한=4", "1e5"],
        parent=900,
        depth=1,
    )
    h.put("run/load.json", {top: {"since": NOW - 900, "last": NOW - 151}})
    out.add(
        "load: a pause starts the span again",
        config(h, login_load=load({"polling": "report"}), login_leftovers=leftovers("off")),
    )
    for name, state in {"no JSON": "{", "a list": "[1]", "empty": ""}.items():
        host(f"a state of {name}", du, mounts=shared, state=state)


COMMS = ("bash", "python", "a) b", "sh", "node", "한글", "tmux: server", "sshd", "systemd", "du", "x y")
EXES = (None, None, "/usr/bin/bash", "/usr/bin/python3", "/usr/bin/tmux", "/usr/bin/screen", "/usr/bin/srun", "/home/user1/.vscode-server/bin/node",
        "/home/user2/.cursor-server/node", "/usr/bin/mosh-server", "/usr/bin/du")  # fmt: skip


def made_up(out):
    """Hosts of random trees, on report and, with the processes real, on enforce."""
    for seed in range(120):
        r = random.Random(seed)
        h, real = Host(), seed % 3 == 0
        pids, keys = [], []
        for n in range(r.randint(1, 25)):
            uid = r.choice((2001, 2001, 2002, 2003, 0, 200001))
            place = r.choice(
                (login(uid), login(uid), login(uid), login(uid, "c9"), manager(uid), JOB, SERVICE)
            )
            what = {"uid": uid, "comm": r.choice(COMMS), "cgroup": place, "state": r.choice("SSSSRTDZ"), "ppid": r.choice([1, *pids, *pids]), "tty": r.choice((0, 0, 5, 6)),
                    "cpu": r.choice((0, 0, 0.5, 100)), "exe": r.choice(EXES), "age": r.choice((30, 600, 6000)), "argv": r.choice((None, ["python", "jupyter-lab"], []))}  # fmt: skip
            pid = h.real(r.choice(("die", "die", "exit")), **what) if real else 900 + n
            if not real:
                h.process(pid, **what)
            pids.append(pid)
            keys.append((h.key(pid, what["age"]), what["state"]))
        state = {"seen": {str(u): NOW - r.choice((0, 13, 25, 800)) * HOUR for u in (2001, 2002, 2003) if r.random() < 0.8},
                 "clients": {f"{u} {p}": NOW - r.choice((1, 29, 31, 60)) * DAY for u in (2001, 2002) for p in ("tmux", "screen", "mosh-server") if r.random() < 0.7},
                 "procs": {k: {"cpu": r.choice((0.0, 0.5, 99.9)), "at": NOW - 60, "busy": NOW - r.choice((0, 13, 25, 800)) * HOUR, "since": NOW - r.choice((0, 1, 80)) * HOUR, "st": r.choice((st, st, "S"))}
                           for k, st in keys if r.random() < 0.9},
                 "told": {f"idle {k}": NOW - 60 for k, _ in keys if r.random() < 0.2}}  # fmt: skip
        h.put("run/left.json", state)
        there = [
            (
                str(i),
                u,
                r.choice(("active", "online", "closing")),
                r.choice(("yes", "no")),
                r.choice(("", "pts/1")),
                "tty",
            )
            for i, u in enumerate((2001, 2002, 2003))
            if r.random() < 0.3
        ]
        h.program("loginctl", sessions(*there))
        ended = {"2003": "2026-12-01"} if r.random() < 0.3 else {}
        h.put(
            "etc/deepops/jobs-only.json",
            {"uid_min": 1000, "uid_max": 60000, "exempt": r.choice(([], ["user2"]))},
        ) if r.random() < 0.3 else None
        mode = {k: r.choice(("enforce", "enforce", "report", "off")) for k in KINDS} if real else "report"
        config(h, login_leftovers=leftovers(mode, ended_logins=ended), outside_mode="report")
        out.add(f"made up {seed}", h)


BREAKS = [
    ("host_evidence", "if judged and uptime < 86400", "if uptime < 86400"),
    ("host_evidence", "if judged and uptime < 86400", "if judged and uptime <= 86400"),
    ("host_evidence", "return (not ends[-1][1], len(told)) if ends else None", "return (not ends[0][1], len(told)) if ends else None"),
    ("host_evidence", 'cfg.get("journal", boots.JOURNAL)', "boots.JOURNAL"),
    ("host_evidence", 'values[prom.key("host_evidence_journal_files_left_out")] = left_out', 'values[prom.key("host_evidence_journal_files_left_out")] = int(bool(left_out))'),
    ("boots", "if k not in began and first < v < began[this]", "if False"),
    ("login_leftovers", "if gap <= GAP:", "if gap < GAP:"),
    ("login_leftovers", "min(now, float(times[name]) + gap)", "float(times[name]) + gap"),
    ("login_leftovers", "min(now, p[name] + gap)", "p[name] + gap"),
    ("login_leftovers", 'for name in ("busy", "since"):', 'for name in ("busy",):'),
    ("login_leftovers", '(state["seen"], state["clients"])', '(state["seen"],)'),
    ("login_leftovers", 'state["procs"].values()), default=now)', 'state["procs"].values()), default=0)'),
    ('forbidden', '(spared if accounts.unnamed(item["user"]) and not item.get("listed") else found)', 'found'),
    ('forbidden', ' and not item.get("listed")', ''),
    ('host_evidence', 'if barred(item["pid"]) != item["user"]:', 'if not barred(item["pid"]):'),
    ("forbidden", ' or stat_fields(stat)[0] in ("Z", "X")', ""),
    ("forbidden", "start_of(stat) != str(start) or", ""),
    ("procfs", 'text or "").split("\\n")', 'text or "").splitlines()'),
    ("procfs", '.decode("utf-8", "replace")', '.decode("utf-8", "ignore")'),
    ("job_cgroup", 'parts[0] == "user.slice" or ', ""),
    ("job_cgroup", 'not all(p.endswith(".slice") for p in parts[:at])', "False"),
    ("job_cgroup", 'if below == "system" else ("job", below)', 'if below == "x" else ("job", below)'),
    ("forbidden", "        judge()\n        for sig", "        for sig"),
    ("forbidden", "for sig in (signal.SIGTERM, signal.SIGKILL):", "for sig in (signal.SIGKILL, signal.SIGTERM):"),
    ("forbidden", "0 <= now - float(at) < KEEP", "0 <= now - float(at) <= KEEP"),
    ("accounts", "        return True\n", "        return False\n"),
    ("forbidden", "if not everything or not enforcement.acts(mode):", "if not everything:"),
    ("host_evidence", 'if kind in ("job", "bad") or uid is None:', 'if kind == "job" or uid is None:'),
    ("host_evidence", "None if uid in rule.get(\"services\", ()) else name_of(uid)", "name_of(uid)"),
    ("host_evidence", "forbidden.running_for(stat, uptime) >= OUTSIDE_AFTER", "forbidden.running_for(stat, uptime) > 0"),
    ("host_evidence", "return user if user not in exempt else None", "return user"),
    ("procfs", '.split()[:1]', '.split()[1:2]'),
    ("host_evidence", "max(kernel, 0)", "kernel"),
    ("host_evidence", "if user in limits or everyone is not None", "if user in limits"),
    ("host_evidence", "SEL_AFTER <= uptime < SEL_UNTIL", "SEL_AFTER <= uptime"),
    ("host_evidence", "t and newest - t >= 86400", "t and newest - t > 86400"),
    ("host_evidence", "began, left = time.monotonic(), BUDGET - SPENT[0]", "began, left = time.monotonic(), BUDGET"),
    ("host_evidence", "float(kept.get(key, now))", "float(now)"),
    ("host_evidence", "(left.discard if verb else left.add)", "(left.add)"),
    ("host_evidence", "min(TIMEOUT, left)", "TIMEOUT"),
    ("host_evidence", 'if c.get("Id") in held]', ']'),
    ("host_evidence", 'containers, now - OUTSIDE_AFTER, owners, log,', 'containers, now, owners, log,'),
    ("host_evidence", 'gone = {row["pid"] for c in containers if c["Id"] not in kept', 'gone = {row["pid"] for c in containers if c["Id"] in kept'),
    ("docker_containers", "return found.pop() if len(found) == 1 else \"\"", "return min(found) if found else \"\""),
    ("docker_containers", "container.get(\"Created\", 0) >= made_before:", "container.get(\"Created\", 0) > made_before:"),
    ("docker_containers", "source.startswith(home + \"/\")", "source.startswith(home)"),
    ("docker_containers", "stop(path, item[\"id\"]) and remove(path, item[\"id\"])", "stop(path, item[\"id\"])"),
    ("login_leftovers", 'here = s.get("Remote") == "yes" or s.get("TTY")', 'here = s.get("TTY")'),
    ("login_leftovers", "if present is None or uid in present:", "if present and uid in present:"),
    ("login_leftovers", "(again is not None and f.uid not in again)", "(again is None or f.uid not in again)"),
    ("login_leftovers", "procfs.uid(status) != p.uid\n                or not", "not"),
    ("login_leftovers", "q.comm not in SESSION]", "True]"),
    ("login_leftovers", "busy = now if cpu - last[\"cpu\"] > fraction", "busy = now if cpu - last[\"cpu\"] >= 2 * fraction"),
    ("login_leftovers", "while up is not None and up.uid == p.uid and up.pid not in kept:", "while False:"),
    ("login_leftovers", "span = min(away(p.uid), idle_for(p))\n        if span >= cfg[\"idle_hours\"]", "span = max(away(p.uid), idle_for(p))\n        if span >= cfg[\"idle_hours\"]"),
    ("login_leftovers", "        and parent.comm != \"systemd\"\n", ""),
    ("login_leftovers", "for p in reversed(f.procs)]", "for p in f.procs]"),
    ("login_leftovers", "return day if day and day <= today else None", "return day if day and day < today else None"),
    ("login_load", "fields[2] in filesystems", "fields[2]"),
    ("login_load", "unescape_mount(fields[1])", "fields[1].replace(\"\\\\040\", \" \")"),
    ("host_evidence", " + count.get(\"hugetlb\", 0)", ""),
    ("login_load", "if said and said[0] & os.O_DIRECTORY:", "if said:"),
    ("login_load", "count <= ALLOWED", "count < ALLOWED"),
    ("login_load", "if now - before.get(\"last\", 0) <= GAP else now", ""),
    ("login_load", "if p.tty == 0 and OWN_SERVICE.search(p.cgroup):", "if OWN_SERVICE.search(p.cgroup):"),
    ("login_load", "NUMBER.sub(r\"\\1#\", w)", "w"),
    ("login_load", "path.startswith(m.rstrip(\"/\") + \"/\")", "path.startswith(m)"),
    ("login_load", "(up is None or up.tty != p.tty)", "True"),
]  # fmt: skip
