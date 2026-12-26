"""failover_lease against a database and a systemctl that do what each case says: who is said to
hold the lease at each round, a database that fails, is silent or answers nonsense, a target
that does not start or stop, and stops at any point. What each was asked, in order, is in the
file `log`."""

import json
import random

from judge import NOW, Case

ME, OTHER = "host-b", "host-a"
CONFIG = {"host": ME, "place": 1, "ttl": 30, "interval": 0, "target": "deepops-primary.target",
          "database": "lease", "socket": "/run/mysqld/mysqld.sock", "textfile": "metrics/failover_lease.prom"}  # fmt: skip
SCHEMA = 3  # the statements that come before the first round
LOG = "{ printf '%s: ' \"$me\"; cat; } >>log\n"
STOP = "kill -TERM $PPID\n"


def held(holder, left):
    """The answer that HOLDER has the lease for LEFT milliseconds yet."""
    return f"printf '%s\\t%s\\n' {holder.encode().hex().upper()!r} {left}\n"


MINE, THEIRS, NOBODY = held(ME, 30000), held(OTHER, 30000), held("", 0)
GONE = 'echo "ERROR 2002 (HY000): Can\'t connect to local server through socket" >&2; exit 1\n'


def cases():
    out = []

    def add(name, args, config=None, replies=None, **kw):
        files = {"log": "", "replies/systemctl": 'echo "systemctl $*" >>log\n', **(replies or {}), **kw.pop("files", {})}  # fmt: skip
        config = CONFIG if config is None else config
        files["lease.json"] = config if isinstance(config, (str, bytes)) else json.dumps(config)
        out.append(Case(name, "failover_lease", args, files=files, fakes="operations", **kw))

    def run(name, *rounds, config=None, last=NOBODY, replies=None, **kw):
        """The daemon through ROUNDS, a reply of the database each, then ended by SIGTERM."""
        said = {"replies/mariadb": LOG + STOP + last}
        said.update({f"replies/mariadb.{i}": LOG for i in range(1, SCHEMA + 1)})
        said.update({f"replies/mariadb.{SCHEMA + i}": LOG + r for i, r in enumerate(rounds, 1)})
        add(f"run: {name}", ("run", "lease.json"), config, {**said, **(replies or {})}, **kw)

    run("nobody's, mine, mine, theirs, mine", NOBODY, MINE, MINE, THEIRS, MINE)
    run("theirs all along", THEIRS, THEIRS)
    run("mine at the end", MINE, last=MINE)
    run("mine from the first and lost at once", MINE, NOBODY, MINE, NOBODY)
    run("stopped in the round that takes it", last=MINE)
    run("another place and time", MINE, config={**CONFIG, "place": 0, "ttl": 90, "host": "it's 호스트\\"},
        last=held("it's 호스트\\", 5000))  # fmt: skip
    run("a holder of another case", held(ME.upper(), 30000))
    run("no textfile", MINE, config={k: v for k, v in CONFIG.items() if k != "textfile"})
    run("an empty textfile", MINE, config={**CONFIG, "textfile": ""})
    run("a textfile in a directory not there yet", MINE, config={**CONFIG, "textfile": "a/b/c.prom"})
    run("left alone where nothing is left", held(ME, 0), held(ME, 1))
    run("a database that fails before it was held", GONE, GONE)
    run("a database that fails while it is held", MINE, GONE, GONE, last=GONE)
    run("a database that fails with no word", MINE, "exit 7\n", "kill -KILL $$\n", "echo x; exit 1\n")
    for name, answer in {
        "nothing": "", "an empty line": "echo\n", "one column": "echo 41\n", "three columns": "printf '41\\t1\\t1\\n'\n", "no hex": "printf 'zz\\t100\\n'\n",
        "half a byte": "printf '414\\t100\\n'\n", "no text": "printf 'FF\\t100\\n'\n", "no number": "printf '41\\tNULL\\n'\n", "a fraction": "printf '41\\t1.5\\n'\n",
        "a number in words": f"printf '%s\\t 30_000 \\n' {ME.encode().hex()}\n", "less than nothing": held(ME, -5), "hex in parts": "printf '68 6f 73 74 2d 62\\t9000\\n'\n",
        "a warning first": "echo 'a warning'; " + MINE, "a word after": MINE + "echo done\n", "bytes": "printf '\\xff\\t\\xfe\\n'\n",
    }.items():  # fmt: skip
        run(f"an answer of {name}", answer, MINE, answer, THEIRS, answer)

    # In real seconds: two intervals are kept back, and what was held lasts until then.
    slow = {**CONFIG, "ttl": 4, "interval": 1}
    run("the lease kept back by two intervals", held(ME, 2000), held(ME, 1999), held(ME, 3600), config=slow)
    run(
        "held until its end while the database fails",
        held(ME, 4500),
        GONE,
        GONE,
        GONE,
        config=slow,
        last=GONE,
    )
    run("held until its end while the answers are nonsense", held(ME, 3500), "echo\n", "echo\n", config=slow)
    run("a slow answer counts from when it was asked", "sleep 1.5\n" + held(ME, 3300), config=slow)
    run("a slow answer that leaves some", "sleep 0.3\n" + held(ME, 9000), config=slow)
    run("renewed again and again", held(ME, 4000), held(ME, 4000), held(ME, 4000), config=slow, last=held(ME, 4000))  # fmt: skip
    # Whoever stops the services so long after says so: the wait ends with the lease, not with the
    # client's own time.
    late = "/usr/bin/setsid bash -c 'sleep 14; : >late' </dev/null >/dev/null 2>&1 &\nexec sleep 40\n"
    told = {"replies/systemctl": 'echo "systemctl $*$([ -e late ] && echo ", late")" >>log\n'}
    run("a silent database, waited for until the deadline", held(ME, 5000), late, config=slow, replies=told)
    run("a silent database, waited for a second at least", held(ME, 3300), "exec sleep 40\n", config=slow)
    run("a database that takes long to take it", NOBODY, "sleep 4\n" + held(ME, 9000), config=slow)
    run("a silent database", MINE, "exec sleep 40\n", config={**CONFIG, "interval": 5, "ttl": 20}, env={"JUDGE_PACE": "10"})  # fmt: skip
    run("stopped in the middle of a wait", MINE, STOP + MINE, config=slow)

    # Hours of it at the role's own times, the seconds passing at once (judge/clock.c): `log` has
    # when each thing was done.
    for seed in range(60):
        r = random.Random(seed)
        dated = 'echo "$(<now)" >>log\n'
        # What is left is never near a whole number of seconds, where the time the runs take would tell.
        kinds = (*[lambda: held(ME, r.choice((500, 7500, 9500, 10500, 12500, 14500, 15500, 19500, 24500, 29500)))] * 6, lambda: THEIRS, lambda: NOBODY, lambda: GONE, lambda: GONE, lambda: "echo\n")  # fmt: skip
        rounds = []
        while len(rounds) < 60:
            rounds += [r.choice(kinds)()] * r.choice((1, 1, 2, 3, 6))
        run(f"many rounds, {seed}", *(dated + answer for answer in rounds), config={**CONFIG, "interval": r.choice((5, 5, 3)), "place": r.randint(0, 2)}, last=r.choice((MINE, THEIRS)),
            replies={"replies/systemctl": 'echo "$(<now) systemctl $*" >>log\n'}, files={"now": str(NOW)}, env={"JUDGE_NOW": "{dir}/now"})  # fmt: skip

    # The metrics as each round finds them, five seconds after the one before: when the lease was
    # last seen held, and that they are written each minute while nothing changes.
    def watched(name, *rounds, config=None, **kw):
        shows = 'echo "$(<now)" >>log\ncat metrics/failover_lease.prom >>log 2>/dev/null\n'
        run(f"the metrics, {name}", *(shows + answer for answer in rounds), config={**CONFIG, "interval": 5, **(config or {})}, last=shows + kw.pop("last", NOBODY),
            files={"now": str(NOW), **kw.pop("files", {})}, env={"JUDGE_NOW": "{dir}/now"}, **kw)  # fmt: skip

    watched("standing by", *[THEIRS] * 30, last=THEIRS)
    watched(
        "standing by, a minute no multiple of the rounds", *[THEIRS] * 24, config={"interval": 7}, last=THEIRS
    )
    watched("holding", *[MINE] * 30, last=MINE)
    watched("nobody ever", *[NOBODY] * 26)
    watched("held by another, then by nobody", *[THEIRS] * 3, *[NOBODY] * 26)
    watched("held by another, then no database", *[THEIRS] * 3, *[GONE] * 26, last=GONE)
    watched("held by this one, then no database", *[MINE] * 3, *[GONE] * 26, last=GONE)
    watched("held by another, then nonsense", *[THEIRS] * 3, *["echo\n"] * 26)
    watched("held with nothing left of it", held(ME, 9000), *[held(OTHER, 0)] * 26)
    watched("held with too little left to take", *[held(ME, 9000)] * 26)
    watched("nobody, with time left", *[held("", 5000)] * 14)
    watched(
        "taken and lost within a minute", THEIRS, THEIRS, MINE, MINE, THEIRS, THEIRS, MINE, NOBODY, NOBODY
    )
    watched("a file that cannot be written", *[THEIRS] * 13, *[MINE] * 14, files={"metrics": "a file"})
    watched("a file that can be written again", THEIRS, MINE, "rm metrics\n" + THEIRS, *[THEIRS] * 3, files={"metrics": "a file"})  # fmt: skip
    watched("a target that does not stop", MINE, THEIRS, replies={"replies/systemctl.3": 'echo "systemctl $*" >>log\nexit 3\n'}, uncaught="failover-lease")  # fmt: skip

    # A target that does not do as it is told.
    word = 'echo "systemctl $*" >>log\n'
    fails = word + "echo 'Job for x failed.' >&2; exit 3\n"
    gone = {"uncaught": "failover-lease"}
    run("a target that does not start", NOBODY, MINE, replies={"replies/systemctl.3": fails}, **gone)
    run("a target that does not start at first", MINE, replies={"replies/systemctl.2": fails}, **gone)
    run("a target that never starts or stops", replies={"replies/systemctl": fails}, last=MINE, **gone)
    run("a target that does not stop when it is lost", MINE, THEIRS, replies={"replies/systemctl.3": fails}, **gone)  # fmt: skip
    run("a target that never stops", MINE, THEIRS, replies={"replies/systemctl.1": word, "replies/systemctl.2": word, "replies/systemctl": fails}, **gone)  # fmt: skip
    run(
        "a target that does not stop at the end",
        MINE,
        last=MINE,
        replies={"replies/systemctl.3": fails},
        **gone,
    )
    run("a target that does not stop at the start", MINE, replies={"replies/systemctl.1": fails}, **gone)
    run("a target killed", MINE, replies={"replies/systemctl.2": word + "kill -TERM $$\n"}, **gone)
    run("a textfile that cannot be written", MINE, files={"metrics": "a file"})
    run("the stop asked for again while it stops", MINE, last=MINE, replies={"replies/systemctl.3": word + STOP + STOP})  # fmt: skip
    run("ended by Ctrl-C", MINE, "kill -INT $PPID; sleep 0.2\n" + MINE, last=MINE,
        masks=((r"(?s)Traceback .*\nKeyboardInterrupt\n", "", "where Ctrl-C found the Python"),), abrupt="Ctrl-C ends it")  # fmt: skip
    add("run: no database at first", ("run", "lease.json"), None, {"replies/mariadb": LOG + GONE}, **gone)
    add("run: a schema refused", ("run", "lease.json"), None,
        {"replies/mariadb": LOG, "replies/mariadb.3": LOG + "echo ' refused ' >&2; exit 1\n"}, **gone)  # fmt: skip
    add("run: ended by a signal before the first round", ("run", "lease.json"), None, {"replies/mariadb": LOG + STOP + MINE}, abrupt="ended by SIGTERM")  # fmt: skip

    def status(name, answer, **kw):
        add(f"status: {name}", ("status", "lease.json"), None, {"replies/mariadb": LOG + answer}, **kw)

    for left in (30000, 0, 1, 499, 500, 1500, 2500, 3500, 999999999):
        status(f"{left} ms left", held(ME, left))
    status("nobody", NOBODY)
    status("nobody, with time left", held("", 5000))
    status("a Korean name", held("서버 1", 7000))
    status("no database", GONE)
    status("a failure without a word", "exit 4\n")
    status("a failure of blanks", "echo ' ' >&2; exit 4\n")
    status("a client that is killed", "kill -KILL $$\n")
    status("a silent database", "exec sleep 40\n", env={"JUDGE_PACE": "10"})
    status("no row", "", **gone)
    status("one column", "echo 41\n", **gone)
    status("three columns", "printf '41\\t1\\t1\\n'\n", **gone)
    status("no number", "printf '41\\tNULL\\n'\n", **gone)
    status("no hex", "printf 'zz\\t1\\n'\n", **gone)
    status("hex that ends early", "printf '4142434\\t1\\n'\n", **gone)
    out.append(Case("status: no client", "failover_lease", ("status", "lease.json"), files={"lease.json": json.dumps(CONFIG)}, fakes=""))  # fmt: skip

    for args in ((), ("-h",), ("--help",), ("run",), ("stop", "lease.json"), ("status", "lease.json", "x"), ("--x",), ("run", "-c", "lease.json")):  # fmt: skip
        add(f"words: {' '.join(args) or 'none'}", args)
        add(f"words, narrow: {' '.join(args) or 'none'}", args, env={"COLUMNS": "50"})
    for key in ("host", "place", "ttl", "interval", "target", "database", "socket"):
        add(f"config: no {key}", ("status", "lease.json"), {k: v for k, v in CONFIG.items() if k != key})
    for name, config in {
        "a ttl too short": {**CONFIG, "interval": 5, "ttl": 19}, "just long enough": {**CONFIG, "interval": 5, "ttl": 20}, "numbers in text": {**CONFIG, "interval": "5", "ttl": " 60 "},
        "fractions": {**CONFIG, "interval": 5.9, "ttl": 20.9, "place": 1.7}, "a list": [], "a text": '"x"',
        "keys nobody reads": {**CONFIG, "x": 1},
    }.items():  # fmt: skip
        add(f"config: {name}", ("status", "lease.json"), config, {"replies/mariadb": LOG + MINE})
    add("config: no file", ("status", "none.json"), **gone)
    add("config: no JSON", ("status", "lease.json"), "{", **gone)
    add("config: a number in words", ("status", "lease.json"), {**CONFIG, "ttl": "soon"}, **gone)
    add("config: a fraction in text", ("status", "lease.json"), {**CONFIG, "ttl": "1.5"}, **gone)
    # Those that wait half a minute last: a proof has mostly caught its break by then.
    return sorted(out, key=lambda case: "silent" in case.name)


BREAKS = [
    ("failover_lease", "MARGIN = 2", "MARGIN = 1"),
    ("failover_lease", "self.deadline = asked + left - margin", "self.deadline = self.clock() + left - margin"),
    ("failover_lease", "return self.clock() < self.deadline", "return self.deadline > 0"),
    ("failover_lease", 'if holder == cfg["host"] and left', "if holder and left"),
    ("failover_lease", "WHERE place < {int(place)} AND", "WHERE place <= {int(place)} AND"),
    ("failover_lease", "AND (holder = {me} OR until <= NOW(3)) AND NOT {before}", "AND (holder = {me} OR until <= NOW(3))"),
    ("failover_lease", "except (mariadb.Error, ValueError, IndexError):", "except mariadb.Error:"),
    ("failover_lease", "return self.holding()\n        self.held", "self.deadline = 0.0\n            return False\n        self.held"),
    ("failover_lease", "            self.held = False\n", ""),
    ("failover_lease", "self.held = bool(holder) and left > 0", "self.held = bool(holder)"),
    ("failover_lease", "self.held = bool(holder) and left > 0", "self.held = left > 0"),
    ("failover_lease", "self.held = bool(holder) and left > 0", 'self.held = holder == cfg["host"] and left > 0'),
    ("failover_lease", "seen = now() if lease.held else seen", "seen = now() if lease.held else 0"),
    ("failover_lease", "PUBLISH_EVERY = 60", "PUBLISH_EVERY = 61"),
    ("failover_lease", ">= PUBLISH_EVERY", "> PUBLISH_EVERY"),
    ("failover_lease", "running, said = holding, 0", "running = holding"),
    ("failover_lease", "                said = now()\n", ""),
    ("failover_lease", "    except OSError as e:\n", "    except ValueError as e:\n"),
    ("failover_lease", 'print(f"failover-lease: {path}: {e}", file=sys.stderr)', "pass"),
    ("failover_lease", "            if with_lease:\n", "            if True:\n"),
    ("failover_lease", 'apply("stop", cfg["target"])\n            publish', "publish"),
    ("failover_lease", "publish(cfg, False, seen)", "pass"),
    ("failover_lease", "if holding != running:", "if holding != bool(running):"),
    ("failover_lease", "holder, left = rows[-1]", "holder, left = rows[0]"),
    ("failover_lease", "stopping.append(True)", "sys.exit(0)"),
    ("failover_lease", 'print(f"{holder}, {left:.0f} s left" if holder and left', 'print(f"{holder}, {left:.0f} s left" if holder'),
    ("failover_lease", 'if cfg["ttl"] < (MARGIN + 2)', 'if cfg["ttl"] <= (MARGIN + 2)'),
    ("failover_lease", '        systemctl("stop", cfg["target"])\n', ""),
    ("failover_lease", "if self.holding() else mariadb.TIMEOUT", "if False else mariadb.TIMEOUT"),
    ("failover_lease", '[] if verb == "stop" else ["--no-block"]', '["--no-block"]'),
    ("failover_lease", '[] if verb == "stop" else ["--no-block"]', "[]"),
    ("failover_lease", "                running = running or holding  # a start that fails is stopped below\n", ""),
    ("mariadb", 'f"{statement};\\n"', "statement"),
]  # fmt: skip
