"""usage submit: whether a job of yours would be refused now, and why: your queued and
running jobs against the caps Slurm holds you to (MaxSubmitJobs, a QoS's
MaxSubmitJobsPerUser), a submit hold at a
disk limit (cluster_tools.submit_holds, as the disk report judges it), and your
membership's end (the holds from the day after it). Each from its enforcer's own code
(cluster_tools.rules). Python 3.9 or newer, standard library only.
"""

import sys
from dataclasses import replace
import time

from . import rules, slurm
from .usage import JSON_NOTE
from .cli import Command, opt_json, opt_user, run_main

COMMAND = Command(
    "usage submit",
    "whether a new job of yours would be refused: the queued-job cap and the submit holds, with why",
    [
        opt_user("someone else's figures instead of yours", metavar="NAME"),
        opt_json("one object, schema 1 (below)"),
    ],
    usage="usage submit [OPTIONS]",
    machine="--json",
    notes=[JSON_NOTE],
    summary_ko="실행 자원 한도, 제출 잡 한도, 새 잡 거부 여부와 이유",
    judges=True,
)


def rows(user, cfg, prom, now, load=slurm.load):
    """What runs and what is queued against Slurm's caps, the disk hold and the membership
    end, in that order."""
    out = []
    if not rules.queued_on(cfg):  # no Slurm here: no cap to measure
        out += [rules.row(r, "", "", "off") for r in ("running-limits", "queued-jobs")]
    else:
        try:
            jobs = load("jobs_detail")
            out.append(rules.running(user, cfg, jobs, load))
            out.append(rules.queued(user, jobs, load("associations"), rules.near(cfg), load("qos"), cfg))
        except slurm.Error as e:
            out = [rules.unknown(r, str(e)) for r in ("running-limits", "queued-jobs")]
    disk = rules.unknown("disk", rules.NO_PROMETHEUS)
    if prom:
        disk = rules.measured("disk", lambda: rules.disk(user, cfg, prom, now))
    if disk.state == "warn":  # past a warning level only: no hold, at any place
        disk = replace(disk, state="ok", parts=[replace(p, state="ok") for p in disk.parts])
    out += [disk, rules.measured("membership-end", lambda: rules.membership(user, cfg, now))]
    return out


def main(argv=None):
    from .usage import context, emit, table

    args, theme = COMMAND.parse(argv)

    def body():
        user, _, cfg, prom = context(args.user)
        found = rows(user, cfg, prom, time.time())
        return emit("usage submit", user, found, args, theme, table(found, theme, f"Submissions of {user}"))

    return run_main("usage submit", body)


if __name__ == "__main__":
    sys.exit(main())
