#!/usr/bin/env python3
"""Fill the generated blocks in the docs from the files they describe.

Docs that restate a version or a default go stale the next time the role
changes. Instead, a doc marks a block

    <!-- BEGIN GENERATED: versions -->
    <!-- END GENERATED: versions -->

and this script writes its body from the source (role defaults, the example
config, the site config). Hand edits inside a block are overwritten. A single value
may sit inline, both markers on one line, so it reads inside a sentence, a list item
or a table cell:

    runs <!-- BEGIN GENERATED: setting:submit_holds_interval:every -->every 5 minutes<!-- END GENERATED: setting:submit_holds_interval:every -->

The pages are deepops' tracked *.md (a users' docs site's left to its toolkit) and, when the site config (DEEPOPS_CONFIG_DIR,
default config/) has them, its README.md, README.ko.md and admin-docs/*.md; from a linked
worktree the clone's own config, which the deploys read, is only read: a worktree's code
writes its pages into a config of its own. Under a commit hook the
site is read as settings.site_rev() says (what is being committed, or its HEAD).

Generators:
  versions              every pinned version, image and chart in role defaults, and
                        each package an example's requirements file pins
  role-variables:ROLE   the variables of roles/ROLE/defaults/main.yml, with the
                        comment above each one as its description
  tree:DIR              what is directly under DIR: its directories holding tracked
                        files, its submodules and its tracked files, as a tree
  role-tree             tree:roles (Galaxy's roles/galaxy left out)
  os-matrix             the platforms deepops deploys to and the roles not yet ported to
                        each (roles/platforms/vars/main.yml)
  components            every component of the registry (roles/deploy_defaults/vars/main.yml):
                        its role, the switches and groups that place it, what it needs
                        and whether its removal is explicit
  bot-subcommands       the cluster bot's subcommands (cluster_bot.commands
                        SUBCOMMANDS), under the command /<cluster>
  exporters             what Prometheus scrapes (prometheus_exporters, roles/prometheus_paths):
                        each exporter's groups (from the registry) and port setting
  ports                 every port a role listens on or sends to (a *_port default): its
                        default, protocol, setting and role, by port
  dashboards            every dashboard deepops ships (grafana_dashboard_sets): its
                        folder, title, UID and description from its JSON, and the role
                        that installs it
  accounting-fields:ON  the settings of a QoS, an association or an account (ON: qos,
                        association, account) the Slurm accounting file states: the
                        table slurm_accounting_spec.FIELDS (plugins/module_utils)
Only in the site's pages (deepops' are public and site-agnostic):
  setting:PATH[@HOST|@GROUP][:FORMAT]
                        a setting as the site resolves it (scripts/deepops/settings.py:
                        role default, then the config; templates rendered). PATH is the
                        name, then .key or .index into its value. Every inventory host,
                        or every host of GROUP, must agree, else the block fails
  fact:PATH[:FORMAT]    a value of scripts/docs/site_facts.py facts(), by dotted PATH
  group:GROUP           the inventory hosts of GROUP
  partitions            the partitions of the site's slurm.conf as a table, each with
                        its nodes and GPUs, and the GPUs of each type in all
FORMAT: none (a list as comma-joined `code`, else the value), code, span (a duration:
seconds, or a systemd or fail2ban span as 3d; a negative one is forever), every (a
systemd OnCalendar or span as how often). Words are Korean on a page that has Hangul.

Usage: generate.py [--check] [--site]   (--check reports stale blocks and exits 1;
--site: the site's pages only)
"""

import json
import functools
import importlib.util
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "scripts" / "deepops"),
    str(ROOT / "scripts" / "docs"),
    str(ROOT / "roles" / "cluster_tools_lib" / "files"),
]
import cli  # noqa: E402
import conformance  # noqa: E402
import settings  # noqa: E402
from repo_files import submodules, tracked  # noqa: E402
import readmes  # noqa: E402
import worktree  # noqa: E402
import yaml_load  # noqa: E402
from cluster_tools import vocab  # noqa: E402

NAME = r"(?P<name>[\w:./@-]+)"
BLOCK = re.compile(
    rf"(<!-- BEGIN GENERATED: {NAME} -->\n)(?P<body>.*?)(<!-- END GENERATED: (?P=name) -->)", re.S
)
INLINE = re.compile(
    rf"(<!-- BEGIN GENERATED: {NAME} -->)(?P<body>[^\n]*?)(<!-- END GENERATED: (?P=name) -->)"
)
# The site's pages, under its config directory.
SITE_PAGES = ("README.md", "README.ko.md", "admin-docs/*.md")
# What the site generators read of a revision of the site (site_facts.py, settings.py),
# as paths: git ls-tree takes no glob.
SITE_FILES = (
    "inventory",
    "group_vars",
    "host_vars",
    "schedule.yml",
    "files/slurm",
    "README.md",
    "README.ko.md",
    "admin-docs",
)
PIN = re.compile(r"(version|_container|_image|_tag|_branch)$|_version_|_chart_version$")


def literal(value):
    return isinstance(value, (str, int, float)) and not isinstance(value, bool) and "{{" not in str(value)


def defaults(role):
    path = ROOT / "roles" / role / "defaults" / "main.yml"
    return (yaml_load.load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def example_values():
    found = {}
    for path in sorted(tracked("config.example/group_vars/*.yml")):
        for name, value in (yaml_load.load(path.read_text(encoding="utf-8")) or {}).items():
            if literal(value):
                found[name] = str(value)
    return found


def roles():
    return sorted({p.parts[-3] for p in tracked("roles/*/defaults/main.yml")})


def cell(text):
    return str(text).replace("|", "\\|")


def gen_versions(_arg, _page=None):
    example = example_values()
    rows = ["| Role | Variable | Default | config.example |", "|---|---|---|---|"]
    for role in roles():
        for name, value in defaults(role).items():
            # A pin looks like a version (1.2.3, v1.2, a commit) or an image reference.
            if (
                PIN.search(name)
                and literal(value)
                and re.match(
                    r"^(v?\d|[0-9a-f]{12,}$|[\w./-]+:[\w.-]+(@sha256:[0-9a-f]{64})?$|[\w.-]+\.tar)",
                    str(value),
                )
            ):
                # Images are pinned by digest; a 12-character prefix identifies it in the table.
                shown = re.sub(r"(@sha256:[0-9a-f]{12})[0-9a-f]{52}$", r"\1", str(value))
                rows.append(
                    f"| {role} | `{name}` | `{cell(shown)}` | {('`' + cell(example[name]) + '`') if name in example and example[name] != str(value) else ''} |"
                )
    # The Python packages an example pins (its requirements file), by the example.
    for path in sorted(tracked("examples/*/requirements*.txt")):
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s#;]+)", line)
            if m:
                rows.append(
                    f"| {path.parent.relative_to(ROOT).as_posix()} | `{m.group(1)}` | `{m.group(2)}` | |"
                )
    return "\n".join(rows) + "\n"


def comments_above(path):
    """Map each top-level variable to the comment block right above it."""
    notes, pending = {}, []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            pending = []
            continue
        if line.startswith("#"):
            # `# upstream:` says where a pin's releases come from (scripts/deepops/upstream.py),
            # not what the setting means.
            if not re.match(r"#\s*upstream:", line):
                pending.append(line.lstrip("#").strip())
            continue
        m = re.match(r"^([a-z_][a-z0-9_]*):", line)
        if m:
            notes[m.group(1)] = " ".join(p for p in pending if p)
        pending = []
    return notes


def gen_role_variables(role, _page=None):
    path = ROOT / "roles" / role / "defaults" / "main.yml"
    notes = comments_above(path)
    rows = ["| Variable | Default | Description |", "|---|---|---|"]
    for name, value in defaults(role).items():
        shown = (
            "`"
            + cell(
                yaml.safe_dump(value, default_flow_style=True, width=1000).strip().removesuffix("...").strip()
            )
            + "`"
        )
        rows.append(f"| `{name}` | {shown} | {cell(notes.get(name, ''))} |")
    return "\n".join(rows) + "\n"


def gen_tree(top, _page=None):
    """What is directly under TOP (a path in the repository): directories holding a
    tracked file, submodules and tracked files. Tracked paths only, like every other
    check: what another checkout has not committed yet must not make a page stale for
    everyone."""
    depth = len(Path(top).parts)
    names = {path.relative_to(ROOT).parts[depth] + "/" for path in submodules(top)}
    for path in tracked(top):
        parts = path.relative_to(ROOT).parts
        if len(parts) > depth:
            names.add(parts[depth] + ("/" if len(parts) > depth + 1 else ""))
    if top == "roles":
        names.discard("galaxy/")
    names = sorted(names, key=lambda n: (not n.endswith("/"), n))
    branches = ["├──"] * (len(names) - 1) + ["└──"]
    tree = "\n".join(f"│   {b} {n.rstrip('/')}" for b, n in zip(branches, names))
    return f"```text\n├── {top}\n{tree}\n```\n"


def gen_role_tree(_arg, _page=None):
    return gen_tree("roles")


SWITCH_NAME = re.compile(r"\b([a-z][a-z0-9]*_[a-z0-9_]+)\b")


def gen_components(_arg, _page=None):
    path = ROOT / "roles" / "deploy_defaults" / "vars" / "main.yml"
    registry = yaml_load.load(path.read_text(encoding="utf-8"))["deepops_component_registry"]
    rows = ["| Component | Role | Switches | Hosts | Needs | Removal |", "|---|---|---|---|---|---|"]
    for name, entry in registry.items():
        rules = entry.get("rules") or []
        switches = sorted({w for r in rules for w in SWITCH_NAME.findall(str(r.get("switch", "")))})
        hosts = [
            ("the first " if r.get("first") else "") + f"`{r['group']}`" for r in rules if r.get("group")
        ]
        rows.append("| " + " | ".join([
            f"`{name}`",
            f"`{entry.get('role', name)}`",
            ", ".join(f"`{w}`" for w in switches) or "-",
            ", ".join(dict.fromkeys(hosts)) or "-",
            ", ".join(f"`{n}`" for n in entry.get("needs") or []) or "-",
            entry.get("removal", "with its switch"),
        ]) + " |")  # fmt: skip
    return "\n".join(rows) + "\n"


def gen_bot_subcommands(_arg, _page=None):
    # The bot's package with the cluster's library it imports, as its unit's PYTHONPATH.
    sys.path[:0] = [
        str(ROOT / "roles" / "cluster_bot" / "files"),
        str(ROOT / "roles" / "cluster_tools_lib" / "files"),
    ]
    from cluster_bot import commands

    # cluster_bot_command is the cluster's own name, which deepops' pages leave open.
    return "\n".join(commands.doc_lines("/<cluster>")) + "\n"


def registry():
    path = ROOT / "roles" / "deploy_defaults" / "vars" / "main.yml"
    return yaml_load.load(path.read_text(encoding="utf-8"))["deepops_component_registry"]


def setting(template):
    """The variable a "{{ name }}" value names."""
    return re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", str(template)).group(1)


def gen_exporters(_arg, _page=None):
    paths, components = defaults("prometheus_paths"), registry()
    rows = ["| Exporter | Runs on | Port |", "|---|---|---|"]
    for exporter in paths["prometheus_exporters"]:
        groups = [
            f"`{r['group']}`" for r in components[exporter["component"]].get("rules") or [] if r.get("group")
        ]
        port = setting(exporter["port"])
        rows.append(
            f"| `{exporter['module']}` | {', '.join(dict.fromkeys(groups))} | `{port}` ({paths[port]}) |"
        )
    slurmctld = defaults("slurm_paths")["slurm_slurmctld_port"]
    rows.append(f"| slurmctld (Slurm itself) | the controller | `slurm_slurmctld_port` ({slurmctld}) |")
    return "\n".join(rows) + "\n"


def gen_ports(_arg, _page=None):
    rows = []
    for role in roles():
        for name, value in defaults(role).items():
            # 0 is a port that is off by default (sshd_door_port): no row.
            if name.endswith("_port") and str(value).isdigit() and int(value) > 0:
                protocol = "udp" if "_udp_" in name else "tcp"
                rows.append((int(value), protocol, name, role))
    lines = ["| Port | Setting | Role |", "|---|---|---|"]
    lines += [f"| {port}/{protocol} | `{name}` | `{role}` |" for port, protocol, name, role in sorted(rows)]
    return "\n".join(lines) + "\n"


def dashboard_set_roles():
    """{dashboard set: the role that installs it}, from each role's own setting of it."""
    found = {}
    for path in tracked("roles/*/vars/main.yml") + tracked("roles/*/defaults/main.yml"):
        for name, value in (yaml_load.load(path.read_text(encoding="utf-8")) or {}).items():
            if re.search(r"dashboard_set(_own)?$", name) and isinstance(value, str) and "{{" not in value:
                found[value] = path.parts[-3]
    return found


def gen_dashboards(_arg, _page=None):
    paths, owners = defaults("prometheus_paths"), dashboard_set_roles()
    folders = paths["grafana_dashboard_folders"]
    rows = ["| Folder | Dashboard | UID | Shows | Installed by |", "|---|---|---|---|---|"]
    for folder in folders:
        for name, by_folder in paths["grafana_dashboard_sets"].items():
            for file in by_folder.get(folder, []):
                board = json.loads((ROOT / "src" / "dashboards" / file).read_text(encoding="utf-8"))
                rows.append(
                    f"| {cell(folders[folder])} | {cell(board['title'])} | `{board['uid']}` "
                    f"| {cell(board.get('description', ''))} | `{owners[name]}` |"
                )
    return "\n".join(rows) + "\n"


# The site's values -------------------------------------------------------------------


def _site_facts():
    spec = importlib.util.spec_from_file_location("site_facts", ROOT / "scripts" / "docs" / "site_facts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Site:
    """The site config a page is generated from: its settings per host and its facts."""

    def __init__(self, root):
        self.root = Path(root)

    @functools.cached_property
    def facts_module(self):
        return _site_facts()

    @functools.cached_property
    def facts(self):
        return self.facts_module.facts(str(self.root))

    @functools.cached_property
    def config(self):
        return settings.Config(settings.site_tree(self.root))

    @functools.cached_property
    def owners(self):
        return settings.owners()

    def hosts(self, target):
        if not target:
            return self.config.in_order
        if target in self.config.hosts:
            return [target]
        if self.config.group_hosts.get(target):
            return sorted(self.config.group_hosts[target], key=self.config.host_key)
        raise SystemExit(f"setting:...@{target}: the inventory has no such host or group with hosts")

    def setting(self, path, target):
        """PATH's value on every host of TARGET (all hosts without one); they must agree."""
        name, *keys = path.split(".")
        found = {}
        for host in self.hosts(target):
            raw = {n: v for n, (v, _) in self.config.resolve(host, self.owners).items()}
            if name not in raw or raw[name] is settings.MISSING:
                raise SystemExit(f"setting:{name}: no role default or config sets it")
            value = self.facts_module.resolved(name, raw)
            if value is None:
                raise SystemExit(
                    f"setting:{name}: {host} resolves it only with what a host knows (or it is vaulted)"
                )
            found[host] = dig(value, keys, f"setting:{path}")
        values = list(found.values())
        if any(v != values[0] for v in values):
            hosts = ", ".join(found)
            raise SystemExit(
                f"setting:{path}: the hosts differ ({hosts}); name one: setting:{path}@HOST or @GROUP"
            )
        return values[0]


def dig(value, keys, label):
    for key in keys:
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            raise SystemExit(f"{label}: no {key!r} in {value!r}")
    return value


# Formats -----------------------------------------------------------------------------

# Seconds per unit of a systemd (systemd.time(7)) or fail2ban time span; m is minutes in both.
SPAN_UNITS = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400, "w": 604800}
WORDS = {
    "ko": {"day": "{}일", "hour": "{}시간", "minute": "{}분", "second": "{}초", "forever": "영구",
           "every": "{}마다", "hourly": "매시간", "daily": "매일 {}"},
    "en": {"day": "{} days", "hour": "{} hours", "minute": "{} minutes", "second": "{} seconds",
           "forever": "forever", "every": "every {}", "hourly": "every hour", "daily": "daily at {}"},
}  # fmt: skip
STEPS = (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1))


def seconds(value):
    """A duration in seconds: a number is seconds; a span is "5min", "3d", "1h 30min"."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    parts = re.findall(r"(-?\d+)\s*([a-z]*)", str(value).strip())
    if not parts or re.sub(r"(-?\d+)\s*([a-z]*)", "", str(value)).strip():
        raise SystemExit(f"span: {value!r} is not a duration")
    total = 0
    for number, unit in parts:
        if (unit or "s") not in SPAN_UNITS:
            raise SystemExit(f"span: {value!r}: unknown unit {unit!r}")
        total += int(number) * SPAN_UNITS[unit or "s"]
    return total


def span(value, lang):
    total, words = seconds(value), WORDS[lang]
    if total < 0:
        return words["forever"]
    out = []
    for unit, size in STEPS:
        if total >= size:
            n, total = divmod(total, size)
            text = words[unit].format(n)
            out.append(text[:-1] if lang == "en" and n == 1 else text)
    return " ".join(out) or words["second"].format(0)


def every(value, lang):
    """How often a systemd OnCalendar (the forms used here) or a time span fires."""
    words, text = WORDS[lang], str(value).strip()
    m = re.fullmatch(r"(?:\*-\*-\* )?\*:0?0/(\d+)(?::00)?", text)
    if m:
        text = f"{m.group(1)}min"
    elif text in ("hourly", "*:00", "*:0", "*-*-* *:00:00"):
        return words["hourly"]
    m = re.fullmatch(r"(?:\*-\*-\* )?(\d\d:\d\d)(?::00)?", text)
    if m or text == "daily":
        return words["daily"].format(m.group(1) if m else "00:00")
    one = span(text, lang)
    if lang == "en" and re.fullmatch(r"1 \w+", one):  # every minute, not every 1 minute
        one = one[2:]
    return words["every"].format(one)


def code(value):
    return f"`{value}`"


def show(value, form, lang, label):
    if form == "span":
        return span(value, lang)
    if form == "every":
        return every(value, lang)
    if form not in ("", "code"):
        raise SystemExit(f"{label}: unknown format {form!r} (code, span, every)")
    if isinstance(value, list):
        return ", ".join(code(v) for v in value)
    if isinstance(value, dict) or isinstance(value, bool) or value is None:
        raise SystemExit(f"{label}: {value!r} is no single value; name a key (.key) or a format")
    return code(value) if form == "code" else str(value)


# Site generators ---------------------------------------------------------------------


@dataclass
class Page:
    lang: str  # "ko" on a page with Hangul, else "en"
    site: Site = None


def _site(page, name):
    if page is None or page.site is None:
        raise SystemExit(f"{name}: a site generator, only in the site config's pages")
    return page.site


def gen_setting(arg, page=None):
    site = _site(page, "setting")
    where, _, form = arg.partition(":")
    path, _, target = where.partition("@")
    return show(site.setting(path, target), form, page.lang, f"setting:{arg}") + "\n"


def gen_fact(arg, page=None):
    site = _site(page, "fact")
    path, _, form = arg.partition(":")
    value = dig(site.facts, path.split("."), f"fact:{path}")
    return show(value, form, page.lang, f"fact:{arg}") + "\n"


def gen_group(group, page=None):
    site = _site(page, "group")
    if not site.config.group_hosts.get(group):
        raise SystemExit(f"group:{group}: the inventory has no such group with hosts")
    return ", ".join(code(h) for h in sorted(site.config.group_hosts[group], key=site.config.host_key)) + "\n"


def gpu_kinds(counts, listed=()):
    """{type: count} (cluster_tools.slurm node_gpus, "" for GPUs of no type) as the table
    shows them: `type` N, as LISTED has them (the site's order), untyped GPUs as `gpu`."""
    order = sorted(counts.items(), key=lambda kc: vocab.gpu_order(kc[0], listed))
    return ", ".join(f"{code(k or 'gpu')} {c}" for k, c in order)


def gen_partitions(_arg, page=None):
    site = _site(page, "partitions")
    cluster = site.facts["cluster"]  # site_facts puts cluster_tools on the path
    from cluster_tools.slurm import hostlist, hostnames, node_gpus  # the tools' own reading

    ko = page.lang == "ko"
    each = "각 {}" if ko else "{} each"
    nodes = {n["name"]: node_gpus(n["gres"]) for n in cluster["nodes"]}
    rows = [
        "| 파티션 | 노드 (노드당 GPU) | GPU | 최대 시간 |"
        if ko
        else "| Partition | Nodes (GPUs each) | GPUs | MaxTime |",
        "|---|---|---|---|",
    ]
    for part in cluster["partitions"]:
        names = hostnames(part["nodes"])
        alike = {}  # GPUs in a node: the nodes with that many
        for n in names:
            alike.setdefault(sum(nodes.get(n, {}).values()), []).append(n)
        shown = ", ".join(
            code(hostlist(group)) + (f" ({each.format(count) if len(group) > 1 else count})" if count else "")
            for count, group in alike.items()
        )
        total = {}
        for n in names:
            for kind, c in nodes.get(n, {}).items():
                total[kind] = total.get(kind, 0) + c
        types = gpu_kinds(total, cluster["gpu_order"]) or "-"
        rows.append(f"| {code(part['name'])} | {shown} | {types} | {part['max_time'] or '-'} |")
    every_gpu = {}
    for kinds in nodes.values():
        for kind, c in kinds.items():
            every_gpu[kind] = every_gpu.get(kind, 0) + c
    summary = gpu_kinds(every_gpu, cluster["gpu_order"])
    last = f"\n\n{'GPU 합계' if ko else 'GPUs in all'}: {summary}" if summary else ""
    return "\n".join(rows) + last + "\n"


def gen_conformance(_arg, _page=None):
    """Each upstream conformance record: its version, and its open requirements with
    their dates (scripts/deepops/conformance.py)."""
    rows = [
        "| Component | Upstream | Version | Record | Open (finding, due and class) |",
        "|---|---|---|---|---|",
    ]
    tree = conformance.Tree(ROOT)
    dates = {
        (comp, name, q["id"]): f"{when} {cls}" for when, cls, comp, name, q in conformance.open_dates(tree)
    }
    for comp, records in sorted(conformance.records(tree).items()):
        for r in records:
            version = ", ".join(r["version"]) if isinstance(r["version"], list) else r["version"]
            reqs = r.get("requirements") or []
            state = "pending" if r.get("audit") == "pending" else f"{len(reqs)} requirements"
            opened = "<br>".join(
                f"`{q['id']}` ({cell(q.get('finding'))}, {dates[(comp, r['name'], q['id'])]})"
                for q in reqs
                if q.get("verdict") == "open"
            )
            rows.append(f"| {comp} | {cell(r['name'])} | `{cell(version)}` | {state} | {opened} |")
    return "\n".join(rows) + "\n"


def gen_accounting_fields(on, _page=None):
    """The accounting file's keys of entity ON, from the one table the module, its checks
    and slurm_snapshot read (plugins/module_utils/slurm_accounting_spec.py FIELDS)."""
    spec = importlib.util.spec_from_file_location(
        "generate_accounting_spec", ROOT / "plugins" / "module_utils" / "slurm_accounting_spec.py"
    )
    table = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(table)
    if on not in (table.QOS, table.ASSOC, table.ACCOUNT):
        raise SystemExit(f"accounting-fields:{on}: one of {table.QOS}, {table.ASSOC}, {table.ACCOUNT}")
    rows = ["| Key | sacctmgr | Kind | Unset |", "|---|---|---|---|"]
    for f in table.fields(on):
        if on == table.ASSOC and f.key in table.INHERITED:
            unset = "the account's above it"
        elif f.keep:
            unset = "left as it is"
        elif f.default in (None, ()):
            unset = "none (cleared)"
        else:
            unset = f"`{f.default}`"
        rows.append(f"| `{f.key}` | `{f.name}` | {f.kind.name} | {unset} |")
    return "\n".join(rows) + "\n"


def gen_os_matrix(_arg, _page=None):
    """deepops_platforms (roles/platforms/vars/main.yml): each platform, and the managed
    roles not yet ported to it; then what of the ported ones' work was not seen there."""
    platforms = yaml_load.load((ROOT / "roles/platforms/vars/main.yml").read_text(encoding="utf-8"))[
        "deepops_platforms"
    ]
    out = ["| Platform | Ported | Roles not yet ported | Not offered there |", "|---|---|---|---|"]
    for entry in platforms.values():
        pending = entry.get("pending") or []
        if pending == "all":
            state, rest = "no", "every role"
        else:
            state, rest = ("yes" if not pending else "in part"), (", ".join(f"`{r}`" for r in pending) or "-")
        never = "; ".join(f"`{r}`: {why}" for r, why in (entry.get("not_offered") or {}).items()) or "-"
        out.append(f"| {entry['name']} | {state} | {rest} | {never} |")
    said = {}
    for entry in platforms.values():
        for role, what in (entry.get("unproven") or {}).items():
            said.setdefault((role, what), []).append(entry["name"])
    if said:
        out += ["", "| Ported role | On | Not seen there |", "|---|---|---|"]
        out += [f"| `{r}` | {', '.join(names)} | {what} |" for (r, what), names in sorted(said.items())]
    return "\n".join(out) + "\n"


GENERATORS = {
    "accounting-fields": gen_accounting_fields,
    "os-matrix": gen_os_matrix,
    "conformance": gen_conformance,
    "components": gen_components,
    "exporters": gen_exporters,
    "dashboards": gen_dashboards,
    "ports": gen_ports,
    "versions": gen_versions,
    "role-variables": gen_role_variables,
    "role-tree": gen_role_tree,
    "tree": gen_tree,
    "bot-subcommands": gen_bot_subcommands,
    "setting": gen_setting,
    "fact": gen_fact,
    "group": gen_group,
    "partitions": gen_partitions,
}


def body(name, page):
    kind, _, arg = name.partition(":")
    if kind not in GENERATORS:
        raise SystemExit(f"unknown generated block: {name}")
    return GENERATORS[kind](arg, page)


def fill(text, page):
    """TEXT with every block and inline block generated."""

    def block(m):
        return m.group(1) + body(m.group("name"), page) + m.group(4)

    def inline(m):
        value = body(m.group("name"), page).strip()
        if "\n" in value:
            raise SystemExit(f"{m.group('name')}: more than one line; use the block form")
        return m.group(1) + value + m.group(4)

    return INLINE.sub(inline, BLOCK.sub(block, text))


def malformed(text):
    """A marker the block patterns do not take (an END misspelt or missing, CRLF,
    trailing space) would leave its block ungenerated and --check passing."""
    return text.count("<!-- BEGIN GENERATED:") != len(BLOCK.findall(text)) + len(INLINE.findall(text))


def language(text):
    """ "ko" for a page whose own words have Hangul: the switch to its translation
    (readmes.py) and what this script wrote before do not say it, or a page once filled
    in Korean would stay so."""
    for pattern in (BLOCK, INLINE):
        text = pattern.sub("", text)
    for switch in readmes.SWITCH.values():
        text = text.replace(switch, "")
    return "ko" if readmes.HANGUL.search(text) else "en"


def docs_site(path):
    """Whether PATH is a page of a users' docs site (a directory above it holds a
    zensical.toml): the docs site toolkit fills its blocks, from its data/site.json
    (scripts/docs/site/), never this script (the toolkit's test site)."""
    return any((d / "zensical.toml").is_file() for d in path.parents if d.is_relative_to(ROOT))


def site_pages(root):
    return sorted(p for pattern in SITE_PAGES for p in Path(root).glob(pattern) if p.is_file())


def export_site(config, rev, into):
    """The SITE_FILES of the site config CONFIG at REV, written under INTO."""
    git = functools.partial(
        subprocess.run, cwd=config, capture_output=True, env=settings.CLEAN_ENV, check=True
    )
    listing = git(["git", "ls-tree", "-r", "-z", "--name-only", rev, "--", *SITE_FILES]).stdout
    names = [n.decode() for n in listing.split(b"\0") if n]
    if names:
        archive = git(["git", "archive", "--format=tar", rev, "--", *names]).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(into, filter="data")


def generate(pages, check, site=None, shown=lambda p: p):
    """Fill PAGES; (stale pages, error or None)."""
    stale = []
    for path in pages:
        text = path.read_text(encoding="utf-8")
        if "<!-- BEGIN GENERATED:" not in text:
            continue
        if malformed(text):
            return stale, f"malformed generated block: {shown(path)}"
        new = fill(text, Page(language(text), site))
        if new != text:
            stale.append(shown(path))
            if not check:
                path.write_text(new, encoding="utf-8")
    return stale, None


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--check", action="store_true", help="report stale files and exit 1, writing nothing")
    parser.add_argument("--site", action="store_true", help="the site config's pages only")
    args = parser.parse_args(argv)
    stale = []
    if not args.site:
        pages = [p for p in sorted(tracked("*.md")) if p.is_file() and not docs_site(p)]
        stale, error = generate(pages, args.check, shown=lambda p: p.relative_to(ROOT))
        if error:
            print(error, file=sys.stderr)
            return 1
    config = Path(os.environ.get("DEEPOPS_CONFIG_DIR", ROOT / "config"))
    if args.site and not config.is_dir():
        print(f"no site config at {config} (DEEPOPS_CONFIG_DIR): no page of it was read", file=sys.stderr)
        return 2
    if not args.check and config.is_dir() and worktree.clones_config(config, ROOT):
        print(
            f"the site's pages are left as they are: {config.resolve()} is the clone's config, and this a "
            "worktree of it (DEEPOPS_CONFIG_DIR names another, e.g. a git worktree of the config)",
            file=sys.stderr,
        )
        if args.site:
            return 2
        for path in stale:
            print(f"updated: {path}")
        return 0
    rev = settings.site_rev(config) if args.check and config.is_dir() else None
    with tempfile.TemporaryDirectory() as tmp:
        root = config
        if rev:
            export_site(config, rev, tmp)
            root = Path(tmp)
        pages = site_pages(root) if root.is_dir() else []
        if pages:
            found, error = generate(
                pages, args.check, Site(root), shown=lambda p: Path("config") / p.relative_to(root)
            )
            if error:
                print(error, file=sys.stderr)
                return 1
            stale += found
    for path in stale:
        print(f"{'stale' if args.check else 'updated'}: {path}")
    if args.check and stale:
        print(
            "run: uv run python scripts/docs/generate.py (in deepops), and commit the pages", file=sys.stderr
        )
    return 1 if (args.check and stale) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
