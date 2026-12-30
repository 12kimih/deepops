"""Quotas of GPUs: which QoS have one, which accounts are teams, who is in which and what
each holds now. The one reading of them, for sq, qos, usage and the messages, and how a
quota and a team are drawn.

A team is the account that holds a quota of GPUs, never the smaller groups below it: the
quota is what a person asks about ("is my team's share full?"), and the groups below share
it. An account below the root is one when
  its own limit counts GPUs of a QoS (GrpTRES license/<qos>_<GPU type>=N, which the
  accounting file's qos_gpus writes: plugins/module_utils/slurm_accounting_spec.py), or
  it grants a QoS with a GPU quota of its own (classes: team) that its parent does not.
Of accounts one under another the topmost is the team.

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


def classes(qos_data):
    """{QoS: {"priority", "high", "limits", "team"}} from sacctmgr's JSON, or {} without
    it. A QoS is high when its priority is above the lowest any QoS has (the tier that may
    preempt); its limits are its GrpTRES GPU quotas (gpu_limits:
    {gpu column: n}); a team's QoS is a high one with such a quota, the
    share of the GPUs one team holds. The one reading of high and low, for sq's columns
    and the GPU status messages'."""
    if not qos_data:
        return {}
    rows = {}
    for q in qos_data.get("qos") or []:
        rows[q["name"]] = {"priority": slurm.num(q.get("priority")) or 0, "limits": gpu_limits(q)}
    floor = min((r["priority"] for r in rows.values()), default=0)
    for r in rows.values():
        r["high"] = r["priority"] > floor
        r["team"] = r["high"] and bool(r["limits"])
    return rows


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
    then a BAR-column trough filled by the load. Faint unless a limit above 0 gives the
    load its colour (or GPUs are held past a limit of 0); a limit of 0 or none is an
    empty trough."""
    shown = quota_figure(t, used, limit)
    if used is None or limit is None:
        style = "faint"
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
    not read); by_account the rows whose quota is the account's own limit, not a QoS's."""

    def __init__(self, assoc_data, qos_data, jobs_data):
        self.names, self.columns, self.rows, self.by_account = [], [], [], []
        self._parent, self._members, self._top, self._own, self._limits = {}, {}, {}, {}, {}
        tiers = classes(qos_data)
        if not tiers or not assoc_data:
            return
        grants, quotas = {}, {}  # quotas: {(account, QoS): {GPU type: n}}
        for a in assoc_data.get("associations") or []:
            account = a["account"]
            if a.get("user"):
                self._members.setdefault(a["user"], []).append(account)
                continue
            self._parent[account] = a.get("parent_account") or ""
            grants[account] = set(a.get("qos") or [])
            for tres, n in slurm.tres_list(((a.get("max") or {}).get("tres") or {}).get("total")).items():
                counted = tres.startswith("license/") and _license(tres[len("license/") :], tiers)
                if counted and self._parent[account]:
                    quotas.setdefault((account, counted[0]), {})[counted[1]] = n
        for account, parent in self._parent.items():
            for q in grants[account] - grants.get(parent, set()) if parent else ():
                if tiers.get(q, {}).get("team"):
                    self._own.setdefault(q, account)
        holders = {account for account, _ in quotas} | set(self._own.values())
        for account in self._parent:
            above = [a for a in self._line(account) if a in holders]
            if above:
                self._top[account] = above[-1]
        self.names = sorted(set(self._top.values()), key=order.account)

        # An account's own limit goes over that of a QoS of its own, of the same tier.
        self._limits = {(a, q): tiers[q]["limits"] for q, a in self._own.items()
                        if (a, vocab.qos_tier(q)) not in quotas} | quotas  # fmt: skip
        self.columns = sorted({k for types in self._limits.values() for k in types}, key=order.gpu_type)
        jobs = (jobs_data or {}).get("jobs", [])
        used = self.held(jobs)
        # The account's limit counts by a license, which jobs submitted on a former QoS of the
        # team have none of: as they run it is set lower by what they hold, and the team's
        # quota is the two together (docs/slurm-cluster/accounting.md).
        former = self.held(j for j in jobs if self._former(j.get("qos", "")))
        for key in sorted(self._limits, key=lambda k: (order.qos(k[1]), order.account(k[0]))):
            more = {k: former.get((*key, k), 0) if key in quotas else 0 for k in self.columns}
            gpu = {k: {"used": None if jobs_data is None else used.get((*key, k), 0),
                       "limit": None if self._limits[key].get(k) is None else self._limits[key][k] + more[k]}
                   for k in self.columns}  # fmt: skip
            self.rows.append({"team": key[0], "qos": key[1], "gpu": gpu})
            if key in quotas:
                self.by_account.append(self.rows[-1])

    def held(self, jobs):
        """{(team, QoS, GPU column): the GPUs that JOBS hold of that quota now}."""
        out = {}
        for j in jobs:
            if not vocab.job_holds(j.get("job_state")):
                continue
            q = j.get("qos", "")
            of = {(a, q) for a in self._line(j.get("account", ""))}
            if q in self._own:  # a QoS of a team's own counts for it whatever the job's account
                of |= {(self._own[q], q), (self._own[q], vocab.qos_tier(q))}
            for key in of & set(self._limits):
                for column, n in gpus_held(j).items():
                    out[(*key, column)] = out.get((*key, column), 0) + n
        return out

    def _former(self, qos):
        """Whether QOS is one of a team's own, of a tier whose quota is the account's now."""
        tier = vocab.qos_tier(qos)
        return qos != tier and (self._own.get(qos), tier) in self._limits

    def _line(self, account):
        """ACCOUNT and those above it, the root aside, from it up."""
        out = []
        while self._parent.get(account) and account not in out:
            out.append(account)
            account = self._parent[account]
        return out

    def of_account(self, account):
        """The team a job of ACCOUNT is of, "" for none."""
        return self._top.get(account, "")

    def of(self, user):
        """The teams USER is in, in the site's order. The person's, not a job's: one who also
        submits under an administrators' account still has a team."""
        found = {self._top[a] for a in self._members.get(user, ()) if a in self._top}
        return [name for name in self.names if name in found]


def badge(t, names, name):
    """The cell of the team NAME: filled with its colour where it is one of the cluster's teams
    NAMES. An account below a team, with a quota of its own, is no team and has none."""
    return (f" {name} ", t.filled(names.index(name))) if t.color and name in names else (name, "text")


def badges(t, names, own):
    """The cell of the teams OWN a person is in, "-" for none."""
    if not own:
        return ("-", "faint")
    out = []
    for name in own:
        out += ([(" " if t.color else ",", "")] if out else []) + [badge(t, names, name)]
    return out


def show(t, names, rows, columns, mine=()):
    """Per team, its quota of each GPU type and how much of it its jobs hold now, then the
    totals; MINE marks the reader's own. "" where no team has one."""
    if not rows:
        return ""
    s = t.c["sub"] + t.bold
    totals = {}
    for k in columns:
        limits = [r["gpu"][k]["limit"] for r in rows if r["gpu"][k]["limit"] is not None]
        held = [r["gpu"][k]["used"] for r in rows]
        totals[k] = (None if None in held else sum(held), sum(limits) if limits else None)
    figures = {k: max(width(quota_figure(t, *totals[k])),
                      *(width(quota_figure(t, r["gpu"][k]["used"], r["gpu"][k]["limit"])) for r in rows))
               for k in columns}  # fmt: skip

    def table(bar):
        heads = [render.gpu_label("" if k == ANY else k) for k in columns]
        g = Grid(t, ["TEAM", "QOS", *heads], align=["l", "l", *["l"] * len(columns)])
        for r in rows:
            g.row([badge(t, names, r["team"]), (r["qos"], "sub")]
                  + [quota_cell(t, r["gpu"][k]["used"], r["gpu"][k]["limit"], bar, figures[k])
                     for k in columns], gutter=(t.g["self"], "self") if r["team"] in mine else "")  # fmt: skip
        g.rule()
        g.row([("total", s), ("", s)] + [quota_cell(t, *totals[k], bar, figures[k]) for k in columns])
        return g

    bar = BAR
    g = table(bar)
    while g.total() > t.cols and bar >= BAR_MIN:
        bar = bar - 1 if bar > BAR_MIN else 0
        g = table(bar)
    return g.render("Teams", [("GPU quota in use", "sub")]) + "\n"
