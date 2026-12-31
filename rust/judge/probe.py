"""The shared functions of the package, judged one by one: the Python's and the Rust's (the
binary ct-probe) called with the same made-up values, and their answers compared.

FUNCTIONS names each function the two have, with the Python that answers for it; made_up()
gives the values. Both languages keep these for good, since Ansible's plugins read the
Python's: run at each check (scripts/check.sh), this is what says that they still agree.
"""

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import (
    accounts,
    blockdev,
    cleanup,
    config,
    dates,
    enforcement,
    files,
    fstypes,
    gres_topology,
    i18n,
    job_cgroup,
    live,
    mariadb,
    order,
    pools,
    procfs,
    prom,
    render,
    shares,
    site,
    sizes,
    slurm,
    state,
    vocab,
)  # noqa: E402, F401

import probe_storage  # noqa: E402

ROUNDS = 400  # calls of each function with made-up values, beside those written down


def _said(language, make):
    with i18n.language(i18n.EN_LANG if language == "en" else i18n.KO_LANG):
        return make()


def _paint(flavour, depth):
    t = render.Theme(flavour, True, depth if depth in (24, 16) else 256)
    return [
        t.paint(role, "x") for role in ("text", "head", "rule", "self", "ok", "warn", "hot", "crit", "acc")
    ]


def _note(flavour, cols, first, second):
    return render.Theme(flavour, False, cols=cols).note([(first, ""), (second, "")])


def _host_order(names, hosts):
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump({"hosts": hosts}, f)
        f.flush()
        return sorted(names, key=lambda n: site.host_key(n, f.name))


def _midnight(t):
    day = time.localtime(t)
    return int(time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1)))


def _mode(value, any_):
    return enforcement.mode(value, "mode", "x.json", enforcement.SETTINGS if any_ else enforcement.MODES)


def _config(path):
    return config.require(
        path,
        {"url": str, "days": int},
        {
            "share": (int, float),
            "part": float,
            "level": (int, float, type(None)),
            "marks": (list, type(None)),
            "on": bool,
            "names": list,
        },
        {"old": "2026-12-01"},
    )


def _prom_parse(text):
    return {
        prom.series(name, dict(labels), ""): value
        for (name, labels), value in sorted(prom.parse(text).items())
    }


def _node_state(state):
    return {"class": vocab.node_class(state), "open": vocab.node_schedulable(state), "full": vocab.node_state(state),
            "base": vocab.node_base(state), "drain": vocab.node_drain(state), "out": vocab.node_unavailable(state)}  # fmt: skip


def _job_state(state):
    return {"code": vocab.job_code(state), "holds": vocab.job_holds(state), "active": vocab.job_active(state)}


def _parser(spec, parser):
    for a in spec["args"]:
        kw = {k: a[k] for k in ("help", "metavar", "choices", "required") if k in a}
        if a["kind"] == "flag":
            kw["action"] = "store_true"
        elif a["kind"] == "optional":
            kw.update(nargs="?", default=a["default"])
        elif "default" in a:
            kw["default"] = a["default"]
        if a.get("int"):
            kw["type"] = _int_text
        (parser.exclusive if a.get("alone") else parser).add_argument(*(a.get("flags") or [a["name"]]), **kw)
    if spec.get("subs"):
        subs = parser.add_subparsers(dest="command", required=True)
        for sub in spec["subs"]:
            helped = {"help": sub["help"]} if sub["help"] else {}  # "": it has none
            _parser(
                sub,
                _grouped(sub, subs.add_parser(sub["name"], description=sub["description"], **helped)),
            )
    return parser


def _grouped(spec, parser):
    if spec.get("exclusive"):
        parser.exclusive = parser.add_mutually_exclusive_group()
    return parser


def _int_text(text):
    int(text)
    return text


_int_text.__name__ = "int"


def _plain(spec, words):
    out, err = io.StringIO(), io.StringIO()
    parser = _parser(
        spec, _grouped(spec, argparse.ArgumentParser(prog="prog", description=spec["description"]))
    )
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            args = vars(parser.parse_args(words))
        except SystemExit as e:
            if e.code:
                raise ValueError(err.getvalue().rstrip("\n")) from None
            return out.getvalue()
    return {k: v for k, v in sorted(args.items()) if v is not None}


def _folders(bases, files, stale, top):
    folders = cleanup.Folders(bases)
    for path, owner, size, used in files:
        folders.touch(path, used) if size is None else folders.add(path, owner, size, used)
    values = cleanup.values("home", folders.ranked(2e9, stale, top), 2e9, folders.sized(top))
    return [prom.render(values), dict(sorted(folders.under("/home/a").items()))]


def _failed(argv, how, number):
    """The words of a program that failed, as cluster_tools.proc raises it."""
    if how == "ended":
        return str(subprocess.CalledProcessError(number, argv))
    if how == "timeout":
        return str(subprocess.TimeoutExpired(argv, number))
    return str(OSError(number, os.strerror(number), argv[0]))


def _count(path, text, add, n, put, first, drop):
    Path(path).write_text(text)
    dropped = files.count_in_textfile(
        path, dict.fromkeys(prom.parse(add), n), prom.parse(put), prom.parse(first), sorted(prom.parse(drop))
    )
    return [Path(path).read_text(), [prom.series(name, dict(labels), "") for name, labels in dropped]]


def _people(text, services, uids):
    with tempfile.TemporaryDirectory() as directory:
        defs, facts = Path(directory, "login.defs"), Path(directory, "cluster.json")
        defs.write_text(text)
        facts.write_text(json.dumps({"service_uids": services}))
        try:
            first, last, own = accounts.uid_min(defs), accounts.uid_max(defs), accounts.service_uids(facts)
        except config.ConfigError:
            return None
        return [[uid < first or uid in own, accounts.is_person(uid, first, last, own)] for uid in uids]


def _process(directory, content):
    """What procfs reads in a file of a process, and of its status, whatever its bytes."""
    own = Path(directory, "7")
    own.mkdir(parents=True)
    (own / "comm").write_bytes(content.encode("latin-1"))
    text = procfs.read(str(own / "comm"))
    said = procfs.fields(text)
    return [
        text,
        procfs.lines(text),
        said.get("Name"),
        said.get("Uid"),
        procfs.uid(text),
        procfs.comm(directory, 7),
        procfs.comm(directory, 8),
    ]


def _disk(mount, sys_root):
    try:
        disk = blockdev.disk_of(mount, sys_root)
    except blockdev.Unusable as e:
        disk = str(e)
    return [disk, blockdev.whole_disk_of(mount, sys_root)]


def _off_default(job, text, nodes, config, gpu_jobs, cpu_jobs):
    return slurm.off_default(
        job, slurm.partition_defaults(text), {"nodes": nodes}, config, gpu_jobs, cpu_jobs
    )


def _one_pool(kind, text):
    """The records of a reply once each partition's twin stands under its name."""
    return slurm.parse(kind, text)[slurm.QUERIES[kind][1]]


def _listing(directory):
    """The files of DIRECTORY with what each holds."""
    return {p.name: p.read_text() for p in sorted(Path(directory).iterdir())}


def _hold(directory, who, held_by):
    """A state file asked for while another has it, and once it is free."""
    path, said = str(Path(directory, "a", "state.json")), []
    if held_by is not None:
        with files.held(path, held_by, 0), files.held(path, who, 0) as theirs:
            said.append(theirs)
    with files.held(path, who, 0) as theirs:
        said.append(theirs)
    return [said, _listing(Path(path).parent)]


def _state(directory, text, steps):
    """A document as it stands, then changed: STEPS of [key, value, fails, partial]."""
    path = Path(directory, "a", "doc.json")
    if text is not None:
        path.parent.mkdir(parents=True)
        path.write_text(text)
    said = [state.read(str(path), None)]
    for key, value, fails, partial in steps:
        try:
            with (
                contextlib.redirect_stderr(io.StringIO()),
                state.locked(str(path), {}, partial=partial) as doc,
            ):
                doc[key] = value
                if fails:
                    raise ValueError("stopped")
            said.append("changed")
        except ValueError as e:
            said.append(str(e))
    return [said, _listing(path.parent) if path.parent.exists() else {}]


def _mount_at(directory, links, mounted, path):
    """What a path is on: LINKS [[name, target]] made in a directory of its own, MOUNTED [[name, type]]
    the mounts of a made-up table there, "@" that directory."""
    top = str(Path(directory, "a"))
    os.makedirs(f"{top}/p/q")
    for name, target in links:
        if not os.path.lexists(f"{top}/{name}"):
            os.symlink(target.replace("@", top), f"{top}/{name}")
    table = "1 0 8:1 / / rw - xfs /dev/a rw\n" + "".join(
        f"{n} 1 0:{n} / {top}/{name} rw shared:{n} - {kind} x rw\n"
        for n, (name, kind) in enumerate(mounted, 2)
    )
    found = shares.at(path.replace("@", top), table)
    base = os.path.basename(directory)  # a way that leads above it names it again
    place, mount, *below = (
        each.replace(top, "@").replace(directory, "%").replace(base, "own")
        for each in (found["place"], found["mount"], *shares.below(path.replace("@", top), table))
    )
    return [place, mount, found["network"], sorted(below)]


def _rename(directory, other, missing):
    """An entry renamed after it was looked at; with OTHER, another has its name by then."""
    base = Path(directory)
    base.mkdir()
    (base / "from").mkdir()
    (base / "to").mkdir()
    (base / "from/x").write_text("seen")
    source, target = (os.open(base / name, os.O_RDONLY) for name in ("from", "to"))
    try:
        with files.held_open("x", dir_fd=source) as seen:
            if other or missing:
                (base / "from/x").unlink()
            if other:
                (base / "from/x").write_text("another")
            try:
                moved = files.rename_seen("x", "y", seen, src_dir_fd=source, dst_dir_fd=target)
            except OSError as e:
                moved = e.strerror
    finally:
        os.close(source)
        os.close(target)
    return [moved, _listing(base / "from"), _listing(base / "to")]


def _jobs_in_order(jobs, facts, rules):
    """The ids of JOBS as a site of these FACTS and usage RULES has them."""
    with (
        mock.patch.object(site, "info", lambda *_: facts),
        mock.patch.object(order, "_rules", lambda _: rules),
    ):
        return [j["job_id"] for j in sorted(jobs, key=order.record)]


FUNCTIONS = {
    "failed": _failed,
    "people": _people,
    "between": lambda first, last, services, uids: [
        accounts.is_person(uid, first, last, set(services)) for uid in uids
    ],
    "process": _process,
    "strerror": os.strerror,
    "disk": _disk,
    "device_name": blockdev.device_name,
    "partition_defaults": slurm.partition_defaults,
    "own_partition": slurm.own_partition,
    "job_unrunnable": slurm.job_unrunnable,
    "of_before": slurm.of_before,
    "elsewhere": slurm.elsewhere,
    "one_pool": _one_pool,
    "off_default": _off_default,
    "job_ends": lambda jobs: {k: None if v == math.inf else v for k, v in slurm.job_ends(jobs).items()},
    "hold": _hold,
    "state": _state,
    "rename_seen": _rename,
    "mount_at": _mount_at,
    "count_series": _count,
    "plain": _plain,
    "cgroup": lambda text: list(job_cgroup.classify(text)),
    "job_path": job_cgroup.job_path,
    "job_owner": lambda uids: job_cgroup.owner(Counter(uids)),
    "gres_files": gres_topology.files,
    "gres_lines": lambda text, node: list(gres_topology.node_records(text, node)),
    "autodetect": gres_topology.autodetect_type,
    "network_fstype": fstypes.network_fstype,
    "unescaped": cleanup.unescape_mount,
    "clock_known": lambda path, access, text: list(
        cleanup.clock_known(path, "access" if access else "modification", text)
    ),
    "folders": _folders,
    "project_values": lambda uses, days: prom.render(cleanup.project_values("home", uses, days)),
    "hexed": mariadb.hexed,
    "json": json.loads,
    "dumps": lambda v, indent, unicode, keys: json.dumps(
        v, indent=indent, ensure_ascii=not unicode, sort_keys=keys
    ),
    "printable": render.printable,
    "of_file": lambda codes: io.TextIOWrapper(io.BytesIO(bytes(codes)), encoding="utf-8").read(),
    "digest": lambda name, text: hashlib.new(name, text.encode()).hexdigest(),
    "digest_read": lambda name, text: hashlib.new(name, text.encode()).hexdigest(),
    "repr": repr,
    "float_repr": lambda x: repr(float(x)).replace("nan", "nan"),
    "general": lambda x, n: f"{float(x):.{n}g}",
    "round": round,
    "round_to": lambda x, n: round(float(x), n),
    "floor_div": lambda a, b: a // b,
    "grouped": lambda n: f"{n:,}",
    "parse_int": int,
    "parse_float": float,
    "strip": str.strip,
    "word_characters": lambda text: "".join(re.findall(r"\w", text)),
    "words": str.split,
    "lines": str.splitlines,
    "glob": fnmatchcase,
    "shell_words": lambda s: __import__("shlex").split(s),
    "reason": os.strerror,
    "natural": lambda names: sorted(names, key=site.natural),
    "width": render.width,
    "truncated": render.trunc,
    "wrap": render.wrap,
    "balanced": render.balanced,
    "duration": render.duration,
    "span": lambda n, lang: _said(lang, lambda: render.span(n)),
    "size": render.size,
    "count": lambda n, lang: _said(lang, lambda: render.count(n)),
    "files": lambda n, lang: _said(lang, lambda: render.files(n)),
    "paint": _paint,
    "bar": lambda f, used, total, cols: render.Theme(f, False).bar(used, total, cols),
    "note": _note,
    "keys": lambda text: live.keys_in(text.encode()),
    "moved": live.moved,
    "minute": dates.minute,
    "midnight": _midnight,
    "zoned_second": lambda n: datetime.fromtimestamp(n).astimezone().isoformat(timespec="seconds"),
    "week": dates.week,
    "weekday_minute": lambda t, lang: _said(lang, lambda: dates.weekday_minute(t)),
    "moment": dates.moment,
    "expand_ranges": slurm.expand_ranges,
    "hostnames": slurm.hostnames,
    "hostlist": lambda names: slurm.hostlist(names, site.natural),
    "id_lists": lambda ids: list(slurm.id_lists(ids)),
    "size_parse": sizes.parse,
    "size_text": sizes.text,
    "binary_round": sizes.binary_round,
    "memory_mib": slurm.mem_mib,
    "node_state": _node_state,
    "job_state": _job_state,
    "reason_family": vocab.reason_class,
    "qos_tier": vocab.qos_tier,
    "gpu_rank": lambda kinds: sorted(kinds, key=vocab.gpu_rank),
    "gpu_order": lambda kinds, order: sorted(kinds, key=lambda kind: vocab.gpu_order(kind, order)),
    "pools_ordered": lambda on, types, by, without: pools.ordered(on, types, by, site.natural, without),
    "pools_without_gpus": lambda policy: sorted(pools.without_gpus(policy)),
    "pools_partitions": pools.partitions,
    "jobs_in_order": _jobs_in_order,
    "pools_gpu_types": lambda nodes, by: pools.gpu_types(nodes, by, site.natural),
    "qos_order": lambda names, order: sorted(names, key=lambda q: vocab.qos_order(q, order)),
    "array_tasks": slurm.array_tasks,
    "array_task_ids": slurm.array_task_ids,
    "array_has": slurm.array_has,
    "job_label": slurm.job_label,
    "expected_cpus": slurm.expected_cpus,
    "waiting_cpus": lambda job, nodes: (found := slurm.waiting_cpus(job, nodes)) and list(found),
    "job_node_cpus": slurm.job_node_cpus,
    "gres_items": lambda text: [list(item) for item in slurm.gres_items(text)],
    "node_gpus": slurm.node_gpus,
    "gres_indexes": lambda text: sorted(slurm.gres_indexes(text)),
    "tres": slurm.tres_str,
    "order_key": lambda names, order: sorted(names, key=lambda n: site.order_key(n, order)),
    "host_key": _host_order,
    "names": site.names,
    "mode": _mode,
    "config": _config,
    "prom_parse": _prom_parse,
    "prom_render": lambda text: prom.render(prom.parse(text)),
    "label_value": prom.label_value,
}
FUNCTIONS.update(probe_storage.FUNCTIONS)
# Functions whose refusal is a fact without words of its own: only that both refuse counts.
WORDLESS = {"gres_files", "parse_int", "parse_float", "floor_div", "expand_ranges"}

LETTERS = "abcxyz019 _-./,:=%[](){}\\\"'\t\n가나다한글日本🙂é́​\x1b\x07 　٣½"
WORDS = (
    "gpu1",
    "gpu10",
    "gpu02",
    "node01",
    "a30-1",
    "4,096",
    "12,5",
    "https://example.org/a/b?c=1",
    "스토리지",
    "한도",
    "x" * 25,
    "and/or",
    "a,b",
    "",
    "  ",
)


class MadeUp:
    """Values in the shapes the functions meet, and near them."""

    def __init__(self, seed, directory):
        self.r, self.directory, self.files = random.Random(seed), directory, 0

    def text(self, most=24):
        return "".join(self.r.choice(LETTERS) for _ in range(self.r.randint(0, most)))

    def line(self):
        return self.r.choice((" ", ", ", "/")).join(self.r.choice(WORDS) for _ in range(self.r.randint(0, 9)))

    def number(self):
        r = self.r
        return r.choice(
            (
                0,
                1,
                -1,
                5,
                r.randint(-100, 100),
                r.randint(0, 10**6),
                r.randint(-(2**53), 2**53),
                1023,
                1024,
                10 ** r.randint(0, 15),
                2 ** r.randint(0, 52),
            )
        )

    def fraction(self):
        r = self.r
        return r.choice((0.0, 0.5, 1.5, 2.5, -0.5, 0.125, 1e16, 1e-5, 1e22, 123456.789, 999.5, 999.6, 1023.99, r.random(), r.uniform(-1e6, 1e6),
                         r.uniform(0, 1e18), 10 ** r.uniform(-12, 20), 2.0 ** r.randint(-1074, 1023), float(self.number())))  # fmt: skip

    def value(self, depth=0):
        r = self.r
        plain = (None, True, False, self.number(), self.fraction(), self.text(), self.line())
        if depth > 2 or r.random() < 0.5:
            return r.choice(plain)
        if r.random() < 0.5:
            return [self.value(depth + 1) for _ in range(r.randint(0, 4))]
        return {self.text(6): self.value(depth + 1) for _ in range(r.randint(0, 4))}

    def broken(self):
        """JSON, now and then with a character lost, put in or doubled."""
        text = json.dumps(
            self.value(), ensure_ascii=self.r.random() < 0.5, indent=self.r.choice((None, None, 1))
        )
        for _ in range(self.r.choice((0, 0, 1, 1, 2))):
            at = self.r.randint(0, len(text))
            text = (
                text[:at]
                + self.r.choice(
                    ("", '"', ",", "}", "]", "\\", "\n", "가", "\\u12", "\\ud83d", "-", ".", "e", "0", "NaN")
                )
                + text[at + self.r.randint(0, 2) :]
            )
        return text

    def pools(self):
        """Pools of a few nodes each, one of them now and then all of another's and more."""
        r, nodes = self.r, [f"n{n}" for n in range(1, 13)]
        found = {
            name: r.sample(nodes, r.choice((0, 1, 2, 3, 5)))
            for name in r.sample(("gpu", "a-1", "cpu", "빠른", "all"), r.randint(0, 5))
        }
        for name in found:
            if r.random() < 0.2:
                found[name] = sorted({n for own in found.values() for n in own} | set(found[name]))
        return found

    def queue(self, qos):
        """Jobs over a few pools and nodes, held and waiting, and what the site says of their order."""
        r, pools, nodes, jobs = (
            self.r,
            ("gpu", "cpu", "a-10", "a-9", "all"),
            ("n1", "n2", "n9", "n10", "x"),
            [],
        )
        for _ in range(r.randint(0, 12)):
            on = r.sample(nodes, r.choice((1, 1, 2)))
            first = r.randint(0, 7)
            jobs.append({"job_id": r.choice((r.randint(1, 30), r.randint(1, 10**6))), "partition": ",".join(r.sample(pools, r.choice((0, 1, 1, 2)))), "qos": r.choice((*qos, ",".join(r.sample(list(qos), 2)))), "user_name": r.choice(("ann", "bob", "")),
                         "job_state": [r.choice(("RUNNING", "PENDING", "SUSPENDED", "COMPLETED"))], "priority": self.num(0, 1, 100, 4000), "nodes": ",".join(on),
                         "gres_detail": r.choice(([], [f"gpu:a:1(IDX:{first})" for _ in on], [f"gpu:a:2(IDX:{first}-{first + 1})" for _ in on]))})  # fmt: skip
        facts = {
            "hosts": r.sample(nodes, r.randint(0, 4)),
            "pools": r.sample(pools, r.randint(0, 5)),
        }
        return [jobs, facts, {"qos_order": r.sample(list(qos), r.randint(0, len(qos)))}]

    def typed(self, kinds):
        """What GPUs a few nodes have."""
        r = self.r
        return {
            f"n{n}": r.sample(list(kinds), r.choice((0, 1, 1, 2)))
            for n in r.sample(range(1, 13), r.randint(0, 9))
        }

    def pooled(self, kinds):
        """Slurm's partitions and nodes, the order asked for; now and then no nodes."""
        r = self.r
        parts = [
            {"name": name, "nodes": {"configured": ",".join(nodes)}} for name, nodes in self.pools().items()
        ]
        nodes = [
            {"name": n, "gres": ",".join(f"gpu:{kind}:4" if kind else "gpu:2" for kind in own)}
            for n, own in self.typed(kinds).items()
        ]
        return [
            parts and {"partitions": parts},
            r.choice(({"nodes": nodes}, {"nodes": nodes}, None)),
            r.choice(("gpus", "nodes")),
        ]

    def hosts(self):
        r = self.r

        def one():
            return (
                r.choice(("gpu", "node", "rack1-n", "x-"))
                + r.choice(("", str(r.randint(0, 20)), f"{r.randint(0, 20):02d}", f"{r.randint(0, 200):03d}"))
                + r.choice(("", "", "-ib"))
            )

        return [one() for _ in range(r.randint(0, 12))]

    def spec(self):
        r = self.r

        def part():
            return r.choice(
                (
                    str(r.randint(0, 30)),
                    f"{r.randint(0, 9)}-{r.randint(5, 40)}",
                    f"0{r.randint(0, 9)}-{r.randint(10, 14)}",
                    f"1-{r.randint(2, 50)}:{r.randint(0, 7)}",
                    "x",
                    "3-1",
                    "",
                )
            )

        return ",".join(part() for _ in range(r.randint(0, 4))) + r.choice(("", "", "%4", ",..."))

    def hostlist(self):
        r = self.r

        def token():
            return r.choice(("gpu", "n", "rack")) + r.choice(
                ("", f"[{self.spec()}]", f"[1-2]-n[{r.randint(1, 3)}-0{r.randint(3, 6)}]", "7", "]", "[")
            )

        return r.choice(
            (
                "(null)",
                "None assigned",
                "",
                *(",".join(token() for _ in range(r.randint(1, 4))) for _ in range(9)),
            )
        )

    def size(self):
        r = self.r
        figure = r.choice(
            (
                str(r.randint(0, 5000)),
                f"{r.uniform(0, 99):.2f}",
                "1.",
                ".5",
                "",
                "-3",
                "infinity",
                "None",
                "٣",
            )
        )
        return (
            r.choice(("", " "))
            + figure
            + r.choice(("", " "))
            + r.choice(("", "K", "k", "M", "G", "g", "GB", "GiB", "Gi", "T", "P", "%", "x", "B", "KB"))
        )

    def gres(self, indexes=None):
        r = self.r

        def item():
            return (
                r.choice(("gpu", "gpu", "shard"))
                + r.choice(("", ":a10", ":a30", ":1g.10gb"))
                + r.choice(("", f":{r.randint(0, 8)}"))
                + r.choice(("", "(S:0-1)", f"(IDX:{indexes or self.spec()})", "(IDX:N/A)", "(IDX:0,2-3)"))
            )

        return ",".join(item() for _ in range(r.randint(0, 3)))

    def tres(self):
        r = self.r
        items = (
            "cpu=8",
            "mem=64G",
            "mem=1.5T",
            "node=1",
            "gres/gpu=4",
            "gres/gpu:a10=4",
            "gres/gpu:a30=2",
            "gres/gpu",
            "=",
            "billing=9",
            "a=b=c",
        )
        return ",".join(r.sample(items, r.randint(0, 6)))

    def num(self, *choices):
        n = self.r.choice(choices)
        return self.r.choice(
            (
                n,
                {"set": True, "infinite": False, "number": n},
                {"set": True, "infinite": False, "number": n},
                {"set": False, "infinite": False, "number": n},
            )
        )

    def job(self):
        r = self.r
        return {"job_id": r.randint(1, 99999), "array_job_id": self.num(0, 7), "array_task_id": self.num(0, 3), "array_task_string": r.choice(("", self.spec())),
                "cpus": self.num(0, 1, 7, 96), "tasks": self.num(0, 1, 5), "cpus_per_task": self.num(0, 1, 3), "node_count": self.num(0, 1, 2),
                "tres_req_str": self.tres(), "cpus_per_tres": r.choice(("", "gpu:3", "gres/gpu:12,x:1", "gpu:x", "gres/gpu:a10:2")),
                "job_resources": r.choice((None, {}, {"nodes": None}, {"nodes": {"allocation": [{"name": r.choice(("n1", "n2", "")), "cpus": r.choice((4, 0, {"count": 8}, {}))}
                                                                                               for _ in range(3)]}}))}  # fmt: skip

    def state(self, *flags):
        r = self.r
        found = r.sample(flags, r.randint(0, min(3, len(flags))))
        return r.choice((found, found, [f.lower() for f in found]))

    def metrics(self):
        r = self.r

        def label():
            return f'{r.choice(("a", "path", "_x", "user"))}="{prom.label_value(self.text(8))}"'

        def line():
            return (
                r.choice(("up", "a:b:c", "x_total", "9bad", ""))
                + r.choice(("", "{" + ",".join(label() for _ in range(r.randint(0, 3))) + "}"))
                + r.choice((" ", " ", "  ", ""))
                + r.choice(("1", "2.5e9", "NaN", "a b", ""))
            )

        return "\n".join(r.choice((line(), line(), "# HELP x y", "")) for _ in range(r.randint(0, 6)))

    def kept(self):
        """A value whose text is whole: half a character is judged with the function json."""
        while "\\ud" in json.dumps(value := self.value()).lower():
            pass
        return value

    def own(self):
        """A directory for one call, not made yet."""
        self.files += 1
        return str(Path(self.directory, f"own{self.files}"))

    def on_mounts(self):
        r = self.r
        names = ("a", "b", "p", "p/a", "p/q", "p/q/c", "no", "a b", "a\x0b- b", "a\u2028b", "a\rb")
        kinds = ("xfs", "nfs4", "fuse.x", "gpfs", "ext4", "nfs")
        ends = ("@/b", "b", "@/p/q", "p/q/", "/", "@/no/x", "a", "@//p/./a", "./b/../a", "../a", "..", "/etc/../usr", "../../../..")  # fmt: skip
        links = [[name, r.choice(ends)] for name in names if name not in ("p", "p/q") and r.random() < 0.6]
        mounted = [[r.choice(names).replace(" ", "\\040"), r.choice(kinds)] for _ in range(r.randrange(4))]
        path = "/".join(["@", *(r.choice((*names, ".", "..", "")) for _ in range(r.randrange(5)))])
        return [self.own(), links, mounted, r.choice((path, path, path, "/", "/usr/x", "//usr"))]

    def login_defs(self):
        r = self.r
        lines = (
            "UID_MIN 1000",
            "UID_MIN\t\t 500",
            "UID_MAX  2000",
            "UID_MAX x",
            "#UID_MIN 7",
            "UID_MIN",
            " UID_MAX 70000 # x",
            "SYS_UID_MIN 201",
            "",
        )
        return "\n".join(r.choice(lines) for _ in range(r.randint(0, 6)))

    def disks(self, mount):
        """A tree of /sys in which the disk of MOUNT is a partition, a stack or a plain disk."""
        r, root = self.r, Path(self.own())
        device = os.stat(mount).st_dev
        disk = root / "devices" / r.choice(("sda", "nvme0n1", "dm-0"))
        disk.mkdir(parents=True)
        for name in r.sample(("queue", "queue", "queue", "dm", "md"), r.randint(1, 3)):
            (disk / name).mkdir(exist_ok=True)
        (disk / "dev").write_text("8:0\n")
        node = disk / "sda1" if r.random() < 0.5 else disk
        node.mkdir(exist_ok=True)
        if node != disk:
            (node / "partition").write_text("1\n")
            (node / "dev").write_text("8:1\n")
        (root / "dev/block").mkdir(parents=True)
        if r.random() < 0.9:
            (root / "dev/block" / f"{os.major(device)}:{os.minor(device)}").symlink_to(node)
        return str(root)

    def device(self):
        r, root = self.r, Path(self.own())
        node = root / "dev/block/8:16"
        node.mkdir(parents=True)
        lines = ("MAJOR=8", "DEVNAME=sdb", "DEVNAME=", "XDEVNAME=sdc", "DEVNAME=a=b", "")
        (node / "uevent").write_text("\n".join(r.choice(lines) for _ in range(r.randint(0, 4))))
        return [str(root), r.choice(("8:16", "8:16", "8:17", ""))]

    def partitions(self):
        """`scontrol show partition -o` of a few partitions."""
        r = self.r

        def line(name):
            said = [
                f"{key}={r.choice((0, 1, 4, 8, 4000, 64000))}"
                for key in ("DefMemPerCPU", "DefMemPerGPU", "DefMemPerNode")
                if r.random() < 0.4
            ]
            said += (
                [f"JobDefaults=DefCpuPerGPU={r.choice((1, 8, 16))},DefMemPerGPU={r.choice((8000, 64000))}"]
                if r.random() < 0.6
                else []
            )
            said += [r.choice(("State=UP", "MaxDefCpuPerGPU=3", "DefMemPerCPU=UNLIMITED", "TRES=cpu=8"))]
            return " ".join(
                (r.choice((f"PartitionName={name}", f"PartitionName={name}", "PartitionName=")), *said)
            )

        return "\n".join(line(name) for name in ("cpu", "gpu", "gpu2") if r.random() < 0.8)

    def gpu_nodes(self):
        r = self.r
        return [
            {
                "partitions": r.sample(("cpu", "gpu", "gpu2"), r.randint(0, 2)),
                "gres": r.choice(("", "gpu:h100:8", "gpu:a100:4", None)),
                "threads": r.choice((1, 2, 0)),
                "name": f"n{i}",
                **({"def_cpu_per_gpu": r.choice((4, 8, 16))} if r.random() < 0.5 else {}),
                **({"def_mem_per_cpu": r.choice((1000, 2000, 4000))} if r.random() < 0.5 else {}),
            }
            for i in range(1, r.randint(0, 3) + 1)
        ]

    def sized(self):
        """A job with what it holds or asks for, near its partition's defaults or not."""
        r = self.r
        cpus, gpus = r.choice((0, 1, 4, 8, 16, 32)), r.choice((0, 0, 1, 2, 4))
        tres = [f"cpu={cpus}"] if cpus else []
        tres += [f"mem={r.choice((4000, 8000, 64000, 128000, 32000))}M"] if r.random() < 0.9 else []
        tres += [f"gres/gpu={gpus}"] if gpus else []
        kinds = r.sample(("h100", "a100"), r.choice((0, 1, 1, 1, 2))) if gpus else []
        tres += [f"gres/gpu:{kind}={gpus}" for kind in kinds]
        return {
            "job_state": r.choice(
                (["RUNNING"], ["RUNNING"], ["PENDING"], ["COMPLETED"], ["pending"], ["SUSPENDED"])
            ),
            "partition": r.choice(("cpu", "gpu", "gpu,gpu2", "", None, "cpu,gpu")),
            "tres_alloc_str": ",".join(tres),
            "tres_req_str": r.choice((",".join(tres), "", None)),
            "cpus_per_tres": r.choice(("", "", None, "gres/gpu:8", "gpu:4")),
            "memory_per_cpu": r.choice(
                (None, 0, 2000, {"set": True, "infinite": False, "number": 4000}, {"set": False})
            ),
            "cpus": r.choice((None, cpus, 1)),
            "cpus_per_task": r.choice((None, 1, cpus)),
            "tasks": r.choice((None, 0, 1, 3, 5)),
            "nodes": r.choice(("", None, "n1", "n2", "n[1-2]", "n[1-3]", "n9")),
            "job_resources": r.choice((None, {"nodes": {"allocation": [
                {"name": f"n{i}", "cpus": {"count": r.choice((1, 4, 8))}} for i in (1, 2, 3)]}})),
        }  # fmt: skip

    def sizing(self):
        """slurm.conf as Slurm holds it, with defaults for every partition or none."""
        r = self.r

        def figure():
            n = r.choice((0, 1, 8, 4000, 64000))
            return r.choice((n, {"set": True, "infinite": False, "number": n}, {"set": False}, None))

        conf = {"SelectTypeParameters": r.choice(([], ["CR_CORE"], "CR_SOCKET", ["CR_ONE_TASK_PER_CORE"]))}
        if r.random() < 0.6:
            conf["DefMemPerCPU"] = figure()
        if r.random() < 0.7:
            kinds = ("DefCpuPerGPU", "DefMemPerGPU", "DefMemPerCPU")
            some = [
                {"type": r.sample(kinds, r.randint(0, 2)), "value": figure()} for _ in range(r.randint(0, 3))
            ]
            conf["JobDefaults"] = r.choice((some, some, some, None))
        return r.choice(({"slurm_conf": conf},) * 5 + ({},))

    def twins(self):
        """A reply over partitions with twins and names that only look like one."""
        r, names = (
            self.r,
            (
                "a",
                "a.cpu",
                "a.cpu2",
                "b",
                "b.cpu",
                "c.cpu",
                "a.cpu.cpu",
                ".cpu",
                "a.cpux",
                "a.cpu٣",
                "cpu",
                "",
            ),
        )
        kind = r.choice(("partitions", "nodes", "jobs", "accounting"))
        listed = [r.choice(names) for _ in range(r.randint(0, 6))]
        most = lambda: r.choice((None, {}, *({"cpus_per_node": n, "time": 5} for n in (None, 7, {"set": True, "infinite": False, "number": 40}, {"set": False, "infinite": True, "number": 0}))))  # noqa: E731  # fmt: skip
        some = lambda: [r.choice(names) for _ in range(r.randint(0, 4))]  # noqa: E731
        own = {
            "partitions": lambda name: {
                "name": name,
                "maximums": most(),
                "nodes": r.choice((None, {}, {"configured": "n[1-2]", "total": 2})),
            },
            "nodes": lambda name: {"name": name, "partitions": r.choice((None, some(), some(), some()))},
            "jobs": lambda name: {"partition": r.choice((None, ",".join(some()), name))},
            "accounting": lambda name: {"partition": r.choice((None, ",".join(some()), name))},
        }[kind]
        blank = dict.fromkeys(slurm.FIELDS[kind], "")
        records = [{**blank, **own(name)} for name in listed]
        return [kind, json.dumps({slurm.QUERIES[kind][1]: records}, ensure_ascii=False)]

    def figure(self, *some):
        """A number as Slurm's JSON has them: plain, set, unset or missing."""
        n = self.r.choice(some)
        return self.r.choice((n, {"set": True, "infinite": False, "number": n}, {"set": True, "infinite": False, "number": n}, {"set": False, "infinite": False, "number": n}, None))  # fmt: skip

    def placed(self):
        """A job that waits, and whether its partitions let it have what it asks for."""
        r, tasks = self.r, self.r.choice((0, 1, 1, 2, 9, 16))
        gpus = r.choice(((), (), (), ("gres/gpu=1",), ("gres/gpu=2", "gres/gpu:x=2"), ("gres/gpu=2", "gres/gpu:x=1", "gres/gpu:y=1"), ("gres/gpu=0",)))  # fmt: skip
        some = [r.choice(("a", "b", "c", "aside", "gone", "", " b")) for _ in range(r.randint(0, 3))]
        return {
            "job_state": r.choice((["PENDING"], ["PENDING"], ["PENDING"], ["pending"], ["RUNNING"], None)),
            "state_reason": r.choice(
                ("PartitionCpuLimit", "PartitionConfig", "PartitionConfig", "BadConstraints", "Resources", "")
            ),
            "priority": self.figure(0, 0, 0, 7),
            "partition": r.choice((",".join(some), ",".join(some), "a", "a,b", None)),
            "tres_req_str": ",".join((f"cpu={r.choice((1, 8, 9, 16, 17, 28, 29))}", "mem=1G", *gpus)),
            "tasks": self.figure(tasks),
            "cpus_per_task": self.figure(1, 8, 9),
            "qos": r.choice(("high", "low", "", None)),
        }

    def limits(self):
        """Partitions with a limit for the jobs without GPUs, each with the QoS it takes."""
        r = self.r
        return [
            {
                "name": name,
                "nodes": r.choice((None, {}, {"total": 0}, {"total": 1}, {"total": 2})),
                "maximums": r.choice(
                    (
                        None,
                        {},
                        *(
                            {
                                "cpu_jobs": [
                                    {
                                        "partition": f"{name}.cpu{i or ''}",
                                        "nodes": "",
                                        "total": r.choice((0, 1, 2)),
                                        "per_node": n,
                                    }
                                    for i, n in enumerate(some)
                                ]
                            }
                            for some in ((), (None,), (8,), (28,), (0,), (8, 28), (28, None, 9))
                        ),
                    )
                ),
                "qos": r.choice(
                    (None, {}, *({"allowed": q} for q in ("ALL", "", "high", "high, low", "low")))
                ),
            }
            for name in r.sample(("a", "b", "c", "aside"), r.randint(0, 4))
        ]

    def policy(self):
        """A site's submit_policy: where jobs without a partition go, and which are left out."""
        r = self.r
        listed = lambda: r.choice(("a,b", ["b", "c"], "c", " a , aside", ["a", "a", "gone"], None, "", []))  # noqa: E731
        kinds = {kind: listed() for kind in ("x", "y") if r.random() < 0.8}
        given = {
            "cpu_partitions": listed(),
            "gpu_partitions": r.choice((kinds, kinds, None)),
            "named_partitions": r.choice((None, ["aside"], "aside", "")),
            "partition_access": r.choice((None, {}, {"c": ["lab"]})),
        }
        return {key: value for key, value in given.items() if r.random() < 0.9}

    def ending(self):
        r = self.r
        number = {"set": r.random() < 0.8, "infinite": r.random() < 0.2, "number": r.choice((0, 1798250000))}
        return {
            "job_state": self.sized()["job_state"],
            "nodes": r.choice(("gpu[1-3]", "gpu2", "", "cpu1,gpu[3-4]")),
            "end_time": r.choice((None, 0, 1798240000, r.randint(1, 2 * 10**9), number, number)),
        }

    def counting(self):
        """A textfile of counters and what changes in it: series that are there and new ones."""
        r = self.r
        self.files += 1
        some = lambda: "\n".join(  # noqa: E731
            f'{r.choice(("a_total", "b_total"))}{{k="{r.choice("xyz")}"}} {r.choice(("0", "7", "2.5", "3e2", "NaN"))}'
            for _ in range(r.randint(0, 4))
        )
        return [
            str(Path(self.directory, f"{self.files}.prom")),
            some(),
            some(),
            r.randint(0, 9),
            some(),
            some(),
            some(),
        ]

    def status(self):
        """A status file's text, a byte for each letter; a name in it holds what a person likes."""
        r = self.r
        words = ("Name:", "Uid:", "State:", "\t", "\t", "\n", "\n", "\n", "0", "1001", " ", "\x0b", "\x1c", "\x85", "\r", "\xed\x95", "\xed\x95\x99", "\xff", "\xc2\x85", "x", "-5", "\xd9\xa3")  # fmt: skip
        return "".join(r.choice(words) for _ in range(r.randint(0, 14)))

    def cgroup(self):
        r = self.r
        parts = ("system.slice", "slurmstepd.scope", "n1_slurmstepd.scope", "slurmstepd_x.scope", "job_7", "system", "slurm", "slurm_n1", "uid_10", "uid_x",
                 "step_0", "user.slice", "xslurmstepd.scope", "_slurmstepd.scope", "system.slice", "x\x0b0::", ".slice", "x\x850")  # fmt: skip

        def line():
            return (
                r.choice(("0:", "0:", "4:memory", "x:", ""))
                + r.choice((":", ":", ""))
                + "".join("/" + r.choice(parts) for _ in range(r.randint(0, 4)))
            )

        return "\n".join(line() for _ in range(r.choice((0, 1, 1, 1, 3)))) + r.choice(("", "\n"))

    def gres_conf(self):
        r = self.r
        words = ("NodeName=n[1-3]", "NodeName=n2", "nodename=x", "Name=gpu", "Name=gpu", "Type=a10", "File=/dev/nvidia[0-3]", "Cores=0-7", "AutoDetect=nvml", "autodetect=OFF",
                 "junk", "# x", "a=b=c")  # fmt: skip
        return "\n".join(
            r.choice(("", " ")) + " ".join(r.sample(words, r.randint(0, 4))) for _ in range(r.randint(0, 5))
        )

    def mounts(self):
        r = self.r
        points = ("/", "/home", "/home/a", "/scr\\040atch", "/hom", "/proc")
        kinds = ("nfs4", "xfs", "ext4", "fuse.sshfs", "fuseblk", "gpfs", "tmpfs")

        def line():
            options = r.choice(("rw,relatime", "rw,noatime", "ro", "rw,nosuid,relatime"))
            return (
                f"36 25 0:30 / {r.choice(points)} {options} shared:1 - {r.choice(kinds)} src:/x rw,vers=4"
                if r.random() < 0.9
                else self.text()
            )

        return "\n".join(line() for _ in range(r.randint(0, 6)))

    def some_files(self):
        r = self.r
        names = (
            "/home/a/x/1",
            "/home/a/x/y/2",
            "/home/a/3",
            "/home/b/z/4",
            "/home/projects/v/5",
            "/elsewhere/6",
            "/home/7",
            "/home/ab/q/8",
        )
        return [[r.choice(names) + r.choice(("", "b")), r.choice(("a", "b", "김", None)), r.choice((0, 10, 5000, 10**12, None)), r.choice((0, 1e9, 1.99e9, 1.9e9 + 0.5, 2.1e9))]
                for _ in range(r.randint(0, 14))]  # fmt: skip

    def parser(self, subs=True):
        """A command line's definition, in the shapes our programs have."""
        r = self.r
        helps = (
            "",
            "read it, change nothing",
            "the run-level of each dcgmi-diag (0-3), by-name or not-at-all where a long help must go on over several lines of the terminal",
        )
        flags = (
            ["--config"],
            ["-j", "--json"],
            ["--dry-run"],
            ["--dry"],
            ["-r"],
            ["--from-day"],
            ["--host"],
            ["-q", "--quiet"],
        )
        args = []
        for own in r.sample(flags, r.randint(0, 5)):
            a = {"flags": own, "kind": r.choice(("flag", "option", "option")), "help": r.choice(helps)}
            if a["kind"] == "option":
                a.update(
                    r.choice(
                        (
                            {},
                            {},
                            {"metavar": "PATH"},
                            {"choices": ["run", "it's"]},
                            {"int": True},
                            {"default": "/etc/x"},
                            {"required": True},
                        )
                    )
                )
            args.append(a)
        alone = [a for a in args if r.random() < 0.4 and not a.get("required")] if r.random() < 0.3 else []
        args = [a for a in args if a not in alone] + [{**a, "alone": True} for a in alone]
        for name in r.sample(("source", "action", "file"), r.randint(0, 2)):
            a = {"name": name, "kind": r.choice(("word", "word", "optional")), "help": r.choice(helps)}
            a.update({"default": "run"} if a["kind"] == "optional" else {})
            a.update(r.choice(({}, {}, {"choices": ["run", "show"]})))
            args.append(a)
        spec = {
            "description": r.choice(
                (
                    "",
                    "What was changed on this host by hand.",
                    "energy_ledger: each job's energy, measured, beside the usage bill of every lab's month-to-month runs.",
                )
            ),
            "args": args,
        }
        spec["exclusive"] = [
            max((f for f in a["flags"]), key=lambda f: f.startswith("--")).lstrip("-").replace("-", "_")
            for a in alone
        ]
        if subs and r.random() < 0.3:
            spec["subs"] = [
                {"name": name, "help": r.choice(helps), **self.parser(subs=False)}
                for name in ("day", "report")
            ]
            spec["args"] = [a for a in args if a["kind"] in ("flag", "option")]
        return spec

    def words(self):
        r = self.r
        words = ("--config", "--config=x", "--conf", "-j", "-jq", "--js", "--dry-run", "--dry", "--d", "-r", "-r3", "-r=3", "--host", "3", "x", "run", "show", "day", "report", "it's", "-5", "--", "-h", "--help",
                 "--from-day", "--from", "--quiet=1", "", "two words", "-z", "--nope", "/etc/y")  # fmt: skip
        said = [r.choice(words) for _ in range(r.choice((0, 1, 2, 2, 3, 4)))]
        # A second "--" differs, and is written down (rust/PORTING.md, Known differences).
        return [word for i, word in enumerate(said) if word != "--" or "--" not in said[:i]]

    def codes(self):
        """The bytes of a text, most often with some that are no UTF-8: cut, overlong, half a
        surrogate pair, past the last character."""
        odd = (b"\xff", b"\x80", b"\xc0\xaf", b"\xe0\x80\x80", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xf0\x9f\x99", b"\xea\xb0", b"\xc3", b"\xf5", b"\r\n", b"\r", b"")  # fmt: skip
        return list(self.text(6).encode() + self.r.choice(odd) + self.text(3).encode() * self.r.randint(0, 1))

    def file(self):
        r = self.r
        good = {"url": "http://x", "days": 3}
        extra = {
            "share": r.choice((0.5, 1, True, "1")),
            "part": r.choice((0.5, 1, 0.0)),
            "level": r.choice((None, 1, 0.5, False)),
            "marks": r.choice((None, [], "x")),
            "on": r.choice((True, 0)),
            "names": r.choice(([], {})),
            "old": 1,
            "_comment": "",
            "other": 2,
            "days": r.choice((3, 3.0, None)),
        }
        data = {**good, **dict(r.sample(sorted(extra.items(), key=str), r.randint(0, 3)))}
        self.files += 1
        path = Path(self.directory, f"{self.files}.json")
        path.write_text(r.choice((json.dumps(data), json.dumps(data), "[]", "{", json.dumps({"url": 1}))))
        return str(path)

    def calls(self):
        """{function: a maker of its arguments}."""
        r, language = self.r, lambda: self.r.choice(("en", "ko"))
        hashes = ("sha1", "sha224", "sha256", "sha384", "sha512")
        kinds = (
            "a10",
            "a30",
            "h100",
            "rtx_8000",
            "2080_ti",
            "RTX 6000 Ada",
            "x",
            "",
            "gb300",
            "a100-80",
            "titan_x",
            "titan_xp",
        )
        qos = (
            "high",
            "high_a",
            "high_b",
            "low",
            "medium",
            "urgent_x",
            "normal",
            "unmanaged",
            "",
            "lab1",
            "low_1",
        )
        nodes = (
            "IDLE",
            "MIXED",
            "ALLOCATED",
            "DOWN",
            "DRAIN",
            "NOT_RESPONDING",
            "MAINTENANCE",
            "COMPLETING",
            "UP",
            "INACTIVE",
            "FAIL",
            "PLANNED",
            "",
        )
        flavours, sample = (
            ("mocha", "latte", "frappe", "macchiato"),
            lambda kinds: r.sample(kinds, r.randint(0, len(kinds))),
        )

        def moment():
            return r.choice((0, 1798240000, 1798240000 + r.randint(-(10**5), 10**5), r.randint(0, 2 * 10**9)))

        def failed():
            how = r.choice(("ended", "ended", "timeout", "not started"))
            number = {"ended": r.randint(-70, 255) or 1, "timeout": r.choice((1, 5, 3600, 21600))}
            return [
                [self.text() for _ in range(r.randint(1, 4))],
                how,
                number.get(how, r.choice((2, 13, 8))),
            ]

        return {
            "failed": failed,
            "plain": lambda: [self.parser(), self.words()],
            "cgroup": lambda: [self.cgroup()], "job_path": lambda: [self.cgroup()], "job_owner": lambda: [[r.choice((0, 0, 7, 9, 12)) for _ in range(r.randint(0, 6))]],
            "gres_files": lambda: [r.choice(("/dev/nvidia0", "/dev/nvidia[0-3]", "/dev/nvidia[0,2-3],/dev/x", "a,b", "", " /dev/a , ", "/dev/n[x]", "/dev/n[0-1]b", "/dev/n[]", "/dev/n[3-1]", "/dev/n[0,", "/dev/n[x,2-5[", "/dev/n[1,]-x[00-02]", "/dev/n[1],5,-2]", "/dev/n[1-]", "/dev/n[-1]", "/dev/[n[0-1]", "/dev/n[0-1]\nx"))],
            "gres_lines": lambda: [self.gres_conf(), r.choice(("n1", "n2", "x"))], "autodetect": lambda: [r.choice(("NVIDIA H100 80GB HBM3", "NVIDIA A10", "Tesla T4", "")), sample(("h100", "a10", "a100", "H100_80gb", "nvidia", "t4", ""))],
            "network_fstype": lambda: [r.choice(("nfs", "nfs4", " gpfs ", "xfs", "fuse", "fuseblk", "fuse.x", "fuse.", "fusex", "autofs", ""))], "unescaped": lambda: [r.choice(("/a\\040b", "/a\\134", "/x", "\\0401", "a\\"))],
            "clock_known": lambda: [r.choice(("/", "/home", "/home/a/b", "/proc/self")), r.random() < 0.8, self.mounts()],
            "folders": lambda: [r.choice((["/home"], ["/home/", "/home/projects"], ["/home/a"], [])), self.some_files(), r.choice((0, 30, 365)), r.choice((0, 1, 2, 50))],
            "project_values": lambda: [{n: r.choice((0, 1.5e9, 1.9e9 + 0.7)) for n in sample(("v", "김", "a b"))}, r.randint(0, 400)], "hexed": lambda: [self.text()],
            "json": lambda: [self.broken()], "dumps": lambda: [self.value(), r.choice((None, 0, 1, 2)), r.random() < 0.5, False],
            "of_file": lambda: [self.codes()], "digest": lambda: [r.choice(hashes), self.text()], "digest_read": lambda: [r.choice(hashes), self.text(3) * r.choice((0, 1, 40, 30000))],
            "printable": lambda: [self.value()], "repr": lambda: [self.value()], "float_repr": lambda: [self.fraction()],
            "general": lambda: [self.fraction(), r.randint(1, 8)], "round": lambda: [r.uniform(-1e6, 1e6) if r.random() < 0.5 else r.randint(-99, 99) + 0.5],
            "round_to": lambda: [r.uniform(-1e6, 1e6), r.randint(1, 6)], "floor_div": lambda: [self.number(), r.randint(-9, 9)], "grouped": lambda: [self.number()],
            "parse_int": lambda: [r.choice((str(self.number()), f" {self.number()}\n", "1_000", "1__0", "_1", "+5", "- 5", "٣٤", "", "0x1", "1.0", "\x1e5", "\u20005", self.text(3)))],
            "parse_float": lambda: [r.choice((str(self.fraction()), " 1.5 ", "1_0.5", "1._5", "\u07c6", "\u0661_\u0662.5", "NaN", "+inf", "Infinity", "1e5", ".5", "5.", "", "x", "0x1p3", "1e400", "\x1e5", "\u20005"))],
            "word_characters": lambda: ["".join(chr(n) for n in (r.randint(1, 0x3000) if r.random() < 0.8 else r.randint(0xE000, 0x1FFFF) for _ in range(40)))], "midnight": lambda: [moment()],
            "strip": lambda: [self.text()], "words": lambda: [self.text()], "lines": lambda: [self.text().replace("x", r.choice(("\r\n", "\r", "\x0b", "\x85", " ")))],
            "glob": lambda: [r.choice((self.text(6), "QOSMaxGRESPerJob", "gpu10", "a-b]")), r.choice((self.text(5), "*", "gpu?0", "*Per*", "[a-c]*", "[!a]*", "a[-]b[]]", "*[0-9]", "gpu[1", "**x", "[]-a]?*"))],
            "reason": lambda: [r.randint(1, 140)],
            "shell_words": lambda: [self.text().replace("#", "")], "natural": lambda: [self.hosts() + sample(kinds)],
            "width": lambda: [self.text()], "truncated": lambda: [self.text(), r.randint(0, 20)],
            "wrap": lambda: [r.choice((self.line(), self.line(), self.text())), r.randint(1, 40)], "balanced": lambda: [self.line(), r.randint(1, 40)],
            "duration": lambda: [self.number(), r.random() < 0.5], "span": lambda: [abs(self.number()), language()], "size": lambda: [r.choice((self.fraction(), self.number()))],
            "count": lambda: [r.choice((abs(self.number()), r.randint(1, 99999) * 10**4)), language()], "files": lambda: [r.randint(0, 10**9), language()],
            "paint": lambda: [r.choice(flavours), r.choice((24, 256, 16))], "bar": lambda: ["mocha", r.randint(0, 500), r.randint(0, 500), r.randint(0, 12)],
            "note": lambda: ["mocha", r.randint(5, 60), self.line(), self.line()],
            "keys": lambda: ["".join(r.choice(("\x1b[A", "\x1bOB", "k", "j", "\r", " ", "\x1b[5~", "\x1b[6~", "\x1b", "[", "G", "g", "q", "x", "\x1b[1~", "\x1b[H")) for _ in range(r.randint(0, 8)))],
            "moved": lambda: [r.choice(("up", "down", "page up", "page down", "top", "bottom", "quit")), r.randint(0, 60), r.randint(1, 50), r.randint(0, 90)],
            "minute": lambda: [moment()], "zoned_second": lambda: [moment()], "week": lambda: [moment()], "weekday_minute": lambda: [moment(), language()], "moment": lambda: [moment(), moment()],
            "expand_ranges": lambda: [self.spec()], "hostnames": lambda: [self.hostlist()], "hostlist": lambda: [self.hosts()],
            "id_lists": lambda: [[str(self.r.randrange(10 ** self.r.randint(1, 9))) for _ in range(self.r.choice((0, 1, 5, 9000, 30000)))]],
            "size_parse": lambda: [self.size(), r.choice(list(sizes.FORMS))], "size_text": lambda: [r.choice((abs(self.number()), r.randint(0, 2048) * 2 ** r.randint(0, 40)))],
            "binary_round": lambda: [r.choice((self.number(), 3 * 2 ** r.randint(0, 40)))], "memory_mib": lambda: [self.size()],
            "node_state": lambda: [r.choice((self.state(*nodes), "+".join(self.state(*nodes)), None))], "job_state": lambda: [r.choice((self.state(*vocab.JOB_CODES, "NEW"), None))],
            "reason_family": lambda: [r.choice((self.text(5), "QOSMaxGRESPerJob", "QOSGrpGRES", "AssocMaxJobsLimit", "MaxJobsPerAccount", "", "None", "Reservation", "InvalidQOS", "JobHeldAdmin",
                                                "DependencyNeverSatisfied", "BurstBufferStageIn", "QOSMinGRES", "AssociationResourceLimit", "MaxMemPerLimit"))],
            "qos_tier": lambda: [r.choice(qos)], "gpu_rank": lambda: [sample(kinds)], "gpu_order": lambda: [sample(kinds), sample(kinds)],
            "pools_ordered": lambda: [on := self.pools(), self.typed(kinds), r.choice(("gpus", "nodes")), sample(tuple(on))], "pools_without_gpus": lambda: [{k: v for k, v in (("cpu_partitions", r.choice(("", "cpu", " cpu, b,,a", None))), ("gpu_partitions", r.choice(({}, {"x": ["a"], "y": ["b", "c"]}, {"x": "cpu", "y": "b, c"}, None)))) if r.random() < 0.9}], "pools_gpu_types": lambda: [self.typed(kinds), r.choice(("gpus", "nodes"))],
            "jobs_in_order": lambda: self.queue(qos),
            "pools_partitions": lambda: self.pooled(kinds), "qos_order": lambda: [sample(qos), sample(qos)],
            "array_tasks": lambda: [self.spec()], "array_task_ids": lambda: [self.spec()], "array_has": lambda: [self.spec(), r.randint(0, 40)],
            "waiting_cpus": lambda: [{**self.job(), "partition": r.choice(("gpu", "gpu,gpu2", "cpu", "", None)), "cpus_per_tres": r.choice(("gres/gpu:4", "gpu:8", "gres/gpu:16", "gpu:5", "")), "tres_req_str": r.choice(("cpu=1,gres/gpu=3", "gres/gpu:h100=8,gres/gpu=8", "gres/gpu:a100=2,gres/gpu=2", "gres/gpu:x=1,gres/gpu=1", ""))}, self.gpu_nodes()], "job_label": lambda: [self.job()], "expected_cpus": lambda: [self.job(), r.choice((0, 1, 2, 4)),
                                                                        {"slurm_conf": {"SelectTypeParameters": r.choice(([], ["CR_CORE"], ["CR_Core_Memory", "CR_ONE_TASK_PER_CORE"], "CR_SOCKET", None))}}],
            "job_node_cpus": lambda: [self.job()], "gres_items": lambda: [self.gres()], "node_gpus": lambda: [self.gres()], "gres_indexes": lambda: [self.gres(r.choice(("0", "0-3", "1,5-7")))], "tres": lambda: [self.tres()],
            "order_key": lambda: [self.hosts(), self.hosts()], "host_key": lambda: [self.hosts(), self.hosts()],
            "names": lambda: [r.choice(("", "lab-cluster", "x")), r.choice(("", "Lab cluster", "Lab", " cluster", "A-1 cluster", "김 cluster", "it's cluster"))],
            "mode": lambda: [r.choice((True, False, "enforce", "report", "off", "on", None, 1, "it's", ["x"])), r.random() < 0.5], "config": lambda: [self.file()],
            "between": lambda: [r.choice((0, 1000, 1500)), r.choice((999, 1501, 60000)), sample((997, 1500, 1501, 70000)), [r.choice((0, 999, 1000, 1500, 1501, 1502, 60000, 60001, 70000)) for _ in range(6)]],
            "process": lambda: [self.own(), self.status()], "strerror": lambda: [r.randint(1, 140)],
            "people": lambda: [self.login_defs(), sample((997, 1500, "1501", "x", 70000)), [r.choice((0, 996, 997, 999, 1000, 1500, 1501, 60000, 60001, 65534, 70000, r.randint(0, 70000))) for _ in range(6)]],
            "disk": lambda: [mount := r.choice((self.directory, "/", "/proc", "/dev/shm")), self.disks(mount)], "device_name": self.device,
            "partition_defaults": lambda: [self.partitions()], "off_default": lambda: [self.sized(), self.partitions(), self.gpu_nodes(), self.sizing(), r.random() < 0.9, r.random() < 0.9],
            "job_unrunnable": lambda: [self.placed(), self.limits()], "elsewhere": lambda: [self.placed(), self.limits(), self.policy()],
            "of_before": lambda: [{k: v for k, v in (("submit_time", self.figure(5, 1000, 0)), ("restart_cnt", self.figure(0, 1))) if r.random() < 0.8}, r.choice((0, 5, 5.5, 1000.25))],
            "own_partition": lambda: [r.choice((None, ",".join(r.choice(("a", "a.cpu", "a.cpu2", "b.cpu", ".cpu", "", "a.cpu.cpu", "가.cpu", "가.cpu٣", "b.CPU")) for _ in range(r.randint(0, 5))))), r.choice(({}, {"b": "a"}, {"a": "가", "": "a"}))], "one_pool": self.twins,
            "job_ends": lambda: [[self.ending() for _ in range(r.randint(0, 5))]],
            "hold": lambda: [self.own(), self.text(8), r.choice((None, "", "a deploy", self.text(8)))], "rename_seen": lambda: [self.own(), r.random() < 0.4, r.random() < 0.2],
            "mount_at": self.on_mounts,
            "state": lambda: [self.own(), r.choice((None, "{}", '{"a": 1}', "[1]", "{", "", '"x"', json.dumps(self.kept(), ensure_ascii=False))), [[r.choice("abc"), self.kept(), r.random() < 0.3, r.random() < 0.5] for _ in range(r.randint(0, 3))]],
            "prom_parse": lambda: [self.metrics()], "count_series": self.counting,
            "prom_render": lambda: [self.metrics()], "label_value": lambda: [self.text()],
            **probe_storage.calls(self),
        }  # fmt: skip


def python_answer(name, arguments):
    try:
        return {"ok": FUNCTIONS[name](*arguments)}
    except (ValueError, ZeroDivisionError, TypeError, OverflowError) as e:
        return {"no": str(e)}


def _whole(value):
    """VALUE as a Rust string can hold it: half a character is "?", as Python prints it
    (rust/PORTING.md, Known differences)."""
    if isinstance(value, str):
        return "".join("?" if 0xD800 <= ord(c) <= 0xDFFF else c for c in value)
    if isinstance(value, list):
        return [_whole(v) for v in value]
    return {_whole(k): _whole(v) for k, v in value.items()} if isinstance(value, dict) else value


# Of what a process writes down about itself: its PID, and the time.
OWN = re.compile(r"PID \d+, since [0-9: -]+|(?<=\.bad\.)\d+")


def _alike(name, ours, theirs):
    if name in ("hold", "state"):
        return OWN.sub("N", json.dumps(ours)) == OWN.sub("N", json.dumps(theirs))
    if name == "json":
        ours = _whole(ours)
    if name in WORDLESS and "no" in ours and "no" in theirs:
        return True
    return ours == theirs


def modules_of(name):
    """The modules of the package the Python that answers for NAME is in, by its code and that of the
    functions of the probe it calls; none where Python itself answers, which every program stands on."""
    found, left, done = set(), [FUNCTIONS[name]], set()
    while left:
        one = left.pop()
        home = getattr(one, "__module__", None) or ""
        if home.startswith("cluster_tools."):
            found.add(home.split(".")[1])
        code = getattr(one, "__code__", None)
        if not (home == __name__ or home.startswith("probe")) or code is None or code in done:
            continue
        codes = [code]
        for inside in codes:  # what it holds in itself: a lambda, a comprehension
            done.add(inside)
            codes += [const for const in inside.co_consts if hasattr(const, "co_names")]
            for used in (one.__globals__.get(word) for word in inside.co_names):
                if getattr(used, "__name__", "").startswith("cluster_tools."):
                    found.add(used.__name__.split(".")[1])
                elif callable(used):
                    left.append(used)
    return sorted(found)


def main(python, binary, seed):
    """Runs under the reference PYTHON, whose words and tables the answers are; the exit status: 3
    where every call was answered and some differ, which keeps back the programs that load the modules
    named (rust/tools/judged.py)."""
    if os.path.realpath(sys.executable) != os.path.realpath(python):
        return subprocess.run([python, str(Path(__file__)), str(binary), str(seed)], check=False).returncode
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    assert datetime.fromtimestamp(0).hour == 9
    with tempfile.TemporaryDirectory(prefix="judge-probe-") as directory:
        # No site's facts, as the Rust is given none: this host may be a cluster's own.
        site.PATH = os.path.join(directory, "no-cluster.json")
        makers = MadeUp(seed, directory).calls()
        lacking = set(FUNCTIONS) ^ set(makers)
        if lacking:
            sys.exit(f"probe: no values or no function for {', '.join(sorted(lacking))}")
        calls = [(name, makers[name]()) for name in FUNCTIONS for _ in range(ROUNDS)]
        # A value JSON cannot carry whole (half a character) is no call.
        asked = "".join(json.dumps([name, *arguments]) + "\n" for name, arguments in calls)
        done = subprocess.run(
            [str(binary)], input=asked, capture_output=True, text=True, errors="replace", check=False
        )
        answers = [python_answer(name, arguments) for name, arguments in calls]
    # What `state` says of a damaged file it set aside.
    unasked = [line for line in done.stderr.splitlines() if not line.startswith("cluster-bot: ")]
    if done.returncode or unasked:
        print(f"probe: {binary} ended with {done.returncode}: {done.stderr[-2000:]}", file=sys.stderr)
    said, wrong = done.stdout.split("\n")[:-1], {}
    for (name, arguments), ours, theirs in zip(calls, answers, said):
        # Through JSON once, so that a tuple is a list.
        ours = json.dumps(ours)
        if ours != theirs and not _alike(name, json.loads(ours), json.loads(theirs)):
            wrong.setdefault(name, []).append((arguments, ours, theirs))
    for name, found in wrong.items():
        print(f"DIFFERS {name}: {len(found)} of {ROUNDS}, of {' '.join(modules_of(name)) or '?'}")
        for arguments, ours, theirs in found[:4]:
            print(
                f"  {json.dumps(arguments, ensure_ascii=False)[:300]}\n    python {ours[:300]}\n    rust   {theirs[:300]}"
            )
    print(
        f"summary: {len(FUNCTIONS)} functions, {len(said)} of {len(calls)} calls answered, {sum(map(len, wrong.values()))} differ"
    )
    return 1 if len(said) != len(calls) or done.returncode or unasked else 3 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.executable, sys.argv[1], int(sys.argv[2])))
