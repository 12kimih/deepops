"""node_recovery against a Slurm, a ping, an SSH port and BMCs that say what each case says: one
look at one state, and many looks in a row over which nodes die, boot, are taken by people and
the clock jumps. What the BMCs were asked, in order and with which password, is in the file
`bmc`; what Slurm was asked is in the calls."""

import json
import random
import socket
import threading

from judge import HOLDS, NOW, Case, held_by_another, unreadable

HOUR = 3600
SECRET = "p w'\"$x"
PORT_OF = {}


# Where a host says nothing at all, whatever it is asked, and one that refuses every connection.
SILENT, REFUSES = "127.0.0.2", "127.0.0.3"


def silent(port):
    """PORT of SILENT, where the kernel drops who asks: a listener whose queue is full, and stays
    so for as long as the judge runs."""
    listener = socket.create_server((SILENT, port), backlog=0)
    waiting = [listener]
    while True:
        client = socket.socket()
        client.settimeout(0.3)
        waiting.append(client)
        try:
            client.connect((SILENT, port))
        except socket.timeout:
            return waiting


def port():
    """A port of this host that somebody answers at on 127.0.0.1 and that is silent at SILENT."""
    if not PORT_OF:
        listener = socket.create_server(("127.0.0.1", 0), backlog=512)

        def answer():
            while True:
                listener.accept()[0].close()

        threading.Thread(target=answer, daemon=True).start()
        PORT_OF["port"] = listener.getsockname()[1]
        PORT_OF["silent"] = silent(PORT_OF["port"])
    return PORT_OF["port"]


def bmc(name):
    return {"address": f"bmc-{name}", "user": "ADMIN", "password": SECRET}


def config(**over):
    return {"mode": "enforce", "after_seconds": 600, "cooldown_seconds": 1800, "max_cycles": 3, "window_seconds": 86400, "max_nodes": 2,
            "ssh_port": port(), "cipher_suite": 3, "slurm_user": "slurm", "targets": {f"n{i}": bmc(f"n{i}") for i in range(1, 6)},
            "textfile": "metrics/node_recovery.prom", "state_file": "state/state.json", **over}  # fmt: skip


FIELDS = {"partitions": ["p"], "cpus": 8, "alloc_cpus": 0, "effective_cpus": 8, "real_memory": 1000, "alloc_memory": 0, "specialized_memory": 0, "threads": 1,
          "res_cores_per_gpu": 0, "gpu_spec": "", "gres": "", "tres": "", "tres_used": "", "reason_changed_at": {"set": True, "infinite": False, "number": 0}, "boot_time": {"set": True, "infinite": False, "number": 0}, "reservation": ""}  # fmt: skip


def node(name, *flags, reason="", by="", address=SILENT, **over):
    return {"name": name, "state": ["DOWN", *flags], "reason": reason, "reason_set_by_user": by, "address": address, **FIELDS, **over}  # fmt: skip


def gone(name="n1", *flags, **kw):
    return node(name, "NOT_RESPONDING", *flags, **kw)


def slurm(nodes):
    return json.dumps(
        {"nodes": nodes, "errors": [], "meta": {"slurm": {"release": "26.05.6", "cluster": "c"}}}
    )


def kept(since=NOW - HOUR, **over):
    """A node's record: silent for as long as it does not respond, if not OVER says otherwise."""
    return {"since": since, "silent": since, "cycles": [], "total": 0, "last": 0, "unpowered": 0, "status": "", **over}  # fmt: skip


ON, OFF = "echo 'Chassis Power is on'\n", "echo 'Chassis Power is off'\n"
# Each library has words of its own for a name no host can have.
UNNAMED = (HOLDS, (r"port \d+: (encoding|\[Errno -)[^;\n]*", "port N: no name", "each library's words for a name no host can have"))  # fmt: skip
BMC = """who=$6; what=${!#}
{ printf '%s %s' "$who" "$what"
  [ "$IPMI_PASSWORD" = "p w'\\"\\$x" ] && printf ' (its password)'
  [ -z "${IPMITOOL_PASSWORD+x}" ] || printf ' (another password)'
  printf ' %s\\n' "$LC_ALL${LANGUAGE:+ in $LANGUAGE}"; } >>"$([ "$what" = cycle ] && echo bmc || echo "asked-$who")"
"""
SCONTROL = """if [ "$1" = update ]; then echo "$*" >>slurm; %s
else cat nodes.json; fi
"""
RUN = ("run", "config.json")
# Runs the program again and again: before each run the clock and the replies of that round.
ROUNDS = 'for round in rounds/*; do . "$round"; echo "== ${round##*/}"; "$@"; echo "status $?"; done'
# Makes the program's own command known to a reply, which starts it a second time in the middle
# of the first, and waits until that one has ended too. It holds no output of the reply's, or the
# first would wait for the reply as long as the second waits for the first.
AGAIN = 'export AGAIN="$(printf "%q " "$@")"; "$@"; s=$?; while [ ! -e second-ended ]; do sleep 0.05; done; exit $s'
SECOND = 'if [ ! -e again ]; then : >again; (/usr/bin/setsid bash -c "$AGAIN >second 2>&1; : >second-ended" </dev/null >/dev/null 2>&1 &); sleep 0.5; fi\n'


def shut_with(state=None):
    """A directory nobody writes in, STATE in it."""

    def make(path):
        path.mkdir()
        if state is not None:
            (path / "state.json").write_text(state)
        path.chmod(0o500)

    return make


def cases():
    out = []

    def add(
        name,
        nodes=(),
        state=None,
        args=RUN,
        cfg=None,
        status=ON,
        cycle="echo 'Chassis Power Control: Cycle'\n",
        update="exit 0",
        ping="exit 1\n",
        files=None,
        **kw,
    ):
        cfg = config() if cfg is None else cfg
        made = {"config.json": cfg if isinstance(cfg, str) else json.dumps(cfg), "nodes.json": nodes if isinstance(nodes, str) else slurm(list(nodes)),
                "replies/scontrol": SCONTROL % update, "replies/ping": ping,
                "replies/ipmitool": f'{BMC}if [ "$what" = status ]; then\n{status}else\n{cycle}fi\n'}  # fmt: skip
        if "metrics" not in (files or {}):
            made["metrics/other.prom"] = ""
        if state is not None:
            state = {"nodes": state} if isinstance(state, dict) else state
            made["state/state.json"] = state if isinstance(state, str) else json.dumps(state)
        kw.setdefault("env", {})
        kw.setdefault("masks", (HOLDS,))
        kw["env"].setdefault("IPMITOOL_PASSWORD", "other")
        kw["env"].setdefault("LANGUAGE", "ko")
        kw["env"].setdefault("JUDGE_PACE", "10")  # each way a silent node is asked takes seconds
        asked = nodes if isinstance(nodes, (list, tuple)) else ()
        kw.setdefault("together", sum("NOT_RESPONDING" in n["state"] for n in asked) > 1)
        out.append(
            Case(
                name, "node_recovery", args, files={**made, **(files or {})}, **{"fakes": "operations", **kw}
            )
        )

    dead = {"n1": kept()}
    add("nobody is gone", [node("n1"), node("n2", "DRAIN")])
    add("gone, seen for the first time", [gone()])
    for ago in (0, 599, 600, 601):
        add(f"gone for {ago} s", [gone()], {"n1": kept(NOW - ago)})
    add("gone for a part of a second too little", [gone()], {"n1": kept(NOW - 599.5)})
    add(
        "back again", [node("n1")], {"n1": kept(status="cycled", total=2, last=NOW - 700, cycles=[NOW - 700])}
    )
    add("a node without a BMC", [gone("x9")], {"x9": kept()})
    add("a node Slurm forgot", [node("n2")], {"n1": kept(), "n2": kept()})
    add("report", [gone()], dead, cfg=config(mode="report"))
    add("a mode of before", [gone()], dead, cfg=config(mode=True))
    add("a dry run", [gone()], dead, args=(*RUN, "--dry-run"))
    add("a dry run said first, twice", [gone()], dead, args=("--dry-run", *RUN, "--dry-run"))
    add("a dry run of a node left for a person", [gone()], {"n1": kept(cycles=[NOW - 9000, NOW - 8000, NOW - 7000], last=NOW - 7000, total=3)}, args=(*RUN, "--dry-run"))  # fmt: skip
    for flag in ("MAINTENANCE", "REBOOT_ISSUED", "REBOOT_REQUESTED", "POWER_DOWN", "POWERED_DOWN", "POWERING_DOWN", "POWERING_UP", "DRAIN", "COMPLETING", "PLANNED", "maintenance"):  # fmt: skip
        add(f"gone and {flag}", [gone("n1", flag)], dead)
    said = {
        "nobody's": ("", ""), "Slurm's": ("Not responding", "slurm"), "Slurm's words of a person": ("Not responding", "root"), "a person's": ("BIOS update", "root"),
        "a person's, Slurm added": ("in BIOS setup : Not responding", "slurm"), "its own": ("node-recovery: power cycle: not responding 10 min", "root"),
        "its own, Slurm added": ("node-recovery: power cycle: no answer : Not responding", "slurm"), "left for a person": ("node-recovery: left for a person: 3 power cycles within 24 h", "root"),
        "left for a person, Slurm added": ("node-recovery: left for a person: 3 power cycles within 24 h : Not responding", "slurm"), "like its own": ("node-recovery", "root"),
        "Slurm's, of another account": ("reboot timed out", "slurmadm"), "Korean": ("점검 중", "root"), "only a colon": (" : Not responding", "slurm"),
    }  # fmt: skip
    for name, (reason, by) in said.items():
        add(f"a reason: {name}", [gone(reason=reason, by=by)], dead)
        add(f"a reason: {name}, too often", [gone(reason=reason, by=by)], {"n1": kept(cycles=[NOW - 9000, NOW - 8000, NOW - 7000], last=NOW - 7000, total=3, status="cycled")})  # fmt: skip
    for ago in (1, 1799, 1800, 1801):
        add(f"cycled {ago} s ago", [gone()], {"n1": kept(last=NOW - ago, cycles=[NOW - ago], total=1)})
        add(f"without power {ago} s ago", [gone()], {"n1": kept(unpowered=NOW - ago)})
    for ago in (86399, 86400, 86401):
        add(f"the third cycle {ago} s ago", [gone()], {"n1": kept(cycles=[NOW - ago, NOW - 40000, NOW - 2000], last=NOW - 2000, total=9)})  # fmt: skip
    add("left for a person before", [gone()], {"n1": kept(cycles=[NOW - 9000, NOW - 8000, NOW - 7000], last=NOW - 7000, total=3, status="capped")})  # fmt: skip
    add("left for a person, on report", [gone()], {"n1": kept(cycles=[NOW - 9000, NOW - 8000, NOW - 7000], last=NOW - 7000, total=3)}, cfg=config(mode="report"))  # fmt: skip
    add("left for a person, Slurm refuses", [gone()], {"n1": kept(cycles=[NOW - 9000], last=NOW - 9000, total=3)}, cfg=config(max_cycles=1, window_seconds=90000.5),
        update="echo 'slurm_update error: Invalid user id' >&2; exit 1")  # fmt: skip

    # What the node and its BMC say.
    add("it answers a ping", [gone()], dead, ping="exit 0\n")
    add("it answers at its SSH port", [gone(address="127.0.0.1")], dead)
    add("it refuses its SSH port", [gone(address=REFUSES)], dead)
    # Silent at its SSH port, and refusing the one nobody listens at.
    add("it refuses slurmd's port", [gone(port=1)], dead)
    add("it refuses node_exporter's port", [gone()], dead, cfg=config(exporter_port=1))
    add("it is silent at every port", [gone(port=port())], dead, cfg=config(exporter_port=port()))
    for number in (0, None):
        add(f"slurmd's port {number}", [gone(port=number)], dead)
    add("an address nobody may be asked at", [gone(address="224.0.0.1")], dead)
    add(
        "one way it could not be asked, another it answers",
        [gone(address="224.0.0.1")],
        dead,
        ping="exit 0\n",
    )
    begin = "PING n1 (127.0.0.2) 56(84) bytes of data."
    for name, said in {
        "nobody there": "From 127.0.0.1 icmp_seq=1 Destination Host Unreachable", "its own firewall's no": "From 127.0.0.2 icmp_seq=1 Packet filtered",
        "its own unreachable": "From 127.0.0.2 icmp_seq=1 Destination Host Unreachable", "a router's no": "From 10.0.0.1 icmp_seq=1 Packet filtered",
        "no way to its network": "From 10.0.0.1 icmp_seq=1 Destination Net Unreachable", "nobody there, then a loop": "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable\nFrom 10.0.0.1 icmp_seq=2 Time to live exceeded",
        "a line cut short": "From 10.0.0.1 icmp_seq=", "no number": "From 10.0.0.1 icmp_seq=x Packet filtered", "no words": "From 10.0.0.1 icmp_seq=1 ",
    }.items():  # fmt: skip
        add(
            f"a ping is told: {name}",
            [gone()],
            dead,
            ping=f"printf '%s\\n' '{begin}' '' {json.dumps(said)}; exit 1\n",
        )
        add(f"a ping is told, without its first line: {name}", [gone()], dead, ping=f"printf '%s\\n' {json.dumps(said)}; exit 1\n")  # fmt: skip
    six = "PING n1(n1 (2001:db8::7)) 56 data bytes\nFrom 2001:db8::7 icmp_seq=1 Destination unreachable: Port unreachable"
    add("a ping is told, of the sixth version", [gone()], dead, ping=f"echo {json.dumps(six)}; exit 1\n")
    add(
        "a ping that may not send",
        [gone()],
        dead,
        ping="echo 'ping: sendmsg: Operation not permitted' >&2; exit 1\n",
    )
    # In a network of its own, where one address is said to be no host.
    alone = ("/usr/bin/unshare", "-Urn", "/bin/sh", "-c", '/usr/sbin/ip link set lo up; /usr/sbin/ip route add unreachable 10.9.9.9; exec "$@"', "x")  # fmt: skip
    for name, said in {"the ping was told so too": "From 10.0.0.1 icmp_seq=1 Destination Host Unreachable", "the ping was not told": ""}.items():  # fmt: skip
        add(f"no route to the host, and {name}", [gone(address="10.9.9.9")], dead, ping=f"echo '{said}'; exit 1\n", through=alone)  # fmt: skip

    # For how long every look must have found it silent, and what begins the time anew.
    for ago in (0, 299, 300, 301):
        add(f"silent for {ago} s", [gone()], {"n1": kept(silent=NOW - ago)})
        add(f"silent for {ago} s, too often", [gone()], {"n1": kept(silent=NOW - ago, cycles=[NOW - 9000, NOW - 8000, NOW - 7000], last=NOW - 7000, total=3)})  # fmt: skip
    for name, at in {
        "never": None,
        "0": 0,
        "words": "x",
        "the future": NOW + 50,
        "a part of a second": NOW - 300.5,
    }.items():
        add(f"silent since {name}", [gone()], {"n1": kept(silent=at)})
    add("silent before, held by a person", [gone(reason="BIOS", by="root")], dead)
    add("silent before, cycled a while ago", [gone()], {"n1": kept(last=NOW - 60)})
    add("silent before, back again", [node("n1")], dead)
    at = {"set": True, "infinite": False}
    for name, told in {
        "a minute ago": {"slurmd_start_time": {**at, "number": NOW - 60}}, "the node, a minute ago": {"boot_time": {**at, "number": NOW - 60}}, "long ago": {"slurmd_start_time": {**at, "number": NOW - 9000}},
        "both": {"slurmd_start_time": {**at, "number": NOW - 700}, "boot_time": {**at, "number": NOW - 800}}, "in the future": {"slurmd_start_time": {**at, "number": NOW + 1}, "boot_time": {**at, "number": NOW}},
        "never": {"slurmd_start_time": {**at, "infinite": True, "number": NOW}}, "a plain number": {"slurmd_start_time": NOW - 650},
    }.items():  # fmt: skip
        add(f"slurmd registered: {name}", [gone(**told)], dead)
        add(f"slurmd registered: {name}, seen for the first time", [gone(**told)])

    add("no address, a name nobody knows", [gone(address="")], dead)
    add("no address, a name that answers", [gone("localhost", address="")], {"localhost": kept()}, cfg=config(targets={"localhost": bmc("l")}))  # fmt: skip
    for long in (63, 64):
        add(
            f"an address of {long} letters",
            [gone(address="a" * long + ".invalid")],
            dead,
            masks=UNNAMED if long > 63 else (HOLDS,),
        )
    add("an address that ends in a dot", [gone(address="127.0.0.1.")], dead)
    add("an address with an empty part", [gone(address="n1..x")], dead, masks=UNNAMED)
    # A ping that could not ask: a node whose SSH port is closed too is no dead one.
    for name, ping in {"knows no such name": "echo 'ping: n1: Name or service not known' >&2; exit 2\n", "says why on both": "echo out; echo err >&2; exit 2\n", "says it on stdout": "echo out; exit 2\n", "says nothing": "exit 3\n",
                       "may not run": "echo 'ping: socket: Operation not permitted' >&2; exit 126\n", "is killed": "kill -KILL $$\n", "says so though nobody answers": "echo 'From 10.0.0.1 Destination Host Unreachable'; exit 1\n"}.items():  # fmt: skip
        add(f"a ping that {name}", [gone(), gone("n2")], {"n1": kept(unpowered=5), "n2": kept()}, ping=ping)  # fmt: skip
        add(f"a ping that {name}, beside an open SSH port", [gone(address="127.0.0.1")], dead, ping=ping)
    for number in (0, 65535, 65536, 70000, -1, 10**30):
        add(f"port {number}", [gone(address="127.0.0.1")], dead, cfg=config(ssh_port=number))
        add(
            f"node_exporter's port {number}",
            [gone(address="127.0.0.1")],
            dead,
            cfg=config(exporter_port=number),
        )
    add("node_exporter's port in words", [gone()], dead, cfg=config(exporter_port="9100"))
    add("no ping here", [gone(address="127.0.0.1")], dead, fakes="slurm", env={"FIXTURES": "{dir}"})
    add("no ping and no BMC's client here", [gone()], dead, fakes="slurm", env={"FIXTURES": "{dir}"})
    add("a ping that hangs", [gone()], dead, ping="exec sleep 20\n", env={"JUDGE_PACE": "10"})
    for name, status in {
        "off": OFF, "ON": "echo 'CHASSIS POWER IS ON'\n", "on after a warning": "echo 'a warning'; " + ON, "on, then more": ON + "echo done\n", "nothing": "", "only blanks": "echo '  '\n",
        "an error": "echo 'Error: Unable to establish IPMI v2 / RMCP+ session' >&2; exit 1\n", "on with an error": ON + "exit 1\n", "an error in both": "echo out; echo err >&2; exit 1\n",
        "on in stderr": "echo 'Chassis Power is on' >&2\n", "a signal": "kill -KILL $$\n", "Korean": "echo '전원 on'\n", "a line of its own": "printf 'power\\non\\n'\n", "onn": "echo onn\n",
        "bytes": "printf '\\xff on\\n'\n",
    }.items():  # fmt: skip
        add(f"the BMC says {name}", [gone()], dead, status=status)
    add("a silent BMC", [gone()], dead, status="exec sleep 45\n", env={"JUDGE_PACE": "10"})
    add("a BMC silent at the cycle", [gone()], dead, cycle="exec sleep 45\n", env={"JUDGE_PACE": "10"})
    add(
        "Slurm refuses the state",
        [gone()],
        dead,
        update="echo 'slurm_update error: Invalid user id' >&2; exit 1",
    )
    add("Slurm refuses without a word", [gone()], dead, update="exit 1")
    add(
        "Slurm is silent at the state",
        [gone()],
        dead,
        update="exec sleep 5",
        env={"CLUSTER_TOOLS_TIMEOUT": "1"},
    )
    add("the BMC refuses the cycle", [gone()], dead, cycle="echo 'Set Chassis Power Control to Cycle failed: Command not supported' >&2; exit 1\n")  # fmt: skip
    add("the BMC refuses in two lines", [gone()], dead, cycle="echo one; echo two; exit 1\n")

    # Several at once.
    five = {f"n{i}": kept() for i in range(1, 6)}
    for count in (2, 3, 5):
        add(f"{count} at once", [gone(f"n{i}") for i in range(count, 0, -1)], five)
    add(
        "three at once, of which one answers", [gone("n1"), gone("n2", address="127.0.0.1"), gone("n3")], five
    )
    add(
        "two, one refused by Slurm",
        [gone("n1"), gone("n2")],
        five,
        update='case "$*" in *nodename=n1*) echo no >&2; exit 1;; esac',
    )
    add(
        "two, one refused by its BMC",
        [gone("n1"), gone("n2")],
        five,
        cycle='[ "$who" = bmc-n1 ] && { echo busy >&2; exit 1; }; echo ok\n',
    )
    add(
        "of every kind",
        [
            gone("n5"),
            gone("n4", "MAINTENANCE"),
            gone("n3", reason="x", by="a"),
            gone("n2", address="127.0.0.1"),
            node("n1"),
        ],
        five,
    )
    odd = ['q"uote', "back\\slash", "노드 1", "a\nb", "n10", "n9"]
    add(
        "odd names",
        [gone(n) for n in odd],
        {n: kept() for n in odd},
        cfg=config(targets={n: bmc(f"x{i}") for i, n in enumerate(odd)}, max_nodes=9),
    )
    grown = ["n10", "n9", "n2", "x"]
    add(
        "more gone at once than may be, of numbers that grow",
        [gone(n) for n in grown],
        {n: kept() for n in grown},
        cfg=config(targets={n: bmc(n) for n in grown}, max_nodes=2),
    )

    broken = {"files": {"site.json": "{"}, "env": {"CLUSTER_TOOLS_SITE": "{dir}/site.json"}}
    add("broken site facts, nobody gone", [node("n1")], **broken)
    add("broken site facts, one gone", [gone()], {"n1": kept()}, **broken)
    # The state it is given, and what it leaves when it cannot write it.
    for name, state in {
        "damaged": "{", "cut short": json.dumps({"nodes": dead})[:40], "empty": "", "a list": "[]", "nodes a list": '{"nodes": []}', "nodes null": '{"nodes": null}', "a node a list": '{"nodes": {"n1": []}}',
        "of nothing": '{"nodes": {"n1": {}}}', "with words for numbers": '{"nodes": {"n1": {"since": "1", "cycles": ["x", null, 5], "total": "2", "last": [], "unpowered": {}, "status": 3}}}',
        "with fractions": {"n1": kept(NOW - 4000.25, cycles=[NOW - 5000.5, NOW - 90000.5], total=2, last=1, unpowered=NOW - 9000.125)}, "without a total": {"n1": {"since": NOW - 700, "cycles": [NOW - 5000, NOW - 6000]}},
        "with a last of its own": {"n1": {"since": NOW - 700, "last": NOW - 100}}, "with an unknown status": {"n1": kept(status="due")}, "since 0": {"n1": kept(0)},
        "since the future": {"n1": kept(NOW + 5000)}, "cycled in the future": {"n1": kept(last=NOW + 5000, cycles=[NOW + 5000], total=1)}, "without power in the future": {"n1": kept(unpowered=NOW + 5)},
        "from before the clock was set": {"n1": kept(1000)}, "of no UTF-8": b"\xff", "of keys nobody reads": {"n1": {**kept(), "x": 1}, "n2": kept(), "n9": kept()},
    }.items():  # fmt: skip
        files = {"state/state.json": state} if isinstance(state, bytes) else None
        add(f"a state {name}", [gone()], None if files else state, files=files)
    for args in (RUN, (*RUN, "--dry-run"), ("publish", "config.json")):
        add(
            f"a state that cannot be read, {args}",
            [gone()],
            args=args,
            files={"state/state.json": unreadable},
        )
        add(f"a damaged state, {args}", [gone()], '{"nodes": ', args=args)
    add("a state since NaN", [gone()], '{"nodes": {"n1": {"since": NaN}}}', uncaught="node-recovery")
    add("a state since for ever", [gone()], '{"nodes": {"n1": {"since": -Infinity}}}')
    add("another run has the state for good", [gone()], **held_by_another("state/state.json.lock", 500))
    add("a state it cannot replace", [gone()], files={"state": shut_with(json.dumps({"nodes": dead}))})
    add("a state it cannot make", [gone()], files={"state": shut_with()})
    add("a state's directory that is a file", [gone()], files={"state": "x"})
    add("metrics it cannot write", [gone()], dead, files={"metrics": shut_with()})
    add("metrics in no directory", [gone()], dead, cfg=config(textfile="none/x.prom"))
    # A second run in the middle of the first, which waits for its turn; and runs that end early.
    for args in (RUN, (*RUN, "--dry-run")):
        add(
            f"a second run meanwhile: {' '.join(args)}",
            [gone()],
            dead,
            args=args,
            status=SECOND + ON,
            through=("bash", "-c", AGAIN, "x"),
        )
    ctrl_c = "kill -INT $PPID; exec sleep 5\n"
    # A question under way goes on to its end in the Python, and one handed in but not begun is asked
    # too; the Rust cuts off the one and leaves the other. So Ctrl-C comes once both nodes are asked,
    # and each question ends with an answer.
    answers = (
        "if mkdir one 2>/dev/null; then while [ ! -e both ]; do sleep 0.02; done; "
        "else : >both; kill -INT $PPID; fi; sleep 1; echo 'Chassis Power is on'; exit 0\n"
    )
    five = {f"n{i}": kept() for i in range(1, 6)}
    for name, how in {
        "at a ping": {"ping": answers},
        "at a BMC's status": {"status": answers},
        "at the state": {"update": ctrl_c},
        "at the cycle": {"cycle": ctrl_c},
    }.items():
        add(f"Ctrl-C {name}", [gone("n1"), gone("n2")], five, abrupt="Ctrl-C ends it", **how)
    killed = "killed on the way: what it leaves in the state is the case"
    add("killed before its BMC answers", [gone()], dead, cycle="kill -KILL $PPID\n", abrupt=killed)
    add("killed while Slurm sets the state", [gone()], dead, update="kill -KILL $PPID", abrupt=killed)
    add(
        "killed at the second of two",
        [gone("n1"), gone("n2")],
        {"n1": kept(), "n2": kept()},
        cycle='[ "$who" = bmc-n1 ] || kill -KILL $PPID\n',
        abrupt=killed,
    )
    add(
        "two, its state shut after the first",
        [gone("n1"), gone("n2")],
        {"n1": kept(), "n2": kept()},
        cycle="/usr/bin/chmod 500 state; echo ok\n",
    )

    # Slurm itself.
    add("no Slurm", '{"nodes": ', dead)
    add("no nodes", [], dead)
    add("no Slurm client", [gone()], dead, fakes="")
    broken = json.loads(slurm([gone()]))
    broken["nodes"][0].pop("reason")
    add("a node without its reason", json.dumps(broken), dead, abrupt="a node without its fields")

    # The words and the config.
    for args in (
        (),
        ("run",),
        ("look", "config.json"),
        (*RUN, "x"),
        ("--help",),
        ("--dry-run",),
        ("publish",),
    ):
        add(f"words: {' '.join(args) or 'none'}", [gone()], dead, args=args)
    add("publish", [gone()], {**five, "n1": kept(total=2, cycles=[NOW - 9000, NOW - 90000], last=NOW - 9000, status="capped")}, args=("publish", "config.json"))  # fmt: skip
    add("publish without a state", args=("publish", "config.json"))
    add("publish on report, no directory", args=("publish", "config.json"), cfg=config(mode="report"))
    for key, value in {
        "mode": "off", "after_seconds": 0, "cooldown_seconds": -1, "window_seconds": 0.0, "max_cycles": 0, "max_nodes": 0, "ssh_port": "22", "cipher_suite": True, "slurm_user": None, "targets": [],
        "textfile": 1, "state_file": None, "x": 1,
    }.items():  # fmt: skip
        add(f"config: {key} {value!r}", [gone()], dead, cfg=config(**{key: value}))
    for name, target in {"no password": {"address": "a", "user": "u"}, "an empty user": {**bmc("a"), "user": ""}, "a list": [], "a number": {**bmc("a"), "address": 5}}.items():  # fmt: skip
        add(
            f"config: a target with {name}",
            [gone()],
            dead,
            cfg=config(targets={"n1": bmc("n1"), "n2": target}),
        )
    add(
        "config: fractions",
        [gone()],
        {"n1": kept(NOW - 10)},
        cfg=config(after_seconds=0.5, cooldown_seconds=1e3, window_seconds=5400),
    )
    add("config: no JSON", [gone()], dead, cfg="{")
    add("config: none", [gone()], dead, args=("run", "none.json"))
    for seed in range(60):
        many_looks(add, seed)
    return sorted(out, key=lambda case: "silent" in case.name)


def many_looks(add, seed):
    """Some fourteen looks in a row at nodes with a life of their own."""
    r = random.Random(seed)
    cfg = config(max_nodes=r.choice((1, 2, 3)), after_seconds=r.choice((60, 600)), cooldown_seconds=r.choice((300, 1800)), max_cycles=r.choice((1, 2, 3)), window_seconds=r.choice((7200, 86400)),
                 mode=r.choice(("enforce", "enforce", "enforce", "report")))  # fmt: skip
    now, dead, reasons = NOW, set(), {}
    files, names = {"now": str(NOW)}, list(cfg["targets"])
    for i in range(14):
        # The clock goes on, a little or long, and now and then it jumps back or far ahead.
        now += (
            r.choice((60, 60, 300, 600, 1800, 4000, 30000))
            if r.random() < 0.9
            else r.choice((-7200, -100, 10**6))
        )
        dead ^= {n for n in names if r.random() < (0.12 if n in dead else 0.25)}
        for n in names:
            if r.random() < 0.15:
                reasons[n] = r.choice((("", ""), ("Not responding", "slurm"), ("disk", "root"), ("disk : Not responding", "slurm"), ("node-recovery: power cycle: x", "root")))  # fmt: skip
        nodes = []
        for n in names:
            reason, by = reasons.get(n, ("", ""))
            flags = (("NOT_RESPONDING",) if n in dead else ()) + (
                ("MAINTENANCE",) if r.random() < 0.05 else ()
            )
            nodes.append(
                node(
                    n,
                    *flags,
                    reason=reason,
                    by=by,
                    address=r.choice(("127.0.0.1", REFUSES)) if r.random() < 0.08 else SILENT,
                )
            )
        power = {n: r.choices(("on", "off", "error"), (12, 1, 1))[0] for n in names}
        files[f"rounds/{i:02}"] = (f"echo {now} >now\n" + "cat >nodes.json <<'END'\n" + slurm(nodes) + "\nEND\n"
                                   + "".join(f"echo {p} >power-bmc-{n}\n" for n, p in power.items()))  # fmt: skip
    status = 'p=$(<"power-$who"); [ "$p" = error ] && { echo "no session" >&2; exit 1; }; echo "Chassis Power is $p"\n'
    add(f"many looks, {seed}", cfg=cfg, status=status, cycle=r.choice(("echo ok\n", "echo ok\n", "echo busy >&2; exit 1\n")), files=files,
        through=("bash", "-c", ROUNDS, "x"), env={"JUDGE_NOW": "{dir}/now"}, together=True)  # fmt: skip


BREAKS = [
    ("node_recovery", 'if s == "due"), key=order.host)', 'if s == "due"))'),
    ("node_recovery", "sorted(found.items(), key=lambda r: order.host(r[0]))", "sorted(found.items())"),
    ("node_recovery", 'if now - rec["since"] < cfg["after_seconds"]:', 'if now - rec["since"] <= cfg["after_seconds"]:'),
    ("node_recovery", 'max(rec["since"] or now, registered(node, now))', "now"),
    ("node_recovery", 'max(rec["since"] or now, registered(node, now))', 'rec["since"] or now'),
    ("node_recovery", '("boot_time", "slurmd_start_time")', '("boot_time",)'),
    ("node_recovery", '("boot_time", "slurmd_start_time")', '("slurmd_start_time",)'),
    ("node_recovery", "for t in told if t <= now", "for t in told"),
    ("node_recovery", 'rec["since"], rec["silent"], rec["status"] = None, None, ""', 'rec["silent"], rec["status"] = None, ""'),
    ("node_recovery", 'rec["since"], rec["silent"], rec["status"] = None, None, ""', 'rec["since"], rec["status"] = None, ""'),
    ("node_recovery", 'rec["silent"], rec["status"] = None, ""\n            continue\n        status', 'rec["status"] = ""\n            continue\n        status'),
    ("node_recovery", '        if status:\n            rec["silent"] = None\n', "        if status:\n            pass\n"),
    ("node_recovery", '    if alive is not False or not power:\n        rec["silent"] = None\n', ""),
    ("node_recovery", 'rec["silent"] = rec["silent"] or now', 'rec["silent"] = now'),
    ("node_recovery", 'if now - rec["silent"] < HUNG_SECONDS:', 'if now - rec["silent"] <= HUNG_SECONDS:'),
    ("node_recovery", "REFUSALS = (errno.ECONNREFUSED,", "REFUSALS = ("),
    ("node_recovery", "if asked and sender == asked[1]:", "if False:"),
    ("node_recovery", 'if said != "Destination Host Unreachable":', "if False:"),
    ("node_recovery", "        nobody = NOWHERE\n", ""),
    ("node_recovery", "if code != PING_NO_REPLY or err:", "if code != PING_NO_REPLY:"),
    ("node_recovery", "elif why == NOWHERE != seen:", "elif False:"),
    ("node_recovery", "elif why == NOWHERE != seen:", "elif why == NOWHERE:"),
    ("node_recovery", '[cfg["ssh_port"], node.get("port"), cfg.get("exporter_port")]', '[cfg["ssh_port"], node.get("port")]'),
    ("node_recovery", '[cfg["ssh_port"], node.get("port"), cfg.get("exporter_port")]', '[cfg["ssh_port"], cfg.get("exporter_port")]'),
    ("node_recovery", 'if not status and rec["last"] and now - rec["last"]', 'if not status and rec["last"] and now - rec["last"] - 1'),
    ("node_recovery", 'rec["unpowered"] = now\n', "pass\n"),
    ("node_recovery", 'if now - rec["unpowered"] < cfg["cooldown_seconds"]:', "if False:"),
    ("node_recovery", '>= cfg["max_cycles"]:', '> cfg["max_cycles"]:'),
    ("node_recovery", 'if len(due) > cfg["max_nodes"]:', 'if len(due) >= cfg["max_nodes"]:'),
    ("node_recovery", '"POWERING_UP")', '"POWERING_UPP")'),
    ("node_recovery", "and not vocab.node_reason_joined(said)", ""),
    ("node_recovery", "if reason.startswith(CAPPED):", "if reason == CAPPED:"),
    ("node_recovery", 'if words[-1:] == ["on"]:', 'if "on" in words:'),
    ("node_recovery", 'if k not in ("IPMI_PASSWORD", "IPMITOOL_PASSWORD")', 'if k != "IPMI_PASSWORD"'),
    ("node_recovery", 'env["IPMI_PASSWORD"] = target["password"]', 'env["IPMI_PASSWORD"] = target["password"].strip("x")'),
    ("node_recovery", "acting = enforcement.acts(cfg[\"mode\"]) and not dry_run", "acting = enforcement.acts(cfg[\"mode\"])"),
    ("node_recovery", '{e}")\n                continue\n            ok, text', '{e}")\n            ok, text'),
    ("node_recovery", "            if save:\n                save()\n", ""),
    ("node_recovery", 'rec["cycles"], rec["last"] = before', "pass"),
    ("node_recovery", '[*rec["cycles"], int(now)], int(now)', '[*rec["cycles"], int(now)], rec["last"]'),
    ("node_recovery", 'with alone(cfg["state_file"], "node-recovery", STATE_WAIT):', "if True:"),
    ("node_recovery", "STATE_WAIT = 60", "STATE_WAIT = 6"),
    ("files", "if not taken(lock, wait):", "if False:"),
    ("node_recovery", "    if dry_run:\n        return one_run", "    if False:\n        return one_run"),
    ("node_recovery", '[*rec["cycles"], int(now)]', '[*rec["cycles"], now]'),
    ("node_recovery", "return [t for t in cycles if now - t < window]", "return [t for t in cycles if 0 <= now - t < window]"),
    ("node_recovery", "if not dry_run:\n        keep", "if True:\n        keep"),
    ("node_recovery", "indent=1, sort_keys=True), mode=0o600", "indent=1, sort_keys=True)"),
    ("node_recovery", "if code == PING_REPLY:", "if code == PING_NO_REPLY:"),
    ("node_recovery", 'return (None, "; ".join(unasked)) if unasked else (False, "")', 'return False, ""'),
    ("node_recovery", "err or out or f", "out or err or f"),
    ("node_recovery", "if not 0 < cfg.get(key, 1) < 65536:", "if not 0 <= cfg.get(key, 1) < 65536:"),
    ("node_recovery", "if not 0 < cfg.get(key, 1) < 65536:", "if not 0 < cfg.get(key, 1) <= 65536:"),
    ("node_recovery", 'for key in ("ssh_port", "exporter_port"):', 'for key in ("ssh_port",):'),
    ("node_recovery", 'unasked = [seen] if alive is None else []', "unasked = []"),
    ("node_recovery", "if alive is False and not power:", "if not alive and not power:"),
    ("node_recovery", 'with connect((place, port), timeout=TCP_SECONDS):\n                return True, ""', 'with connect((place, port), timeout=TCP_SECONDS):\n                return False, ""'),
    ("node_recovery", 'node.get("address") or name', "name"),
    ("node_recovery", "return code == 0, (out or err).strip()", "return code == 0, (err or out).strip()"),
    ("node_recovery", 'if acting and not (node.get("reason") or "").startswith(CAPPED):', "if acting:"),
    ("node_recovery", "holding=not dry_run", "holding=True"),
]  # fmt: skip
