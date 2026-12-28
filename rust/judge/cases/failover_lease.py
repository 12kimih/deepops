"""failover_lease against a database and a systemctl that do what each case says: who is said to
hold the lease at each round, a database that fails, is silent or answers nonsense, a target
that does not start or stop, and stops at any point. What each was asked, in order, is in the
file `log`."""

import json
import random

from judge import NOW, SLEEPS_ALONE, Case

ME, OTHER = "host-b", "host-a"
CONFIG = {"host": ME, "place": 1, "ttl": 30, "interval": 0, "target": "deepops-primary.target",
          "database": "lease", "socket": "/run/mysqld/mysqld.sock", "textfile": "metrics/failover_lease.prom"}  # fmt: skip
LOG = "{ printf '%s: ' \"$me\"; cat; } >>log\n"
STOP = "kill -TERM $PPID\n"


# The database: every statement is kept, and each round's is answered as rounds/N says, or else as
# rounds/last. $PPID is the program's own number.
DATABASE = """s=$(cat; echo x); s=${s%x}; printf '%s: %s' "$me" "$s" >>log
case "$s" in "REPLACE INTO hosts"*) echo >>asked; n=$(/usr/bin/wc -l <asked)
  if [ -e "rounds/$n" ]; then . "rounds/$n"; else . rounds/last; fi ;; esac
"""
# systemctl: every call is kept with LINE, and then does what on/VERB.N says, the Nth of its kind,
# or else on/VERB; the units of the target are asked for by "show", their own times by "spans".
SYSTEMCTL = """%sverb=$1; case "$1 $2" in --no-block*) verb=start ;; *TimeoutStopUSec) verb=spans ;; esac
echo >>"asked-$verb"; n=$(/usr/bin/wc -l <"asked-$verb")
if [ -e "on/$verb.$n" ]; then . "on/$verb.$n"; elif [ -e "on/$verb" ]; then . "on/$verb"; fi
"""
LINE = 'echo "systemctl $*" >>log\n'
UNITS = "echo a.timer b.service\n"
SPANS = "printf '\\n\\n1min 30s\\n'\n"


def held(holder, left, running=None):
    """The answer that HOLDER has the lease for LEFT milliseconds yet, and that the services of
    RUNNING (its own, if not said) may be running."""
    names = [name.encode().hex().upper() for name in (holder, holder if running is None else running)]
    return f"printf '%s\\t%s\\t%s\\n' '{names[0]}' {left} '{names[1]}'\n"


MINE, THEIRS, NOBODY = held(ME, 30000), held(OTHER, 30000), held("", 0)
GONE = 'echo "ERROR 2002 (HY000): Can\'t connect to local server through socket" >&2; exit 1\n'


# What is left of a lease is no round number of seconds.
MASKS = ((r"timed out after [\d.]+ seconds", "timed out after N seconds", "a wait takes what is left of the lease"),)  # fmt: skip


def cases():
    out = []

    def add(name, args, config=None, replies=None, line=LINE, **kw):
        files = {"log": "", "replies/systemctl": SYSTEMCTL % line, "on/show": UNITS, "on/spans": SPANS, "rounds/none": "", **(replies or {}), **kw.pop("files", {})}  # fmt: skip
        config = CONFIG if config is None else config
        files["lease.json"] = config if isinstance(config, (str, bytes)) else json.dumps(config)
        out.append(Case(name, "failover_lease", args, files=files, fakes="operations", **kw))

    def run(name, *rounds, config=None, last=NOBODY, replies=None, **kw):
        """The daemon through ROUNDS, a reply of the database each, then ended by SIGTERM."""
        said = {"replies/mariadb": DATABASE, "rounds/last": STOP + last}
        said.update({f"rounds/{i}": r for i, r in enumerate(rounds, 1)})
        kw.setdefault("masks", MASKS)
        add(f"run: {name}", ("run", "lease.json"), config, {**said, **(replies or {})}, **kw)

    masked = {"masks": (*MASKS, (r"(gives no answer: ).*codec.*|(gives no answer: )the holder's name.*", "gives no answer: no text", "each language's words for bytes of no text"))}  # fmt: skip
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
        "nothing": "", "an empty line": "echo\n", "one column": "echo 41\n", "two columns": "printf '41\\t1\\n'\n", "four columns": "printf '41\\t1\\t1\\t1\\n'\n", "no hex": "printf 'zz\\t100\\t41\\n'\n",
        "half a byte": "printf '414\\t100\\t41\\n'\n", "no text": "printf 'FF\\t100\\t41\\n'\n", "no number": "printf '41\\tNULL\\t41\\n'\n", "a fraction": "printf '41\\t1.5\\t41\\n'\n",
        "a number in words": f"printf '%s\\t 30_000 \\t%s\\n' {ME.encode().hex()} {ME.encode().hex()}\n", "less than nothing": held(ME, -5), "hex in parts": "printf '68 6f 73 74 2d 62\\t9000\\t686f73742d62\\n'\n",
        "no hex for whose services run": "printf '41\\t1\\tzz\\n'\n", "no text for whose services run": "printf '41\\t1\\tFF\\n'\n",
        "a warning first": "echo 'a warning'; " + MINE, "a word after": MINE + "echo done\n", "bytes": "printf '\\xff\\t\\xfe\\n'\n",
    }.items():  # fmt: skip
        run(
            f"an answer of {name}",
            answer,
            MINE,
            answer,
            THEIRS,
            answer,
            **(masked if "text" in name or name == "bytes" else {}),
        )

    # The lease is this host's, and another's services may still be running.
    waits = held(ME, 30000, OTHER)
    run("waits for the host before, which ends", waits, waits, MINE, last=MINE)
    run("waits for the host before, at the end still", waits, waits, last=waits)
    run("waits for one, then for another, then for nobody", waits, held(ME, 30000, "host-c"), waits, held(ME, 30000, ""), MINE)  # fmt: skip
    run("waits, and the lease goes to another", waits, THEIRS, waits, MINE)
    run("its own services said to run elsewhere", MINE, waits, waits, MINE, last=MINE)
    run("its services may run, and the lease is another's", held(OTHER, 30000, ME), held("", 0, ME), MINE)
    gone_then = [MINE, GONE, "echo 'ERROR 1205' >&2; exit 1\n", MINE, GONE, THEIRS]
    run("a database that fails, answers and fails again", *gone_then)
    # The word that the services ended meets a database that does not take it.
    refuses = DATABASE.replace(
        "case",
        "case \"$s\" in \"UPDATE running SET host = ''\"*) echo 'ERROR 1213 deadlock' >&2; exit 1 ;; esac\ncase",
        1,
    )
    run(
        "the end told to a database that refuses",
        MINE,
        THEIRS,
        MINE,
        last=MINE,
        replies={"replies/mariadb": refuses},
    )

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
    told = 'echo "systemctl $*$([ -e late ] && echo ", late")" >>log\n'
    run("a silent database, waited for until the deadline", held(ME, 5000), late, config=slow, line=told)
    run("a silent database, waited for a second at least", held(ME, 3300), "exec sleep 40\n", config=slow)
    run("a database that takes long to take it", NOBODY, "sleep 4\n" + held(ME, 9000), config=slow)
    run("a silent database", MINE, "exec sleep 40\n", config={**CONFIG, "interval": 5, "ttl": 20}, env={"JUDGE_PACE": "10"})  # fmt: skip
    run("stopped in the middle of a wait", MINE, STOP + MINE, config=slow)

    # Hours of it at the role's own times, the seconds passing at once (judge/clock.c): `log` has
    # when each thing was done.
    for seed in range(60):
        r = random.Random(seed)
        dated = 'echo "$(<now)" >>log\n'
        kinds = (*[lambda: held(ME, r.choice((500, 7500, 9500, 10500, 12500, 14500, 15500, 19500, 24500, 29500)))] * 6, lambda: THEIRS, lambda: NOBODY, lambda: GONE, lambda: GONE, lambda: "echo\n")  # fmt: skip
        rounds = []
        while len(rounds) < 60:
            rounds += [r.choice(kinds)()] * r.choice((1, 1, 2, 3, 6))
        run(f"many rounds, {seed}", *(dated + answer for answer in rounds), config={**CONFIG, "interval": r.choice((5, 5, 3)), "place": r.randint(0, 2)}, last=r.choice((MINE, THEIRS)),
            line='echo "$(<now) systemctl $*" >>log\n', files={"now": str(NOW)}, env=SLEEPS_ALONE)  # fmt: skip

    # The metrics as each round finds them, five seconds after the one before: when the lease was
    # last seen held, and that they are written each minute while nothing changes.
    def watched(name, *rounds, config=None, **kw):
        shows = 'echo "$(<now)" >>log\ncat metrics/failover_lease.prom >>log 2>/dev/null\n'
        run(f"the metrics, {name}", *(shows + answer for answer in rounds), config={**CONFIG, "interval": 5, **(config or {})}, last=shows + kw.pop("last", NOBODY),
            files={"now": str(NOW), **kw.pop("files", {})}, env=SLEEPS_ALONE, **kw)  # fmt: skip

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
    watched(
        "a target that does not stop",
        MINE,
        THEIRS,
        files={"on/stop.2": "exit 3\n"},
        uncaught="failover-lease",
    )

    # A target that does not do as it is told: the first stop is at the start of the daemon.
    fails, hangs = "echo 'Job for x failed.' >&2; exit 3\n", "exec sleep 100\n"
    gone = {"uncaught": "failover-lease"}
    fast = {"env": {"JUDGE_PACE": "10"}}
    short = {"on/spans": "echo 20s\n"}
    run("a target that does not start", NOBODY, MINE, files={"on/start.1": fails}, **gone)
    run("a target that does not start at first", MINE, files={"on/start.1": fails}, **gone)
    run("a target that never starts or stops", files={"on/start": fails, "on/stop": fails}, last=MINE, **gone)
    run("a target that does not stop when it is lost", MINE, THEIRS, files={"on/stop.2": fails}, **gone)
    run("a target that never stops", MINE, THEIRS, files={"on/stop.2": fails, "on/stop.3": fails}, **gone)
    run("a target that does not stop at the end", MINE, last=MINE, files={"on/stop.2": fails}, **gone)
    run("a target that does not stop at the start", MINE, files={"on/stop.1": fails}, **gone)
    run("a target killed", MINE, files={"on/start.1": "kill -TERM $$\n"}, **gone)
    for nth, when in {1: "at first", 2: "at the first stop", 3: "at the end"}.items():
        run(
            f"a target whose units are not told {when}",
            MINE,
            last=MINE,
            files={f"on/show.{nth}": fails},
            **gone,
        )
    run("a target whose services do not say their time", MINE, files={"on/spans": fails}, **gone)
    for name, spans in {
        "of many units": "1min 30s\\n\\n5s\\n\\n\\n\\n1h 2min 3s", "in parts": "500ms", "of parts of a second": "1.500000s", "without an end": "infinity\\n\\n5s", "of days": "1w 2d", "of a year": "1y 1month 3us",
        "none at all": "", "blanks": "  5s  \\n \\n",
    }.items():  # fmt: skip
        run(f"the services' own times: {name}", MINE, files={"on/spans": f"printf '{spans}\\n'\n"})
    run("the services' own times: in no unit there is", MINE, files={"on/spans": "echo 5parsecs\n"}, **gone)
    run("a target with no units", MINE, files={"on/show": "echo\n"})
    run(
        "a target of many units",
        MINE,
        files={"on/show": "printf 'a.service\\nb@1.service  c.timer \\n\\n'\n"},
    )
    for name, on in {"end by a kill": {}, "do not end by a kill": {"on/stop.3": hangs}, "end meanwhile": {"on/kill": "echo 'Unit a.timer not loaded.' >&2; exit 1\n"}, "take no kill": {"on/kill": hangs}}.items():  # fmt: skip
        ends = {} if name in ("end by a kill", "end meanwhile") else gone
        run(f"services that do not stop and {name}: silent", MINE, THEIRS, files={**short, "on/stop.2": hangs, **on}, **fast, **ends)  # fmt: skip
    run("a start that hangs has what is left of the lease: silent", MINE, files={"on/start.1": hangs}, last=MINE,
        config={**CONFIG, "interval": 1, "ttl": 30}, **fast, **gone)  # fmt: skip
    for name, on in {"": {}, ", which fails": {"on/stop": fails}, ", by a kill: silent": {"on/stop.1": hangs}}.items():  # fmt: skip
        add(f"end{name}", ("end", "lease.json"), None, {"replies/mariadb": DATABASE, "rounds/last": ""}, files={**short, **on}, **fast, **(gone if on.get("on/stop") else {}))  # fmt: skip
    add("end: no database", ("end", "lease.json"), None, {"replies/mariadb": LOG + GONE})
    add(
        "end: a silent database",
        ("end", "lease.json"),
        None,
        {"replies/mariadb": LOG + "exec sleep 40\n"},
        **fast,
    )
    run("a textfile that cannot be written", MINE, files={"metrics": "a file"})
    run("the stop asked for again while it stops", MINE, last=MINE, files={"on/stop.2": STOP + STOP})  # fmt: skip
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
    status("two columns", "printf '41\\t1\\n'\n", **gone)
    status("four columns", "printf '41\\t1\\t1\\t1\\n'\n", **gone)
    status("no number", "printf '41\\tNULL\\t41\\n'\n", **gone)
    status("no hex", "printf 'zz\\t1\\t41\\n'\n", **gone)
    status("hex that ends early", "printf '4142434\\t1\\t41\\n'\n", **gone)
    status("another's services running", held(ME, 1500, OTHER))
    out.append(Case("status: no client", "failover_lease", ("status", "lease.json"), files={"lease.json": json.dumps(CONFIG)}, fakes=""))  # fmt: skip

    for args in ((), ("-h",), ("--help",), ("run",), ("stop", "lease.json"), ("status", "lease.json", "x"), ("--x",), ("run", "-c", "lease.json")):  # fmt: skip
        add(f"words: {' '.join(args) or 'none'}", args)
        add(f"words, narrow: {' '.join(args) or 'none'}", args, env={"COLUMNS": "50"})
    for key in ("host", "place", "ttl", "interval", "target", "database", "socket"):
        add(f"config: no {key}", ("status", "lease.json"), {k: v for k, v in CONFIG.items() if k != key})
    for name, config in {
        "a ttl too short": {**CONFIG, "interval": 5, "ttl": 19}, "just long enough": {**CONFIG, "interval": 5, "ttl": 20}, "numbers in text": {**CONFIG, "interval": "5", "ttl": " 60 "},
        "an interval below none": {**CONFIG, "interval": -1}, "one that comes to none": {**CONFIG, "interval": -0.5},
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
    ("failover_lease", 'mine = holder == cfg["host"]', "mine = bool(holder)"),
    ("failover_lease", "if mine and not waits and left > margin", "if mine and left > margin"),
    ("failover_lease", 'if waits and running not in ("", self.waits_for):', 'if waits and running != "":'),
    ("failover_lease", 'self.waits_for = running if waits else ""', "self.waits_for = running if waits else self.waits_for"),
    ("failover_lease", "            if not self.silent:\n", "            if True:\n"),
    ("failover_lease", "        self.silent = False\n        self.held = bool", "        self.held = bool"),
    ("failover_lease", 'say("the database answers again")', "pass"),
    ("failover_lease", "AROUND_SECONDS = 4 * STEP_SECONDS", "AROUND_SECONDS = 3 * STEP_SECONDS"),
    ("failover_lease", "ENDLESS_SECONDS = 300", "ENDLESS_SECONDS = 301"),
    ("failover_lease", "return max((seconds(span)", "return min((seconds(span)"),
    ("failover_lease", "if units else []  # none", "if True else []  # none"),
    ("failover_lease", 'r"([\\d.]+)([a-z]+)"', 'r"(\\d+)([a-z]+)"'),
    ("failover_lease", 'if span.strip() == "infinity":', 'if span == "endless":'),
    ("failover_lease", "(host IN ('', {me}) OR until <= NOW(3))", "(host = {me} OR until <= NOW(3))"),
    ("failover_lease", "STEP_SECONDS, KILLED_SECONDS = 5, 10", "STEP_SECONDS, KILLED_SECONDS = 5, 300"),
    ("failover_lease", "target, *units], timeout=own + STEP_SECONDS)", "target, *units], timeout=600)"),
    ("failover_lease", "target, *units], timeout=own + STEP_SECONDS)", "target], timeout=own + STEP_SECONDS)"),
    ("failover_lease", "timeout=STEP_SECONDS, check=False)", "timeout=STEP_SECONDS)"),
    ("failover_lease", "timeout=max(seconds, 1))", "timeout=600)"),
    ("failover_lease", "                    lease.ended()\n                running", "                running"),
    ("failover_lease", '            lease.ended()\n            publish', "            publish"),
    ("failover_lease", '        Lease(cfg, sql).ended()\n', ""),
    ("failover_lease", "WHERE place < {int(place)} AND", "WHERE place <= {int(place)} AND"),
    ("failover_lease", "AND (holder = {me} OR until <= NOW(3)) AND NOT {before}", "AND (holder = {me} OR until <= NOW(3))"),
    ("failover_lease", "except (mariadb.Error, ValueError, IndexError) as e:", "except mariadb.Error as e:"),
    ("failover_lease", "self.silent = True\n            return self.holding()", "self.silent = True\n            self.deadline = 0.0\n            return False"),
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
    ("failover_lease", 'say(f"{path}: {e}")', "pass"),
    ("failover_lease", "            if with_lease:\n", "            if True:\n"),
    ("failover_lease", '            stop(cfg["target"], own)\n            lease.ended()\n            publish', "            publish"),
    ("failover_lease", "publish(cfg, False, seen)", "pass"),
    ("failover_lease", "if holding != running:", "if holding != bool(running):"),
    ("failover_lease", "holder, left, running = rows[-1]", "holder, left, running = rows[0]"),
    ("failover_lease", "stopping.set())", "sys.exit(0))"),
    ("failover_lease", 'print(f"{holder}, {left:.0f} s left" if holder and left', 'print(f"{holder}, {left:.0f} s left" if holder'),
    ("failover_lease", 'if cfg["ttl"] < (MARGIN + 2)', 'if cfg["ttl"] <= (MARGIN + 2)'),
    ("failover_lease", 'cfg["interval"] < 0', 'cfg["interval"] < -1'),
    ("failover_lease", '        end(cfg["target"], own)\n        for', "        for"),
    ("failover_lease", "if self.holding() else mariadb.TIMEOUT", "if False else mariadb.TIMEOUT"),
    ("failover_lease", '["systemctl", "--no-block", "start", target]', '["systemctl", "start", target]'),
    ("failover_lease", "                running = running or holding  # a start that fails is stopped below\n", ""),
    ("mariadb", 'f"{statement};\\n"', "statement"),
]  # fmt: skip
