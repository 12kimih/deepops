"""usage storage: your space on each filesystem against its levels, your folders worth
cleaning, and your files on the scratch space due to be cleaned up, with their dates.
The exit status is the disk and scratch rules' for you (cluster_tools.rules).

All from Prometheus (prometheus_url in the site file), the series the cluster already
keeps; nothing is measured here:
  space    roles/disk_quota's metrics: the bytes and files each person holds on each
           counted filesystem, the warn level (shown, no DM) and the hard limit (the kernel
           refuses the write that would pass it, which over NFS a program sees at a later
           write, fsync or close; an announced one from its moment)
  folders  the folders worth cleaning (cluster_tools.cleanup: unused past the stale
           period), the largest and longest unused first
  sizes    every folder of the person's (one level below their home or a collaboration
           folder) with its size and files, the largest first, from the same scan: what
           a du of the home would say, without its load on the disk
  shared   the parts of a shared tree that are yours (the shared data you asked for,
           by its ledger: cluster_tools.shared_data), the largest first
and the scratch cleanup's list of your files (cluster_tools.scratch_space), each looked
at again, so one used since shows as spared. Your I/O: usage io.
The Grafana dashboard "Storage by person" (scripts/dashboards/storage_person.py)
draws the same queries (space, folders below) over time, for the person picked.
Python 3.9 or newer, standard library only.
"""

import sys
import time

from . import rules, shares
from .usage import JSON_NOTE
from .cli import Command, Opt, opt_json, opt_user, run_main
from .exits import CANNOT_RUN, UNKNOWN
from .disk_report import USAGE, exports, host_of, place_key, starts_at, where
from .io_report import quoted
from .render import Grid, size, width

# The person's series. SELECTOR is a PromQL label matcher on the person: user="kim"
# here, user=~"$user" on the dashboard, so both read one definition.
SPACE = (
    # (figure, metric, kind label or None)
    ("used", "disk_quota_used_bytes", None),
    ("warn", "disk_quota_limit_bytes", "warn"),
    ("hard", "disk_quota_limit_bytes", "hard"),
    ("files", "disk_quota_used_inodes", None),
    ("file_warn", "disk_quota_limit_inodes", "warn"),
    ("file_hard", "disk_quota_limit_inodes", "hard"),
)
# A limit announced and not enforced yet: the time the kernel holds it from (not drawn).
STARTS = "disk_quota_limit_from_timestamp_seconds"
# A temporary larger limit approved for the person (people.yml disk_quota_exceptions):
# its factor and its days, from and until (the limit is back at until).
EXCEPTION = (
    ("factor", "disk_quota_exception_factor"),
    ("from", "disk_quota_exception_from_timestamp_seconds"),
    ("until", "disk_quota_exception_until_timestamp_seconds"),
)
# A temporary increase the person asked for (cluster_tools.quota_increase): what it adds,
# and its end once told.
INCREASE = (
    ("bytes", "disk_quota_increase_bytes"),
    ("until", "disk_quota_increase_until_timestamp_seconds"),
)
FOLDERS = (("bytes", "disk_cleanup_candidate_bytes"), ("unused_days", "disk_cleanup_candidate_unused_days"))
# Each person's folders by size (cluster_tools.cleanup Folders.sized: their largest one
# by one, the rest of theirs as one figure).
SIZES = (("bytes", "disk_folder_bytes"), ("files", "disk_folder_files"))
REST = (
    ("bytes", "disk_folder_rest_bytes"),
    ("files", "disk_folder_rest_files"),
    ("folders", "disk_folder_rest_folders"),
)
# When each filesystem's folders were last weighed (cluster_tools.cleanup): the folders
# are as of then, and each filesystem is scanned on its own schedule.
SCANNED = "max by (host, filesystem) (disk_cleanup_scan_timestamp_seconds)"
# The parts of a project's tree a person holds (the shared data's entries they asked for).
PARTS = "disk_quota_project_part_bytes"


def parts(user):
    """The person's parts of every shared tree, by host, filesystem, project and part."""
    return f'max by (host, filesystem, project, part) ({PARTS}{{user={quoted(user)}, held="person"}})'


def space(selector):
    """{figure: expr}: the person's bytes, files and levels by host and filesystem."""
    out = {}
    for figure, metric, kind in SPACE:
        matchers = selector + (f', kind="{kind}"' if kind else "")
        out[figure] = f"max by (host, filesystem) ({metric}{{{matchers}}})"
    return out


def folders(selector):
    """{figure: expr}: the person's folders worth cleaning, by host, filesystem and path."""
    return {figure: f"max by (host, filesystem, path) ({metric}{{{selector}}})" for figure, metric in FOLDERS}


def sizes(selector):
    """{figure: expr}: the person's folders by size, by host, filesystem and path."""
    return {figure: f"max by (host, filesystem, path) ({metric}{{{selector}}})" for figure, metric in SIZES}


def rest(selector):
    """{figure: expr}: what the person's folders not listed one by one hold together."""
    return {figure: f"max by (host, filesystem) ({metric}{{{selector}}})" for figure, metric in REST}


# What the cluster does not run, the help leaves out (cli.said): the shared data and the
# collaboration folders where it has no shared space, the scratch files where it has no
# scratch space.
NOTES = [
    (
        "Sources, all read from Prometheus (nothing is measured here):\n"
        "  space    the disk quota metrics: bytes and files on each counted filesystem, the warn\n"
        "           level (a notice) and the limit (the kernel refuses the write past it; over\n"
        "           NFS the error comes at a later write, at fsync or at close, so check them; a\n"
        "           limit announced and not enforced yet, from the moment shown with it).\n"
        "           The host itself answers `quota -s` with the live figures. An exception\n"
        "           (a larger limit approved for a while) shows its factor and its end.\n"
        "  folders  the folders worth cleaning: unused past the stale period, the largest and\n"
        "           longest unused first, from each filesystem's last scan (its time shown; the\n"
        "           scans run on their own schedules, not daily everywhere).\n"
        "  sizes    all your folders by size (one level below your home), the largest first,\n"
        "           with their files, as of the same scan: read it instead of running du,\n"
        "           which loads the disk for everyone. Your home's own files (not in a folder)\n"
        "           are the row of the home itself; past the largest folders the rest are one\n"
        "           row.",
        ("shared", " Your folders in a collaboration folder are listed as well."),
        "\n",
        (
            "shared",
            "  shared   the shared data you asked for (its ledger records who), the largest first:\n"
            "           what a notice about the shared data's budget is about.\n",
        ),
        (
            "scratch",
            "  scratch  the scratch cleanup's list of your files unused for its stale period, each\n"
            "           with the date it goes unless you use it (read or write) before.\n",
        ),
        'The Grafana dashboard "Storage by person" shows the same series over time.',
    ),
]

COMMAND = Command(
    USAGE,
    (
        "your space and files against their limits",
        ("folders", ", folders worth cleaning"),
        ("scratch", ", scratch files due to go"),
    ),
    [
        opt_user("someone else's figures instead of yours", metavar="NAME"),
        Opt(
            "--top",
            metavar="N",
            type=int,
            default=10,
            help=("rows per table of folders", ("scratch", " and scratch files"), " (default 10)"),
        ),
        opt_json(
            ("one object, schema 1 (below): space, folders, sizes, scans, shared", ("scratch", ", scratch"))
        ),
    ],
    usage=f"{USAGE} [OPTIONS]",
    machine="--json",
    notes=[*NOTES, JSON_NOTE],
    summary_ko=(
        "내 사용량과 파일 수, 경고 수준과 한도",
        ("folders", ", 정리 후보 폴더"),
        ("scratch", ", 정리 예정 /scratch 파일"),
    ),
    judges=True,
)


def _series(api, expr, labels):
    """{(host, *LABELS): value} of the instant query EXPR."""
    return {
        (host_of(r["metric"]),) + tuple(r["metric"].get(n, "") for n in labels): float(r["value"][1])
        for r in api.query(expr)
    }


def collect(api, user, top):
    """The person's figures: space rows and folders, each list sorted."""
    selector = f"user={quoted(user)}"
    shared = exports(api)
    figures = {}
    for figure, expr in space(selector).items():
        for k, v in _series(api, expr, ("filesystem",)).items():
            figures.setdefault(k, dict.fromkeys(f for f, _, _ in SPACE))[figure] = v
    starts = _series(api, f"max by (host, filesystem) ({STARTS}{{{selector}}})", ("filesystem",))
    exceptions = {}
    for figure, metric in EXCEPTION:
        for k, v in _series(
            api, f"max by (host, filesystem) ({metric}{{{selector}}})", ("filesystem",)
        ).items():
            exceptions.setdefault(k, {})[figure] = v if figure == "factor" else int(v)
    increases = {}
    for figure, metric in INCREASE:
        for k, v in _series(
            api, f"max by (host, filesystem) ({metric}{{{selector}}})", ("filesystem",)
        ).items():
            increases.setdefault(k, {})[figure] = int(v)
    rows = [
        {"where": where(*k, k in shared), **f, **({"increase": increases[k]} if increases.get(k, {}).get("bytes") else {}), **({"from": int(starts[k])} if starts.get(k) else {}),
         **({"exception": exceptions[k]} if len(exceptions.get(k, {})) == len(EXCEPTION) else {})}
        for k, f in sorted(figures.items(), key=lambda r: place_key(r[0]))
        if f["used"] is not None
    ]  # fmt: skip
    found = {}
    for figure, expr in folders(selector).items():
        for k, v in _series(api, expr, ("filesystem", "path")).items():
            found.setdefault(k, {})[figure] = v
    kept = [
        {
            "where": where(h, fs, (h, fs) in shared),
            "path": p,
            "bytes": f.get("bytes") or 0,
            "unused_days": int(f.get("unused_days") or 0),
        }
        for (h, fs, p), f in found.items()
    ]
    kept.sort(key=lambda c: (-(c["bytes"] * c["unused_days"]), c["path"]))
    scans = [
        {"where": where(h, fs, (h, fs) in shared), "time": int(v)}
        for (h, fs), v in sorted(
            _series(api, SCANNED, ("filesystem",)).items(), key=lambda r: place_key(r[0])
        )
    ]
    sized = {}
    for figure, expr in sizes(selector).items():
        for k, v in _series(api, expr, ("filesystem", "path")).items():
            sized.setdefault(k, {})[figure] = v
    by_size = [
        {"where": where(h, fs, (h, fs) in shared), "path": p,
         "bytes": f.get("bytes") or 0, "files": int(f.get("files") or 0)}
        for (h, fs, p), f in sized.items()
    ]  # fmt: skip
    by_size.sort(key=lambda c: (-c["bytes"], c["path"]))
    others = {}
    for figure, expr in rest(selector).items():
        for k, v in _series(api, expr, ("filesystem",)).items():
            others.setdefault(k, {})[figure] = v
    by_size += [
        {"where": where(h, fs, (h, fs) in shared), "path": "",
         "folders": int(f.get("folders") or 0), "bytes": f.get("bytes") or 0, "files": int(f.get("files") or 0)}
        for (h, fs), f in sorted(others.items(), key=lambda r: place_key(r[0]))
    ]  # fmt: skip
    mine = [
        {"where": where(h, fs, (h, fs) in shared), "project": project, "part": part, "bytes": v}
        for (h, fs, project, part), v in _series(api, parts(user), ("filesystem", "project", "part")).items()
    ]
    mine.sort(key=lambda p: (-p["bytes"], p["project"], p["part"]))
    return {
        "user": user, "space": rows, "folders": kept[:top], "sizes": by_size, "scans": scans, "shared": mine[:top],
    }  # fmt: skip


def _level(used, warn, hard):
    """The style of a usage against its levels: at the limit, past the warn level, else."""
    if hard and used >= hard:
        return "crit"
    return "warn" if warn and used > warn else "text"


def _count(n):
    return "-" if not n else f"{n:,.0f}"


def _bytes(n):
    return "-" if not n else size(n)


def _when(seconds):
    """A scan's time, local, to the minute."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def _day(seconds):
    """A day (an exception's from or until, its local midnight) as YYYY-MM-DD."""
    return time.strftime("%Y-%m-%d", time.localtime(seconds))


def exception_text(row, now):
    """What the person's exception on ROW's filesystem does at NOW, or "": the factor and
    its end while it holds, its start before, that it ended after."""
    exc = row.get("exception")
    if not exc:
        return ""
    factor = f"{exc['factor']:g}"
    if now >= exc["until"]:
        return f"{row['where']}: the exception (limit x{factor}) ended on {_day(exc['until'])}"
    if now < exc["from"]:
        return f"{row['where']}: limit x{factor} from {_day(exc['from'])} until {_day(exc['until'])}"
    return f"{row['where']}: limit x{factor} (an exception) until {_day(exc['until'])}, then back"


def increase_text(row):
    """What a temporary increase adds on ROW's filesystem, and its end once told, or ""."""
    more = row.get("increase")
    if not more:
        return ""
    until = f" until {_when(more['until'])}, then back" if more.get("until") else ""
    return f"{row['where']}: limit +{size(more['bytes'])} (a temporary increase){until}"


def _heading(theme, title, tally):
    """A section heading with nothing under it, its tally beside the title as a table's."""
    plain = "   ".join(t for t, _ in tally)
    return theme.section(
        title, min(2 + width(theme.g["sec"]) + width(title) + 3 + width(plain), theme.cols), tally
    )


def _scanned(data, rows):
    """When the filesystems ROWS are on were scanned, as a tally entry, or []."""
    shown = {c["where"] for c in rows}
    scanned = [f"{s['where']} {_when(s['time'])}" for s in data.get("scans", []) if s["where"] in shown]
    return [("scanned " + ", ".join(scanned), "muted")] if scanned else []


def render(data, theme, now=None):
    now = time.time() if now is None else now
    who = data["user"]
    out = []
    grid = Grid(theme, ["WHERE", "USED", "WARN", "LIMIT", "FILES", "WARN", "LIMIT"],
                align=["l", "r", "r", "r", "r", "r", "r"],
                groups=[("SPACE", 1, 3), ("FILES", 4, 6)], wrap=[0])  # fmt: skip
    for r in data["space"]:
        start = f" from {starts_at(r)}" if r.get("from") else ""
        grid.row(
            [
                (r["where"], "text"),
                (size(r["used"]), _level(r["used"], r["warn"], r["hard"])),
                (_bytes(r["warn"]), "muted"),
                (_bytes(r["hard"]) + start, "muted"),
                (_count(r["files"]), _level(r["files"] or 0, r["file_warn"], r["file_hard"])),
                (_count(r["file_warn"]), "muted"),
                (_count(r["file_hard"]) + (start if r["file_hard"] else ""), "muted"),
            ]
        )
    title = f"Disk usage of {who}"
    notes = [(t, "warn") for r in data["space"] for t in (exception_text(r, now), increase_text(r)) if t]
    if data["space"]:
        out.append(grid.render(title, [("warn: a notice   limit: writes refused", "sub"), *notes]))
    else:
        out.append(_heading(theme, title, [(f"no space of {who} is counted on any filesystem", "muted")]))
    if data["folders"]:
        grid = Grid(theme, ["FOLDER", "SIZE", "UNUSED", "WHERE"], align=["l", "r", "r", "l"], wrap=[0, 3])
        for c in data["folders"]:
            grid.row([(c["path"], "text"), (size(c["bytes"]), "text"),
                      (f"{c['unused_days']}d", "text"), (c["where"], "muted")])  # fmt: skip
        tally = [("unused the longest and largest first", "sub"), *_scanned(data, data["folders"])]
        out.append(grid.render("Folders worth cleaning", tally))
    if data.get("sizes"):
        grid = Grid(theme, ["FOLDER", "SIZE", "FILES", "WHERE"], align=["l", "r", "r", "l"], wrap=[0, 3])
        for c in data["sizes"]:
            name = c["path"] or f"{c['folders']:,} smaller folders"
            grid.row([(name, "text" if c["path"] else "muted"), (size(c["bytes"]), "text"),
                      (_count(c["files"]), "text"), (c["where"], "muted")])  # fmt: skip
        tally = [("the largest first, as of the scan: no du needed", "sub"), *_scanned(data, data["sizes"])]
        out.append(grid.render("Your folders by size", tally))
    if data.get("shared"):
        grid = Grid(theme, ["FOLDER", "SIZE", "PROJECT", "WHERE"], align=["l", "r", "l", "l"], wrap=[0, 2, 3])
        for p in data["shared"]:
            grid.row([(p["part"], "text"), (size(p["bytes"]), "text"),
                      (p["project"], "text"), (p["where"], "muted")])  # fmt: skip
        out.append(grid.render("Shared data of yours", [("what you asked for, the largest first", "sub")]))
    return "\n".join(out) + "\n"


def scratch(user, cfg, top, now):
    """The scratch cleanup's list of USER's files (scratch_space.listed, or why it cannot be
    read as "unread"); None where this cluster has no scratch space, or it is not mounted
    here."""
    from . import scratch_space

    part = cfg.get("scratch")
    if not part:
        return None
    root = part["root"]
    if not shares.answers(root, seconds=5):
        return {"unread": "it does not answer now", "root": root}
    if not shares.is_dir(root):
        return None
    try:
        found = scratch_space.listed(scratch_space.Host(), root, user, now, top=top)
    except PermissionError:
        # The list is in the person's own directory: the counts above are for everyone.
        return {"unread": f"it is in {user}'s own directory, which only they can read", "root": root}
    return {**(found or {"count": 0, "files": 0, "bytes": 0, "entries": []}), "root": root}


def _status(entry, removes):
    """What becomes of ENTRY of the scratch cleanup's list, as (text, style)."""
    if entry["state"] == "goes":
        return f"{'goes' if removes else 'would go'} {entry['date']}", "warn" if removes else "text"
    if entry["state"] == "spared":
        return f"spared (used {entry['used']})", "ok"
    return ("listed, no date" if entry["state"] == "listed" else "gone"), "muted"


def render_scratch(found, theme):
    """The scratch cleanup's list (scratch), and under it what keeps an entry of it."""
    title = f"Files unused on {found['root']}"
    if found.get("unread"):
        return _heading(theme, title, [(f"not shown: {found['unread']}", "muted")]) + "\n"
    if not found["count"]:
        return _heading(theme, title, [("none listed for removal", "muted")]) + "\n"
    grid = Grid(theme, ["PATH", "SIZE", "FILES", "STATUS"], align=["l", "r", "r", "l"], wrap=[0, 3])
    entries, removes = found["entries"], found["removes"]
    for e in entries:
        grid.row([(e["path"], "text"), (size(e["bytes"]), "text"), (_count(e["files"]), "text"),
                  _status(e, removes)])  # fmt: skip
    more = found["count"] - len(entries)
    if more:
        rest = {k: found[k] - sum(e[k] for e in entries) for k in ("bytes", "files")}
        grid.row([(f"{more:,} more", "muted"), (size(rest["bytes"]), "text"),
                  (_count(rest["files"]), "text"), ("", "muted")])  # fmt: skip
    tally = [(f"unused for {found['stale_days']} days", "sub"),
             (f"{found['files']:,} files, {size(found['bytes'])}", "muted")]  # fmt: skip
    notes = ["Using an entry (reading or writing it) before its date keeps it. A folder (ending in /)"
             " goes whole, and using any file in it keeps it whole."]  # fmt: skip
    if found["above_fill"]:
        notes.append(f"Dates are given while {found['root']} is over {100 * found['above_fill']:g}% full, to"
                     " what is unused longest, and you get a DM. Without a date nothing goes.")  # fmt: skip
    if not removes:
        notes.append("The cleanup only reports now: nothing is removed, a date is when it would be.")
    return "\n".join([grid.render(title, tally), *(theme.note([(n, "muted")]) for n in notes)]) + "\n"


def main(argv=None):
    from .usage import context, emit, table

    args, theme = COMMAND.parse(argv)

    def body():
        if args.top < 1:
            print(f"{USAGE}: --top takes a whole number from 1", file=sys.stderr)
            return CANNOT_RUN
        user, _, cfg, api = context(args.user)
        if api is None:
            print(f"{USAGE}: no prometheus_url", file=sys.stderr)
            return UNKNOWN
        now = time.time()
        data = {**collect(api, user, args.top), "scratch": scratch(user, cfg, args.top, now)}
        rows = [rules.disk(user, cfg, api, now), rules.scratch(user, cfg, api, now)]
        text = table(rows, theme, f"Storage of {user}") + render(data, theme, now)
        if data["scratch"]:
            text += render_scratch(data["scratch"], theme)
        data.pop("user", None)
        return emit(USAGE, user, rows, args, theme, text, **data)

    return run_main(USAGE, body)


if __name__ == "__main__":
    sys.exit(main())
