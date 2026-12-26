"""usage actions: what the cluster's rules did to you lately: each rule that acted on you
within the window its record keeps (cluster_tools.actions, kept by the tool that told
you), how many times and when last, then where the user docs state each.

With --brief, the lines a login prints (roles/cluster_tools): nothing when no rule acted,
and nothing either, with exit status 0, when they are not there BRIEF_LIMIT seconds after
it began, however many questions that takes, or anything fails, so a login never waits on
it or fails for it. Python 3.9 or newer, standard library only.
"""

import json
import signal
import sys
import time
from contextlib import contextmanager

from . import actions, dates, i18n, rules
from .cli import Command, Opt, opt_json, opt_user, run_main
from .exits import CannotRun
from .io_report import quoted
from .render import Grid
from .usage import JSON_NOTE

# Seconds for all of --brief. What is stuck in the kernel or the resolver hears no signal: the
# login's own wait ends that (roles/cluster_tools, _cluster_tools_actions_wait).
BRIEF_LIMIT = 0.5


class Late(Exception):
    """BRIEF_LIMIT passed. No OSError: the socket module takes one for an address that does
    not answer, and tries the next."""


@contextmanager
def within(seconds):
    """What runs in the block raises Late once SECONDS passed, whatever it waits for."""

    def late(*_):
        raise Late

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


COMMAND = Command(
    "usage actions",
    "what the cluster's rules did to you lately: each rule, how many times, when last",
    [
        opt_user("someone else's instead of yours", metavar="NAME"),
        Opt(
            "--brief",
            help="the rules that acted alone, nothing when none did or Prometheus is slow: "
            "the lines a login prints",
        ),  # fmt: skip
        opt_json(
            "one object, schema 1 (below), with window_days and actions: rule, title, count, last, check"
        ),
    ],
    usage="usage actions [OPTIONS]",
    machine="--json",
    notes=[JSON_NOTE],
    summary_ko="최근 규칙이 내게 한 자동 조치",
)


def found(prom, user, now):
    """(window in seconds, [(rule, count, last)]) of USER, the latest first: each rule with
    an action within the window; window 0 where nothing keeps actions."""
    window = max((float(r["value"][1]) for r in prom.query(f"max({actions.WINDOW})")), default=0)
    if not window:
        return 0, []
    sel = f"user={quoted(user)}"
    counts = {r["metric"].get("rule", ""): int(float(r["value"][1]))
              for r in prom.query(f"sum by (rule) ({actions.COUNT}{{{sel}}})")}  # fmt: skip
    lasts = {r["metric"].get("rule", ""): float(r["value"][1])
             for r in prom.query(f"max by (rule) ({actions.LAST}{{{sel}}})")}  # fmt: skip
    got = [
        (rule, n, lasts.get(rule, 0))
        for rule, n in counts.items()
        if n > 0 and lasts.get(rule, 0) >= now - window
    ]
    return int(window), sorted(got, key=lambda g: (-g[2], g[0]))


def described(rule):
    """(title, check) of a rule id: its row's words (cluster_tools.rules), else the id."""
    r = rules.BY_ID.get(rule)
    return (i18n.tr(r.title), r.check) if r else (rule, "")


def text(user, window, got, theme, now, brief):
    days = window // 86400
    if not got:
        if brief:
            return ""
        said = (f"no rule acted on {user} in the last {days} days" if window
                else "no record of what the rules did is kept on this cluster yet (its usage report keeps it)")  # fmt: skip
        return theme.note([(said, "text")], indent=0) + "\n"
    grid = Grid(theme, ["RULE", "TIMES", "LAST"], align=["l", "r", "l"], wrap=[0])
    for rule, n, last in got:
        grid.row([(described(rule)[0], "text"), (str(n), "warn"), (dates.moment(last, now), "text")])
    if brief:
        return grid.render(f"Automatic actions on you, last {days} days", [("usage actions", "sub")]) + "\n"
    out = [grid.render(f"Automatic actions on {user}, last {days} days", [("the latest first", "sub")])]
    for rule, _, _ in got:  # what each rule is, where the site publishes it
        link = rules.doc_link(rule) if rule in rules.BY_ID else ""
        if link:
            out.append(theme.note([(f"{described(rule)[0]}: ", "part"), (link, "sub")]))
    return "\n".join(out) + "\n"


def document(user, window, got, now):
    figures = [{"rule": rule, "title": described(rule)[0], "count": n, "last": int(last),
                "check": described(rule)[1]} for rule, n, last in got]  # fmt: skip
    return rules.document("usage actions", user, [], now, window_days=window // 86400, actions=figures)


def main(argv=None):
    from .usage import context

    args, theme = COMMAND.parse(argv)
    if args.brief:
        lines = ""
        try:
            with within(BRIEF_LIMIT):
                user, _, _, prom = context(args.user, timeout=BRIEF_LIMIT)
                now = time.time()
                window, got = found(prom, user, now) if prom else (0, [])
                lines = text(user, window, got, theme, now, brief=True)
        except Exception:  # noqa: BLE001 - a login never fails for it, nor shows a trace
            pass

        def said():
            sys.stdout.write(lines)

        return run_main("usage actions", said)  # which ends quietly where nobody reads it

    def body():
        user, _, _, prom = context(args.user)
        if prom is None:
            raise CannotRun("no Prometheus is configured here (prometheus_url): the actions are kept there")
        now = time.time()
        window, got = found(prom, user, now)
        if args.json:
            print(json.dumps(document(user, window, got, now), indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(text(user, window, got, theme, now, brief=False))
        return 0

    return run_main("usage actions", body)


if __name__ == "__main__":
    sys.exit(main())
