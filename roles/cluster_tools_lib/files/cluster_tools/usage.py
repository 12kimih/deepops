"""usage: where you stand against every rule that warns, limits or cancels, with the
numbers the enforcers use (cluster_tools.rules: each rule measured by its enforcer's own
code, against the thresholds the cluster_tools role renders for this node).

    usage                  every rule that has something of yours, and what the others
                           are (--all: every rule, one line each; this module)
    usage gpu [JOB]        what your jobs' GPUs did (cluster_tools.gpu_usage)
    usage storage          your space and files against the limits, folders worth
                           cleaning, scratch files due to go (cluster_tools.disk_usage)
    usage io               your jobs' and logins' I/O, the node's share of the shared
                           storage, a notice due (cluster_tools.io_load)
    usage submit           your running and queued jobs against the caps, and
                           submit holds
                           (cluster_tools.submit_usage)
    usage login-node       your CPU, memory, tasks and /tmp on this login node
                           against the per-person limits (cluster_tools.login_usage)
    usage actions          what the rules did to you lately, how often and when last
                           (cluster_tools.action_usage; a login prints it, --brief)

One dispatcher (cluster_tools.cli Group); each subcommand keeps its own domain's code,
and every one shares --json (schema 1, JSON_NOTE), -u/--user and the exit status of a
judging command (cluster_tools.exits). Python 3.9 or newer, standard library only.
"""

import json
import os
import pwd
import sys
import time

from . import config, rules
from .cli import Command, Group, me, opt_all, opt_json, opt_user, run_main, said
from .exits import CannotRun
from .prometheus import Prometheus
from .render import Grid
from .site import info as site_info

# The --json every subcommand documents in its --help (rules.document writes it).
JSON_NOTE = (
    "--json: one object, schema 1: schema (1), command (usage, usage storage, ...), user, at\n"
    "(Unix time), status (the exit status below), rules (one object per rule shown:\n"
    "rule, title, mine, limit, state, when, check, detail, parts: each place a rule is\n"
    "measured at, as name, mine, limit, state, when) and the subcommand's own figures\n"
    "under its own keys. A key is only ever added within a schema."
)


GROUP = Group(
    "usage",
    "cluster_tools.usage",
    {
        "gpu": "cluster_tools.gpu_usage",
        "storage": "cluster_tools.disk_usage",
        "io": "cluster_tools.io_load",
        "submit": "cluster_tools.submit_usage",
        "login-node": "cluster_tools.login_usage",
        "actions": "cluster_tools.action_usage",
    },
)


def subcommands_note():
    lines = ["Subcommands (each with its own -h):"]
    for sub, command in GROUP.commands()[1:]:
        lines.append(f"  {sub:<11} {command.summary}")
    return "\n".join(lines)


def states_note():
    """The states, as this cluster acts: a notice among what a rule does only where it
    tells a person (rules.tells, the rules file's notify_medium, as every row reads it); a
    host without a readable rules file says it as a cluster that tells."""
    try:
        told = rules.tells(rules.load_config())
    except (config.ConfigError, OSError):
        told = True
    acts = ("a notice, " if told else "") + "a cancel, a hold, a removal"
    return said(
        (
            "States: ok; warn: past a warning level; act: the rule acts on you now or at the time\n"
            f"shown ({acts}); ?: its source did not answer (Slurm,\n"
            "Prometheus",
            ("scratch", ", the scratch space"),
            "). A rule this cluster does not run is left out\n(--json lists it, state off).",
        )
    )


NOTES = [
    subcommands_note,
    states_note,
    JSON_NOTE,
]

COMMAND = Command(
    "usage",
    "where you stand against every rule that warns, limits or cancels",
    [
        opt_user("someone else's figures instead of yours", metavar="NAME"),
        opt_all("every rule on a line of its own, those with nothing of yours too"),
        opt_json("one object, schema 1 (below)"),
    ],
    usage="usage [gpu|storage|io|submit|login-node|actions] [OPTIONS]",
    machine="--json",
    notes=NOTES,
    summary_ko="모든 규칙과 한도별 내 현황",
    judges=True,
)

STYLE = {"ok": "text", "warn": "warn", "act": "crit", "off": "muted", "elsewhere": "muted", "?": "warn"}


def context(user=None, timeout=None):
    """(user, uid, rules config, Prometheus or None) for a usage subcommand. Someone
    else's (USER, -u) only when the name resolves: the caller's own uid stands in only for
    the caller (a directory that does not answer), never under another name, where it
    showed the caller's own figures as theirs. TIMEOUT, seconds a Prometheus query may
    take (None: the client's own)."""
    asked, user = user, user or me()
    try:
        uid = pwd.getpwnam(user).pw_uid
    except KeyError:
        if asked and asked != me():
            raise CannotRun(f"no account {asked}: -u takes a login that resolves on this host") from None
        uid = os.getuid()
    cfg = rules.load_config()
    url = cfg.get("prometheus_url") or site_info().get("prometheus_url")
    wait = {} if timeout is None else {"timeout": timeout}
    return user, uid, cfg, Prometheus(url, **wait) if url else None


def tally(rows):
    """How ROWS stand together, the pressing first: what a reader looks for before any row."""
    said = (
        ("act", "crit", "{n} acting on you now"),
        ("warn", "warn", "{n} near a limit"),
        ("?", "warn", "{n} unknown"),
    )
    counts = [(text.format(n=sum(r.state == state for r in rows)), style) for state, style, text in said
              if any(r.state == state for r in rows)]  # fmt: skip
    return counts or [("all ok", "ok")]


def state_cell(state, when):
    """The last column: the state, and what follows wherever something does (a rule in no
    risk shows what follows alone: a full quota's next job waits)."""
    if state in ("ok", "elsewhere"):
        return (when or state, "text" if when else STYLE[state])
    return (f"{state}: {when}" if when else state, STYLE[state])


def table(rows, theme, title, every=True):
    """The rules' rows as a table under TITLE, by what the rules are about; a rule this
    cluster does not run is left out, and a table of none says so. Without EVERY, the rules
    that have nothing of the person's to show are named in one line under it."""
    shown = [r for r in rows if r.state != "off"]
    if not shown:
        return theme.note([(f"{title}: no rule of these runs on this cluster", "")], indent=0) + "\n"
    folded = [] if every else [r for r in shown if rules.quiet(r)]
    # Every column is free text: it wraps to fit the width.
    grid = Grid(theme, ["RULE", "NOW", "LIMIT", "STATE"], align=["l"] * 4, wrap=[0, 1, 2, 3])
    groups = rules.grouped([r for r in shown if r not in folded])
    for group, found in groups:
        if len(groups) > 1:
            grid.divider(group, "acc")
        for r in found:
            parts = r.parts
            if not parts:
                grid.row(
                    [(r.title, "text"), (r.mine, "text"), (r.limit, "muted"), state_cell(r.state, r.when)]
                )
                continue
            if len(parts) > 1:  # the rule, then every place under it
                grid.row([(r.title, "text")])
            for p in parts:
                name = f"  {p.name}" if len(parts) > 1 else f"{r.title} ({p.name})"
                grid.row([(name, "text"), (p.mine, "text"), (p.limit, "muted"), state_cell(p.state, p.when)])
    out = [grid.render(title, tally(shown))]
    if folded:
        names = ", ".join(r.title for _, found in rules.grouped(folded) for r in found)
        out.append(theme.note([("Nothing of yours under the other rules: ", "part"), (names, "muted"),
                               (" (--all lists them).", "muted")]))  # fmt: skip
    return "\n".join(out) + "\n"


def more(rows, theme):
    """The lines under every rule's table: the command that shows more of each rule at risk
    or unknown, then every subcommand (the one place that names them, not a column)."""
    out = []
    pressing = {}
    for r in rows:
        if r.state in (*rules.RISKY, "?") and r.check != "usage":
            pressing.setdefault(r.check, []).append(r.title)
    for check, titles in pressing.items():
        out.append(theme.note([(f"{check}: ", "part"), (f"more on {', '.join(titles)}", "sub")]))
    names = ", ".join(sub for sub, _ in GROUP.commands()[1:])
    out.append(theme.note([("Details: ", "part"), (f"usage {names}", "sub")]))
    return "\n".join(out) + "\n"


def emit(command, user, rows, args, theme, text, **figures):
    """Print the --json document or TEXT; the exit status of ROWS."""
    if args.json:
        print(
            json.dumps(
                rules.document(command, user, rows, time.time(), **figures), indent=2, ensure_ascii=False
            )
        )
    else:
        sys.stdout.write(text)
    return rules.exit_status(rows)


def overview_main(argv=None):
    args, theme = COMMAND.parse(argv)

    def body():
        user, uid, cfg, prom = context(args.user)
        rows = rules.overview(user, cfg, uid=uid, prom=prom)
        return emit(
            "usage",
            user,
            rows,
            args,
            theme,
            table(rows, theme, f"Usage of {user}", every=args.all) + more(rows, theme),
        )

    return run_main("usage", body)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in GROUP.subs or argv[:2] == ["--completion", "bash"]:
        return GROUP.main(argv)
    return overview_main(argv)


if __name__ == "__main__":
    sys.exit(main())
