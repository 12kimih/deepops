"""Quotas of GPUs: which accounts are teams, who is in which and what
each holds now. The one reading of them, for sq, qos, usage and the messages, and how a
quota and a team are drawn.

A team is the account that holds a quota of GPUs, never the smaller groups below it: the
quota is what a person asks about ("is my team's share full?"), and the groups below share
it. An account below the root is one when its own limit counts GPUs of a QoS (GrpTRES
license/<qos>_<GPU type>=N, which the accounting file's qos_gpus writes:
plugins/module_utils/slurm_accounting_spec.py). Of accounts one under another the topmost is
the team. A person is in the teams of their accounts, and a job is of its account's team, or of
its person's where that account is none (an administrators').

Each team has a colour (render.TEAM_ACCENTS), by its place among the cluster's teams in the
site's order of accounts, so it is the same in every command and stays while teams are added
after it. The name is always written: the colour only finds it faster.
"""

from . import order, render, slurm, vocab
from .render import Grid, width

BAR, BAR_MIN = 10, 3

ANY = "any"  # the column of a quota on GPUs of every type together


def gpu_type(tres):
    """The GPU column a TRES name counts in: its type, ANY for plain gres/gpu, None for
    what is not a GPU."""
    if tres == "gres/gpu":
        return ANY
    return tres[len("gres/gpu:") :] if tres.startswith("gres/gpu:") else None


def gpu_limits(qos):
    """{gpu column: limit} from the QoS's GrpTRES: the one reading of a QoS's GPU quota."""
    total = slurm.tres_list(((qos.get("limits") or {}).get("max") or {}).get("tres", {}).get("total"))
    return {gpu_type(k): v for k, v in total.items() if gpu_type(k)}


def gpus_held(job):
    """{gpu column: n} that JOB, one of squeue's JSON, was given."""
    held = slurm.tres_str(job.get("tres_alloc_str"))
    return {gpu_type(k): int(n) for k, n in held.items() if gpu_type(k)}


def gpu_used(jobs_data):
    """{(QoS, gpu column): GPUs its jobs hold now}: the one count of a quota's live use."""
    used = {}
    for j in (jobs_data or {}).get("jobs", []):
        if not vocab.job_holds(j.get("job_state")):
            continue
        for column, n in gpus_held(j).items():
            used[j.get("qos", ""), column] = used.get((j.get("qos", ""), column), 0) + n
    return used


def quota_figure(t, used, limit):
    """A quota as text: USED/LIMIT. A limit of 0 is 0, barred; no limit at all is "-";
    usage not read is a dot, never 0 (0/8 would read as free)."""
    return f"{t.g['dot'] if used is None else used}/{'-' if limit is None else limit}"


def quota_cell(t, used, limit, bar, figure_width=0):
    """One quota as a Grid cell, the same shape in every row and every command: its
    figure (quota_figure), right-aligned to FIGURE_WIDTH so a column's bars line up,
    then a BAR-column trough filled by the load. A limit above 0 gives the load its colour
    (or GPUs held past a limit of 0), a use without a limit is plain, and nothing held or
    known is faint; a limit of 0 or none is an empty trough."""
    shown = quota_figure(t, used, limit)
    if used is None or limit is None:
        style = "text" if used else "faint"
    elif limit == 0:
        style = "crit" if used else "faint"  # held past a barred quota (lowered since)
    else:
        style = t.load(used, limit)
    piece = [(" " * max(0, figure_width - width(shown)) + shown, style)]
    if bar:
        trough = [(t.g["bar_e"] * bar, "rule")]
        piece += [(" ", "")] + (t.bar_pieces(used, limit, bar) if limit and used is not None else trough)
    return piece


def _license(name, tiers):
    """(QoS, GPU type) that the license NAME counts, TIERS being the cluster's QoS; None for
    any other."""
    found = [q for q in tiers if name.startswith(f"{q}_") and len(name) > len(q) + 1]
    return (max(found, key=len), name[len(max(found, key=len)) + 1 :]) if found else None


class Teams:
    """The teams of a cluster, from the associations and QoS of sacctmgr's JSON and the jobs
    of squeue's: names in the site's order; columns the GPU types a quota names; rows
    [{"team", "qos", "gpu": {column: {"used", "limit"}}}], one for each QoS a team has a quota
    of, every row with every column (a limit of None is none set; used None where the jobs were
    not read)."""

    def __init__(self, assoc_data, qos_data, jobs_data):
        self._parent, self._members, self._limits = {}, {}, {}  # limits: {(account, QoS): {GPU type: n}}
        tiers = [q["name"] for q in (qos_data or {}).get("qos") or []]
        for a in (assoc_data or {}).get("associations") or [] if tiers else ():
            account = a["account"]
            if a.get("user"):
                self._members.setdefault(a["user"], []).append(account)
                continue
            self._parent[account] = a.get("parent_account") or ""
            for tres, n in slurm.tres_list(((a.get("max") or {}).get("tres") or {}).get("total")).items():
                counted = tres.startswith("license/") and _license(tres[len("license/") :], tiers)
                if counted and self._parent[account]:
                    self._limits.setdefault((account, counted[0]), {})[counted[1]] = n
        holders = {account for account, _ in self._limits}
        self._top = {}  # {account: its team}
        for account in self._parent:
            above = [a for a in self._line(account) if a in holders]
            if above:
                self._top[account] = above[-1]
        self.names = sorted(set(self._top.values()), key=order.account)
        self.columns = sorted({k for types in self._limits.values() for k in types}, key=order.gpu_type)
        used = self.held((jobs_data or {}).get("jobs", []))
        self.rows = [
            {"team": key[0], "qos": key[1],
             "gpu": {k: {"used": None if jobs_data is None else used.get((*key, k), 0), "limit": self._limits[key].get(k)}
                     for k in self.columns}}
            for key in sorted(self._limits, key=lambda k: (order.qos(k[1]), order.account(k[0])))
        ]  # fmt: skip

    def held(self, jobs):
        """{(account, QoS, GPU column): the GPUs that JOBS hold of that quota now}."""
        out = {}
        for j in jobs:
            if not vocab.job_holds(j.get("job_state")):
                continue
            for key in {(a, j.get("qos", "")) for a in self._line(j.get("account", ""))} & set(self._limits):
                for column, n in gpus_held(j).items():
                    out[(*key, column)] = out.get((*key, column), 0) + n
        return out

    def _line(self, account):
        """ACCOUNT and those above it, the root aside, from it up."""
        out = []
        while self._parent.get(account) and account not in out:
            out.append(account)
            account = self._parent[account]
        return out

    def of_job(self, account, user):
        """The teams a job of USER's on ACCOUNT is of: the account's, or else the person's."""
        return [self._top[account]] if account in self._top else self.of(user)

    def of(self, user):
        """The teams USER is in, in the site's order."""
        found = {self._top[a] for a in self._members.get(user, ()) if a in self._top}
        return [name for name in self.names if name in found]


def team_cell(t, names, *own):
    """The cell of the teams OWN in every table, each in its colour among the cluster's teams
    NAMES, "-" for none. An account below a team, with a quota of its own, is no team and has none."""
    if not any(own):
        return [("-", "faint")]
    out = []
    for name in own:
        out += [(",", "faint")] * bool(out)
        out.append((name, t.team(names.index(name)) if name in names else "text"))
    return out


def show(t, names, rows, columns, mine=()):
    """Per team, its quota of each GPU type and how much of it its jobs hold now, then the
    totals, of the teams alone: an account below one has its part of the team's quota, not
    more. MINE marks the reader's own. A QoS that all the quotas are of is named once, over
    the table. "" where no team has one."""
    if not rows:
        return ""
    s = t.c["sub"] + t.bold
    totals = {}
    teams = [r for r in rows if r["team"] in names]
    for k in columns:
        limits = [r["gpu"][k]["limit"] for r in teams if r["gpu"][k]["limit"] is not None]
        held = [r["gpu"][k]["used"] for r in teams]
        totals[k] = (None if None in held else sum(held), sum(limits) if limits else None)
    figures = {k: max(width(quota_figure(t, *totals[k])),
                      *(width(quota_figure(t, r["gpu"][k]["used"], r["gpu"][k]["limit"])) for r in rows))
               for k in columns}  # fmt: skip

    tiers = {r["qos"] for r in rows}
    several = len(tiers) > 1

    def table(bar):
        heads = [render.gpu_label("" if k == ANY else k) for k in columns]
        g = Grid(t, ["TEAM", *["QOS"] * several, *heads], align="l" * (1 + several + len(columns)))
        for r in rows:
            g.row([team_cell(t, names, r["team"]), *[(r["qos"], "sub")] * several]
                  + [quota_cell(t, r["gpu"][k]["used"], r["gpu"][k]["limit"], bar, figures[k])
                     for k in columns], gutter=(t.g["self"], "self") if r["team"] in mine else "")  # fmt: skip
        g.rule()
        g.row(
            [("total", s), *[("", s)] * several]
            + [quota_cell(t, *totals[k], bar, figures[k]) for k in columns]
        )
        return g

    bar = BAR
    g = table(bar)
    while g.total() > t.cols and bar >= BAR_MIN:
        bar = bar - 1 if bar > BAR_MIN else 0
        g = table(bar)
    return (
        g.render("Teams", [("GPU quota in use" + (f" on {min(tiers)}" if not several else ""), "sub")]) + "\n"
    )
