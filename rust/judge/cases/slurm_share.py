"""slurm_share started by its socket (judge/activate.py), asked by clients who come one after
another or all at once, over a Slurm that answers, fails, is silent or shows each person their
own. What each client was answered is in answers/N, and how often Slurm was read in the calls."""

import json
import sys
from pathlib import Path

from judge import Case

ACTIVATE = str(Path(__file__).resolve().parents[1] / "activate.py")
NODES = '{"nodes": [], "note": "가\\u00e9"}\n'
CONFIG = "Configuration data as of 2026-12-26T07:46:40\nClusterName             = c\nPrivateData             = %s\nPriorityType            = priority/multifactor\n"
SCONTROL = """case "$*" in
"show config") cat config; exit "$(<config-status)" ;;
*) %s
   printf '%%s\\n' "$*" "{$(<"replies/scontrol.count")}"; cat nodes ;;
esac
"""
LARGE = "printf 'x%.0s' {1..400000};"
QUICK = ("--max-age", "0.7", "--idle", "1.6")
# Where one client comes after another: a busy host may hold either up for a second or two.
CALM = ("--max-age", "4", "--idle", "7")


def cases():
    out = []

    def add(name, plan, args=QUICK, private="none", read=":", config=None, status="0", **kw):
        files = {"plan.json": json.dumps(plan), "nodes": NODES, "config": CONFIG % private if config is None else config, "config-status": status,
                 "replies/scontrol": SCONTROL % read}  # fmt: skip
        through = (sys.executable, "-I", "-B", ACTIVATE, "plan.json")
        out.append(
            Case(name, "slurm_share", args, files=files, **{"fakes": "operations", "through": through, **kw})
        )

    def at(*times, say="nodes\n", **kw):
        return [{"at": t, "say": say, **kw} for t in times]

    def turns(*said, wait=0):
        """Clients who come one after the other, WAIT seconds after the one before was answered."""
        return [{"at": wait if i else 0, "say": say, "after": i > 0} for i, say in enumerate(said)]

    n, j, p = "nodes\n", "jobs\n", "partitions\n"
    add("nobody asks", [])
    add("one", at(0))
    add("again while it is fresh", turns(n, n), CALM)
    add("again once it is old", [*turns(n, n), {"at": 4.2, "say": n, "after": True}], CALM)
    add("each kind", turns(n, j, p, n), CALM)
    add("many at once", at(*[0.1] * 12), read="sleep 0.4")
    add("many at once of a Slurm that fails", at(*[0.1] * 12), read="sleep 0.4; echo 'slurm_load_node error: Unable to contact slurm controller' >&2; exit 1;")  # fmt: skip
    add("asked again while another is answered", at(0) + at(0.2, say="qos\n"), read="sleep 0.5")
    add("answered though nobody asks meanwhile", at(0), ("--max-age", "1", "--idle", "0.4"), read="sleep 1.3")
    add("kept alive by those who ask", turns(n, n, n, wait=2.5), ("--max-age", "2", "--idle", "4"))
    add("nothing kept", turns(n, n), ("--max-age", "0", "--idle", "4"))
    add("less than nothing kept", turns(n, n), ("--max-age=-1", "--idle", "4"))
    add("kept for ever", turns(n, n, wait=0.5), ("--max-age", "inf", "--idle", "4"))
    add("no number of seconds", turns(n, n), ("--max-age", "nan", "--idle", "4"))
    add("no patience", at(0.6), ("--max-age", "1", "--idle", "0"))
    add("less than no patience", at(0.6), ("--max-age", "1", "--idle=-3"))
    for name, said in {
        "a kind of its own": "qos\n", "the config": "config\n", "nothing": "\n", "blanks": " \t \n", "blanks around": "  nodes \r\n", "two words": "nodes gpu1\n", "capitals": "NODES\n",
        "quotes": "it's\n", "bytes": "n\xffd\xc3\xa9s\n", "control characters": "a\x00b\x1b[0m\x7f\n", "sixty-four": "x" * 64 + "\n", "more than it reads": "nodes" + " " * 59 + "x" * 50 + "\n",
        "two lines": "nodes\njobs\n",
    }.items():  # fmt: skip
        add(f"asked for {name}", at(0, say=said))
    add("asked without an end of line", at(0, say="nodes", end=True))
    add("asked for nothing at all", at(0, say="", end=True))
    add("a client that is slow", at(0, wait=0.8) + at(0.2))
    # Another is answered meanwhile, but the program does not leave before the last has left.
    add(
        "a client that says nothing for a while",
        [{"at": 0, "hold": 3.5}, *at(0.3)],
        ("--max-age", "1", "--idle", "1"),
    )
    add(
        "a client that never says a word", [{"at": 0, "hold": 9}, *at(0.3)], ("--max-age", "1", "--idle", "1")
    )
    add("a client that trickles", [{"at": 0, "trickle": 9}, *at(0.3)], ("--max-age", "1", "--idle", "1"))
    add(
        "a client that never reads its answer",
        [{"at": 0, "say": "nodes\n", "deaf": 9}, *at(0.6)],
        ("--max-age", "3", "--idle", "1"),
        read=LARGE,
    )
    add("a client that leaves", at(0, leave=True) + at(0.8), read="sleep 0.4")

    for private in ("jobs", "nodes", "partitions", "jobs,usage", " Usage , NODES", "usage,accounts", "users", "NONE", "", "cloud,events", "job s"):  # fmt: skip
        add(f"PrivateData {private!r}", turns(n, j), CALM, private=private)
    add("no PrivateData", at(0), config="ClusterName = c\n")
    add("another's PrivateData", at(0), config="XPrivateData = jobs\n PrivateData = jobs\n")
    add("PrivateData without a value at the end", at(0), config="PrivateData =")
    add("PrivateData without a value, a flag below", at(0), config="PrivateData =\n  jobs\n")
    add("PrivateData twice", at(0), config="PrivateData=none\nPrivateData=jobs\n")
    add("an empty config", at(0), config="")
    fresh_then_old = [*turns(n, n), {"at": 4.2, "say": n, "after": True}]
    add("a config that fails", fresh_then_old, CALM, config="", status="1")
    fails = "echo 'slurm_load_node error: Unable to contact slurm controller' >&2; exit 1;"
    add("a Slurm that fails", fresh_then_old, CALM, read=fails)
    add("a Slurm that fails without a word", at(0), read="exit 5;")
    add("a Slurm that fails in Korean", at(0), read="printf '제어기 응답 없음\\nx' >&2; exit 5;")
    add("a silent Slurm", turns(n, n), CALM, read="exec sleep 9;", env={"CLUSTER_TOOLS_TIMEOUT": "1"})
    add("no Slurm client", at(0), fakes="")
    add("the socket is not Slurm's", at(0), read='[ ! -e /proc/self/fd/3 ] || echo "$*" >>holds;')
    add("bytes of no text", at(0), read="printf 'a\\xff\\r\\nb\\r';")
    add(
        "a large reply",
        at(*[0.1] * 4),
        read=LARGE,
        args=("--max-age", "3", "--idle", "2"),
    )

    for args in ((), ("--help",), ("-h",), ("--max-age",), ("--max-age", "x"), ("--max-age", "1", "--idle", ""), ("--max-age", "1", "x"), ("--max", "1"), ("--idle", "5"), ("--max-age", " 1_0 "), ("--max-age", "1")):  # fmt: skip
        add(f"by hand: {' '.join(args) or 'no words'}", [], args, through=())
    add("by hand, narrow", [], ("--help",), through=(), env={"COLUMNS": "40"})
    for name, env in {"two sockets": {"LISTEN_FDS": "2", "LISTEN_PID": "1"}, "another's": {"LISTEN_FDS": "1", "LISTEN_PID": "1"}, "no pid": {"LISTEN_FDS": "1"}}.items():  # fmt: skip
        add(f"by hand, sockets of {name}", [], through=(), env=env)
    own = 'export LISTEN_FDS=1 LISTEN_PID=$$; exec "$@"'
    add(
        "a socket that is none", [], through=("bash", "-c", own + " 3<plan.json", "x"), uncaught="slurm-share"
    )
    add("a socket that is not there", [], through=("bash", "-c", own + " 3<&-", "x"), uncaught="slurm-share")
    return out


BREAKS = [
    ("slurm_share", "CONFIG_AGE = 300", "CONFIG_AGE = 0"),
    ("slurm_share", 'PRIVATE_FLAGS = {"jobs", "nodes", "partitions"}', 'PRIVATE_FLAGS = {"jobs", "nodes"}'),
    ("slurm_share", "f.strip().lower()", "f.strip()"),
    ("slurm_share", "if hit and self.clock() - hit[0] < hit[1]:", "if hit:"),
    ("slurm_share", "        with self.locks[kind]:\n            hit", "        if True:\n            hit"),
    ("slurm_share", "self.last[kind] = (self.clock(), holds, value)", "self.last[kind] = (self.clock(), 0, value)"),
    ("slurm_share", 'return f"error {e}\\n".encode(), self.max_age\n\n    def answer', 'return f"error {e}\\n".encode(), 0\n\n    def answer'),
    ("slurm_share", "if isinstance(flags, bytes):\n            return flags", "if isinstance(flags, bytes):\n            flags = set()"),
    ("slurm_share", '[0][:64]', "[0]"),
    ("slurm_share", "            left = until - time.monotonic()\n", "            left = self.timeout\n"),
    ("slurm_share", '.decode("ascii", "replace").strip()', '.decode("ascii", "replace")'),
    ("slurm_share", "while not server.timed_out:", "if True:"),
    ("slurm_share", "    server.server_close()", "    os._exit(0)"),
    ("slurm_share", "CLIENT_SECONDS = 5", "CLIENT_SECONDS = 50"),
    ("slurm_share", "        except OSError:", "        except TimeoutError:"),
    ("slurm_share", 'if kind not in slurm.SHARED:', "if kind not in slurm.QUERIES:"),
    ("slurm_share", 'or os.environ.get("LISTEN_PID") != str(os.getpid())', ""),
    ("slurm_share", "re.M)", "0)"),
    ("slurm_share", "=[ \\t]*(", "=\\s*("),
]  # fmt: skip
