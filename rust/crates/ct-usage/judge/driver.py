#!/usr/bin/env python3
"""The Python's side of what the judge asks of this crate's library (rust/judge/judge.py, Case.driver).

    driver.py LIBRARY PROGRAM     calls on standard input, answers on standard output

A call is a line of JSON, `["name", argument, ...]`, its answer a line: {"ok": value}, or why
there is none. The functions and their arguments are those src/bin/ct-usage-driver has under
the same names. Standard library only.
"""

import json
import os
import sys

sys.path.insert(0, sys.argv[1])
from cluster_tools import disk_report, i18n, io_report, person_alerts, rules, site, slurm, usage_report  # noqa: E402
from cluster_tools.exits import NoAnswer  # noqa: E402
from cluster_tools.prometheus import Prometheus  # noqa: E402

site.PATH = os.environ["CLUSTER_TOOLS_SITE"]


def by_gpu(values):
    """{(host, index): value} as JSON keeps it, in no order."""
    return {f"{host} {index}": value for (host, index), value in sorted(values.items())}


def seen(jobs):
    """The jobs as the calls show them: every time a float, as the Rust counts it, and no key they
    are sorted by (jobs() shows what it does)."""
    return [
        {**{k: v for k, v in j.items() if k != "order"},
         **{k: float(j[k]) for k in ("runtime", "awake")}, "run": [float(at) for at in j["run"]]}
        for j in jobs
    ]  # fmt: skip


def listed(data):
    """The jobs of DATA as a program reads them of Slurm: what a reader passes over shows."""
    return slurm.parse("jobs_detail", json.dumps(data))


def jobs(data, now):
    running, waiting = usage_report.parse_jobs(listed(data), now)
    return [
        seen(running),
        {user: {**w, "wait": float(w["wait"]), "reasons": dict(w["reasons"])} for user, w in waiting.items()},
        [j["id"] for j in sorted(running, key=lambda j: j["order"])],
    ]


def gpus(url, window):
    return {name: by_gpu(got) for name, got in usage_report.collect_gpus(Prometheus(url), window).items()}


def idle(data, now, url, window, threshold, reach):
    """What the hourly run finds: each job with what was measured of it, and how long each
    idle one has been."""
    prom = Prometheus(url)
    found, _ = usage_report.parse_jobs(listed(data), now)
    left = usage_report.analyze(found, usage_report.collect_gpus(prom, window), window, threshold)
    return [seen(found), usage_report.idle_for(left, prom, window, threshold, reach)]


def idle_now(url, window, threshold):
    return usage_report.idle_now(Prometheus(url), window, threshold)


def rule(hours, threshold, language):
    with i18n.language(language):
        cfg = {"idle_hours": hours, "idle_util_threshold": threshold}
        return [
            usage_report.util_at_most(threshold),
            usage_report.idle_rule(cfg),
            usage_report.idle_reach(cfg),
        ]


def held(entry):
    """An entry with every figure a float: a level no series gave is the 0 it began with."""
    return {k: v if v is None or isinstance(v, bool) else float(v) for k, v in entry.items()}


def in_words(row, language):
    with i18n.language(language):
        place, amount, state, at_hard = disk_report.describe(row)
        return [place, amount, state, at_hard, disk_report.overage(row)]


def disk(url, now, since, user):
    data = disk_report.collect(Prometheus(url), now, since)
    if data is None:
        return None
    rows, owned = disk_report.over_warn(data), disk_report.projects_owned(data)
    return {
        "now": float(data["now"]),
        "disks": [[*k, *(d[name] for name in ("size", "avail", "avail_before"))] for k, d in data["disks"].items()],
        "hidden": data["hidden"],
        "users": [[*k, held(e), disk_report.limited(e), disk_report.past(held(e))] for k, e in data["users"].items()],
        "projects": [[*k, held(e), disk_report.limited(e), disk_report.past(held(e))] for k, e in data["projects"].items()],
        "owners": sorted([*k, who] for k, who in data["owners"].items()),
        "parts": [[*k, found] for k, found in data["parts"].items()],
        "reported": data["reported"],
        "cleanup": [[*k, found] for k, found in data["cleanup"].items()],
        "shared": data["shared"],
        "past": [
            [disk_report.row_key(r), in_words(r, "ko"), in_words(r, "en"), disk_report.told_of(r, disk_report.row_key(r)),
             disk_report.dm_text(r), disk_report.dm_text(r, holds=True)]
            for r in rows
        ],
        "owned": [
            [disk_report.project_key(r), disk_report.told_of(r, disk_report.project_key(r)), disk_report.project_dm_text(r, data)]
            for r in owned
        ],
        "owned_by": [disk_report.project_key(r) for r in disk_report.projects_owned(data, user)],
        "announced": disk_report.announced_note(data),
        "users_on": [[u for u, _ in disk_report.users_of(data, k)[0]] for k in data["disks"]],
    }  # fmt: skip


def disk_card(url, now, since, day, people, stale_days):
    data = disk_report.collect(Prometheus(url), now, since)
    if data is None:
        return None
    (text, blocks), thread = disk_report.render(data, day, people=people, stale_days=stale_days)
    return [text, blocks, thread]


def purge(url, last, now):
    return [
        [*k, {**e, "bytes": float(e["bytes"])}, disk_report.purge_key(k, e), disk_report.purge_dm_text(k, e), disk_report.purge_again(e, last, now)]
        for k, e in disk_report.collect_purge(Prometheus(url))["due"].items()
    ]  # fmt: skip


def removed(url, parts):
    return [
        [*k, {**e, "bytes": float(e["bytes"])}, disk_report.removed_key(k, e), disk_report.removed_dm_text({**e, "parts": parts})]
        for k, e in disk_report.collect_removed(Prometheus(url)).items()
    ]  # fmt: skip


def told(record, missed):
    at = disk_report.purge_told_at(record)
    return [sorted([*k, float(t)] for k, t in at.items()), disk_report.purge_told_metrics(record, missed)]


def disk_words(holds, starts, used, before, language):
    with i18n.language(language):
        return [
            disk_report.consequences(holds),
            disk_report.starts_text({"from": starts}),
            disk_report.change(used, before),
        ]


def io(url, mounts, minutes, window, user, seconds, busy):
    data = io_report.collect(Prometheus(url), mounts, minutes, window, user)
    heavy = io_report.heavy(data, seconds)
    return {
        **data,
        "people": [{**p, "key": io_report.user_key(p)} for p in data["people"]],
        "heavy": [io_report.user_key(p) for p in heavy],
        "saturated": [[s["mount"], s["busy"]] for s in io_report.saturated(data, busy, heavy)],
    }


def source(s):
    """TAKE of a login: all of it where no cancel says how much."""
    take = float(s.get("take", 1)) if "login" in s else None
    return [io_report.source_id(s), io_report.source_line(s), float(s["share"]), float(s["proven"]), take]


def cancel(person, share, gone, logins, slow):
    """What a cancel would take of PERSON, and what they are told of it, each login by the
    process its node ended."""
    unproven = []
    took = io_report.targets(person, share, set(gone), set(logins), unproven)
    rows = [{"pid": 7, "comm": "rsync", "part": 0.5}]
    went = [s for t in took for s in (io_report.ended(t, rows) if "login" in t else [t])]
    text = io_report.cancelled_text(person, went, share, slow, 86400, 7260)
    lists = (io_report.parts(person), io_report.parts(person, set(gone)), took, unproven)
    return [*([source(s) for s in found] for found in lists), text]


def login_load(url, person, host):
    prom = Prometheus(url)
    return float(io_report.login_load(prom, person["user"], person["mount"], host, person["measure"]))


def io_words(share, nodes, at, language):
    with i18n.language(language):
        return [io_report.percent(share), io_report.slow_words(at), io_report.over_words(share, at, nodes)]


def judged(url):
    found = io_report.judged(Prometheus(url))
    return found and [found["share"], found["slow_nodes"]]


def in_both(function, item):
    said = []
    for language in ("ko", "en"):
        with i18n.language(language):
            said.append(function(item))
    return said


def alerts(url, user):
    out = []
    for item in person_alerts.collect(Prometheus(url), user):
        said = [
            item["rule"],
            item["user"],
            item["host"],
            in_both(person_alerts.fact, item),
            in_both(person_alerts.follows, item),
        ]
        key = person_alerts.key(item)
        said += [person_alerts.rule_of(key), key, person_alerts.told(item), person_alerts.dm_text(item)]
        item["limit"] = "노드당 GPU 4, 8장"
        said.append(person_alerts.dm_text(item))
        item["labels"][person_alerts.OUTCOME] = person_alerts.CANCELLED
        out.append([*said, person_alerts.dm_text(item), person_alerts.key(item), person_alerts.told(item)])
    return out  # fmt: skip


def limits(url, language):
    prom = Prometheus(url) if url is not None else None
    with i18n.language(language):
        return [[r, person_alerts.forbids(r), person_alerts.limit(r, prom)] for r in person_alerts.TEXTS]


def overview(user, uid, url, language, here, now):
    with i18n.language(language):
        rows = rules.overview(
            user, rules.load_config(), uid, Prometheus(url) if url else None, now=now, here=here
        )
        return [rules.exit_status(rows), rules.as_dict(rows)]


CALLS = {
    "jobs": jobs,
    "gpus": gpus,
    "idle": idle,
    "idle_now": idle_now,
    "rule": rule,
    "disk": disk,
    "disk_card": disk_card,
    "purge": purge,
    "removed": removed,
    "told": told,
    "disk_words": disk_words,
    "io": io,
    "cancel": cancel,
    "login_load": login_load,
    "io_words": io_words,
    "quoted": io_report.quoted,
    "judged": judged,
    "alerts": alerts,
    "limits": limits,
    "overview": overview,
}


def main():
    for line in sys.stdin:
        name, *arguments = json.loads(line)
        try:
            said = {"ok": CALLS[name](*arguments)}
        except (NoAnswer, RuntimeError, OSError, ValueError) as e:
            said = {"no": str(e)}
        print(json.dumps(said), flush=True)


if __name__ == "__main__":
    main()
