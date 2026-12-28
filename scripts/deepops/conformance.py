#!/usr/bin/env python3
"""Each external component's conformance record, and the gate that keeps it true.

    conformance.py check                 the gate (scripts/check.sh): exit 1 on a problem
    conformance.py open                  every open requirement, by component, with its date
    conformance.py list                  every record, and the registry's components without one
    conformance.py bump NAME VERSION     what to re-read before moving NAME's pin to VERSION

A record (conformance/<component>.yml, docs/deepops/conformance.md) says, for one
piece of upstream software a component installs: where its version pin lives (the tool
reads the pin itself), the version the record was written for, the official documents
read for that version, the requirements taken from them with what in the code meets
each and a verdict, the assumptions the role makes about the software (its config path,
service name, ports, what its package scripts do), and the commands users run with it.

The gate fails when
  - a pin in the roles (upstream.py's `# upstream:` pins, image_pins.py's images) has no
    record;
  - a record's version is not its pin's: a feature release needs the record refreshed,
    a patch release a `patches:` entry naming its release notes (each scheme below says
    which is which);
  - a code anchor (path#variable, path#task name, path#text) no longer resolves;
  - a default of a recorded role that switches an upstream capability (a boolean, or a
    name ending in _packages, _package, _plugins, _modules, _features, _caps) is named
    by no requirement or assumption (own_settings may name a boolean that is deepops'
    own, never a package list or an *_install_* switch);
  - a conforming requirement on such a default (a value, not a Jinja expression over
    others) lacks `expect`, or an `expect` of a conforming requirement does not hold;
  - a requirement a user command needs deviates or is not applicable;
  - an open requirement is past its date and the change touches its component (its
    record, its roles, its pin or a file its code anchors name); past its date in a
    component the change does not touch, it is a warning line;
  - the change alters what an open requirement's code anchor names and leaves the
    requirement as it was: whoever mends it judges it in the same change (`looked`, a
    day, says it was looked at and still stands);
  - a parked component's switch is on in a config (config.example, and the site's).
An open requirement (a reported finding being fixed) passes until its date: its class's
in conformance/deadlines.yml (user: a user command needs it; risk: `class: risk`;
other), or its own `until` when that is earlier. `open` lists them. A parked component (`parked:` in its
file, one no config switches on) has no dates: the check's summary names it. A record
with `audit: pending` tracks only the version, with the reason no audit has been
written: `list` shows them.

The change is what differs from the merge base with origin/main, staged, unstaged and
untracked files included (scripts/check.sh's); where that cannot be read every
component counts as touched.

Version schemes (what counts as a patch release, needing only its release notes read):
  semver    MAJOR.MINOR.PATCH[-REVISION]: the first two numbers unchanged
  calendar  YY.MM[.PATCH] (Slurm, NGC containers): the first two numbers unchanged
  paired    two versions joined by '-' (dcgm-exporter's DCGM-exporter): both semver patches
  branch    one number or name (a driver branch): every change is a feature release
  distro    the platforms the record's roles are ported to (its pin
            roles/platforms/vars/main.yml#deepops_platforms: ubuntu-24.04), or the keys of
            a mapping keyed by them (slurm_build_images: rocky-9): every new one is a
            feature release, its documents read for that platform
"""

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml  # noqa: E402

import cli  # noqa: E402
import component_playbooks  # noqa: E402
import image_pins  # noqa: E402
import platforms  # noqa: E402
import plugin_modules  # noqa: E402
import upstream  # noqa: E402
import yaml_load  # noqa: E402
from repo_files import submodules, tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RECORDS = "conformance"
# The due date of each class of open requirement (not a record).
DEADLINES = f"{RECORDS}/deadlines.yml"
CLASSES = ("user", "risk", "other")
# The one reading of a day (plugins/filter/days.py) and of a switch (deepops_bool, as
# Ansible's bool filter reads it).
days = plugin_modules.load("plugins/filter/days.py", "conformance_days")
bools = plugin_modules.load("plugins/module_utils/deepops_bool.py", "conformance_bool")
# The pin of a package a distribution ships: the platforms its roles are ported to.
PLATFORMS = "roles/platforms/vars/main.yml#deepops_platforms"
SCHEMES = ("semver", "calendar", "paired", "branch", "distro")
VERDICTS = ("conforms", "deviates", "not-applicable", "open")
CAPABILITY_NAME = re.compile(r"_(packages?|plugins?|modules?|features?|caps|capabilities)$")
# Names that switch upstream software in or out: never deepops' own setting.
UPSTREAM_ONLY = re.compile(r"_packages?$|(^|_)install(_|$)|_caps$|_capabilities$")
RECORD_KEYS = {
    "name", "pin", "scheme", "version", "version_from", "release_notes", "audit", "reason",
    "roles", "used_by", "documents", "patches", "requirements", "assumptions", "commands", "own_settings",
    "unaudited", "unaudited_reason", "packages", "upstream",
}  # fmt: skip
ASSUMPTION_KINDS = ("config-path", "service", "port", "file-capability", "maintainer-script", "path", "other")


class Loader(yaml_load.Loader):
    """yaml_load's loader that reads Ansible's tags (!unsafe, !vault) as plain values."""


def _tagged(loader, _suffix, node):
    return loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None


Loader.add_multi_constructor("!", _tagged)


def parse(text):
    return yaml.load(text, Loader=Loader)  # noqa: S506 - a safe loader


# ---------------------------------------------------------------- versions


def numbers(version):
    return upstream.numbers(version)


def feature(version):
    """The text of VERSION up to its second number (v1.20.2-1 -> v1.20; 26.05.6 -> 26.05)."""
    m = re.match(r"^\D*\d+(?:\D+\d+)?", str(version))
    return m.group(0) if m else str(version)


def bump_kind(scheme, old, new):
    """'same', 'patch' or 'feature': what moving a pin from OLD to NEW asks of its record."""
    if old == new:
        return "same"
    if scheme in ("branch", "distro"):
        return "feature"
    if scheme == "paired":
        a, b = str(old).split("-", 2), str(new).split("-", 2)
        if len(a) < 2 or len(b) < 2:
            return "feature"
        return "patch" if all(numbers(x)[:2] == numbers(y)[:2] for x, y in zip(a[:2], b[:2])) else "feature"
    return "patch" if numbers(old)[:2] == numbers(new)[:2] and len(numbers(new)) > 2 else "feature"


def derive(url, old, new):
    """URL as it would read for version NEW, where it names version OLD; None if it names
    no form of it."""
    for a, b in (
        (str(old), str(new)),
        (str(old).lstrip("v"), str(new).lstrip("v")),
        (feature(old), feature(new)),
    ):
        if a and re.search(rf"(?<![\d.]){re.escape(a)}(?![\d])", url):
            return re.sub(rf"(?<![\d.]){re.escape(a)}(?![\d])", b, url)
    return None


# ---------------------------------------------------------------- the tree


class Tree:
    """The tracked files of a checkout, parsed once, and what its submodules hold: files of
    another repository's, there only where the submodule is checked out."""

    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.files = {p.relative_to(self.root).as_posix() for p in tracked(root=self.root)}
        self.dirs = {str(Path(f).parent) for f in self.files}
        self.dirs |= {"/".join(d.split("/")[:i]) for d in list(self.dirs) for i in range(1, d.count("/") + 1)}
        self.submodules = {p.relative_to(self.root).as_posix() for p in submodules(root=self.root)}
        self._text, self._parsed = {}, {}

    def submodule(self, rel):
        """The submodule REL is in, or is; None for the checkout's own."""
        return next((s for s in self.submodules if rel == s or rel.startswith(s + "/")), None)

    def missing(self, rel):
        """None when REL is a file of the checkout or of a submodule of it, else why not."""
        home = self.submodule(rel)
        if home is None:
            return None if rel in self.files else f"{rel}: no such tracked file"
        if (self.root / rel).is_file():
            return None
        if not any((self.root / home).iterdir() if (self.root / home).is_dir() else ()):
            return f"{home} is not checked out (git submodule update --init)"
        return f"{rel}: no such file in the submodule"

    def text(self, rel):
        if rel not in self._text:
            self._text[rel] = (self.root / rel).read_text(errors="replace")
        return self._text[rel]

    def parsed(self, rel):
        if rel not in self._parsed:
            try:
                self._parsed[rel] = parse(self.text(rel))
            except Exception:  # a file that is not YAML has no keys or names
                self._parsed[rel] = None
        return self._parsed[rel]

    def top(self, rel):
        data = self.parsed(rel)
        return data if isinstance(data, dict) else {}

    def block(self, rel, key):
        """(first line, last line, text) of top-level KEY's block in YAML file REL."""
        lines = self.text(rel).splitlines()
        start = next((i for i, line in enumerate(lines) if re.match(rf"^{re.escape(key)}\s*:", line)), None)
        if start is None:
            return None
        end = start + 1
        while end < len(lines) and not re.match(r"^[^\s#]", lines[end]):
            end += 1
        return start + 1, end, "\n".join(lines[start:end])


def walk(value):
    """Every mapping in VALUE, to any depth."""
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)


def resolve(tree, anchor):
    """None when ANCHOR (path, path#name) resolves, else why not. In a YAML file the name
    is a key at any depth or a task's, handler's or play's name; elsewhere it is text the
    file holds."""
    path, _, name = str(anchor).partition("#")
    if path.rstrip("/") not in tree.dirs and tree.missing(path):
        return tree.missing(path)
    if not name:
        return None
    if path.endswith((".yml", ".yaml")):
        data = tree.parsed(path)
        for m in walk(data):
            if name in m or m.get("name") == name:
                return None
        if data is None and name in tree.text(path):
            return None  # a Jinja-templated YAML file: its text
        return f"{path}: no key or task named {name!r}"
    return None if name in tree.text(path) else f"{path}: no text {name!r}"


def known_platforms(tree, record):
    """Every platform of the table, for a record whose pin it is; none for any other."""
    if record["pin"] != PLATFORMS:
        return set()
    path, _, key = PLATFORMS.partition("#")
    return set(tree.top(path).get(key) or {})


def pin_value(tree, record):
    """The version the record's pin says now (a list of platforms for scheme distro)."""
    path, _, key = record["pin"].partition("#")
    if tree.missing(path):
        raise ValueError(f"pin {record['pin']}: {tree.missing(path)}")
    if record.get("scheme") == "distro" and record["pin"] == PLATFORMS:
        return platforms.ported(tree.top(path).get(key) or {}, record.get("roles") or [])
    if record.get("scheme") == "distro":
        value = tree.top(path)
        for part in key.split("."):
            value = (value or {}).get(part) if isinstance(value, dict) else None
        if isinstance(value, dict):  # platforms or releases as keys: slurm_build_images
            return sorted(str(k) for k in value)
        raise ValueError(f"pin {record['pin']}: not {PLATFORMS} or a mapping of releases")
    if path.endswith((".yml", ".yaml")):
        block = tree.block(path, key)
        if block is None:
            raise ValueError(f"pin {record['pin']}: no top-level {key}")
        text, value = block[2], tree.top(path).get(key)
    else:
        text = "\n".join(line for line in tree.text(path).splitlines() if key in line)
        if not text:
            raise ValueError(f"pin {record['pin']}: no line holds {key!r}")
        value = None
    if record.get("version_from"):
        found = [m.group(1) for m in re.finditer(record["version_from"], text)]
        if not found:
            raise ValueError(f"pin {record['pin']}: version_from matches nothing")
        return max(found, key=numbers)
    images = image_pins.PINNED.findall(text if value is None else str(value))
    if images:
        tags = sorted({ref.rsplit(":", 1)[1] for ref, _ in images})
        if len(tags) > 1:
            raise ValueError(f"pin {record['pin']}: several images; say version_from")
        return tags[0]
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return str(value)
    raise ValueError(f"pin {record['pin']}: not one version; say version_from")


def pin_lines(tree, pin):
    """(file, {line numbers}) a record's pin covers."""
    path, _, key = pin.partition("#")
    if path not in tree.files:
        return path, set()
    if path.endswith((".yml", ".yaml")):
        block = tree.block(path, key.split(".")[0])
        return path, set(range(block[0], block[1] + 1)) if block else set()
    return path, {i for i, line in enumerate(tree.text(path).splitlines(), 1) if key in line}


def catalog(root=ROOT):
    """(file, line, what) of every version pin the roles hold (upstream.py, image_pins.py)."""
    found = []
    for name, value, _kind, _args, where in upstream.annotated_pins(root):
        rel, line = where.rsplit(":", 1)
        found.append((rel, int(line), f"{name} {value}"))
    for ref, _sha, where in image_pins.pins(root):
        rel, line = where.rsplit(":", 1)
        if rel.startswith("roles/"):  # the molecule platform is the tests', not a host's
            found.append((rel, int(line), ref))
    return found


def record_files(tree):
    """{component: (file, its data)} from conformance/*.yml; ValueError on a malformed file."""
    out = {}
    for rel in sorted(f for f in tree.files if re.fullmatch(rf"{RECORDS}/[\w-]+\.ya?ml", f)):
        if rel == DEADLINES:
            continue
        try:
            data = parse(tree.text(rel))
        except yaml.YAMLError as e:
            raise ValueError(f"{rel}: not YAML: {str(e).splitlines()[-1].strip()}") from e
        if not isinstance(data, dict) or not isinstance(data.get("upstreams"), list):
            raise ValueError(f"{rel}: a mapping with an upstreams list")
        out[Path(rel).stem] = (rel, data)
    return out


def records(tree):
    """{component: [record]} from conformance/*.yml; ValueError on a malformed file."""
    return {
        comp: [dict(r, _file=rel) for r in data["upstreams"]]
        for comp, (rel, data) in record_files(tree).items()
    }


def parked(tree):
    """{component: its parked: mapping} of the components parked in their files."""
    return {comp: data["parked"] for comp, (_, data) in record_files(tree).items() if "parked" in data}


def deadlines(tree):
    """{class: date} from conformance/deadlines.yml; ValueError when it is not one date
    per class."""
    data = parse(tree.text(DEADLINES)) if DEADLINES in tree.files else None
    due = (data or {}).get("due") if isinstance(data, dict) else None
    if not isinstance(due, dict) or set(due) != set(CLASSES):
        raise ValueError(f"{DEADLINES}: due names one date for each of {', '.join(CLASSES)}")
    try:
        return {k: as_date(v) for k, v in due.items()}
    except ValueError as e:
        raise ValueError(f"{DEADLINES}: a due date is YYYY-MM-DD ({e})") from e


def item_class(r, q):
    """An open requirement's class: user when a user command needs it, else its own."""
    needs = {n for c in r.get("commands") or [] for n in c.get("needs") or []}
    return "user" if q.get("id") in needs else q.get("class", "other")


def due(r, q, dates):
    """The date an open requirement is due: its class's, or its own until when earlier."""
    when = dates[item_class(r, q)]
    return min(when, as_date(q["until"])) if q.get("until") else when


def registry(root):
    reg = component_playbooks.registry(root) or {}
    return reg, component_playbooks.managed(root) or {}


def component_role(reg, name):
    return (reg.get(name) or {}).get("role") or name


# ---------------------------------------------------------------- the gate


def defaults_value(tree, roles, var):
    """(found, value) of VAR in ROLES' defaults or vars."""
    for role in roles:
        for rel in [f"roles/{role}/defaults/main.yml"] + sorted(
            f for f in tree.files if f.startswith(f"roles/{role}/vars/") and f.endswith((".yml", ".yaml"))
        ):
            if rel in tree.files and var in tree.top(rel):
                return True, tree.top(rel)[var]
    return False, None


def holds(value, want):
    """Whether a default's VALUE meets WANT: equal, or {contains: [...], excludes: [...]}
    over a list; over a mapping of lists (packages per OS family), {contains: {Debian:
    [...]}} checks each named list."""
    if isinstance(want, dict) and set(want) <= {"contains", "excludes"}:
        if isinstance(value, dict):
            # A list against a mapping names no family: it never holds.
            if not all(isinstance(want.get(how) or {}, dict) for how in ("contains", "excludes")):
                return False
            return all(
                holds(value.get(key), {how: items})
                for how in ("contains", "excludes")
                for key, items in (want.get(how) or {}).items()
            )
        have = value if isinstance(value, list) else []
        return all(w in have for w in want.get("contains") or []) and not any(
            w in have for w in want.get("excludes") or []
        )
    return value == want


def literal(value):
    """Whether a default is its own value, not a Jinja expression over others (those get
    their expect)."""
    return "{{" not in json.dumps(value, default=str)


def capability_defaults(tree, role):
    rel = f"roles/{role}/defaults/main.yml"
    if rel not in tree.files:
        return {}
    return {k: v for k, v in tree.top(rel).items() if isinstance(v, bool) or CAPABILITY_NAME.search(str(k))}


def switch_defaults(tree, role):
    """ROLE's switches: the defaults that are a boolean, or an expression over other
    settings (a switch derived from them, such as a host's groups)."""
    rel = f"roles/{role}/defaults/main.yml"
    if rel not in tree.files:
        return set()
    return {
        k for k, v in tree.top(rel).items() if isinstance(v, bool) or (isinstance(v, str) and not literal(v))
    }


def as_date(value):
    """VALUE (a date or a timestamp YAML read, or "YYYY-MM-DD") as a datetime.date, by
    days.parse; ValueError for anything else, none included."""
    try:
        day = days.parse(value)
    except TypeError as e:
        raise ValueError(str(e)) from None
    if day is None:
        raise ValueError("no date")
    return day


def check_record(tree, comp, r, today, problems, notes, dates=None, overdue=None):
    """Judge record R of COMP into PROBLEMS and NOTES; its open requirements past their
    dates go to OVERDUE as (where, requirement, date)."""
    where = f"{r['_file']}: {r.get('name', '?')}"
    overdue = [] if overdue is None else overdue

    def bad(msg):
        problems.append(f"{where}: {msg}")

    for k in ("name", "pin", "scheme", "version"):
        if k not in r:
            bad(f"needs {k}")
    unknown = set(r) - RECORD_KEYS - {"_file"}
    if unknown:
        bad(f"unknown keys {sorted(unknown)}")
    if r.get("scheme") not in SCHEMES:
        bad(f"scheme is one of {', '.join(SCHEMES)}")
        return
    # A distribution package's name per platform and its project's releases
    # (scripts/deepops/upstream.py --distro): both or neither, on a distro record.
    if bool(r.get("packages")) != bool(r.get("upstream")):
        bad("packages and upstream go together")
    elif r.get("packages") and r["scheme"] != "distro":
        bad("packages and upstream belong to a distro record (a pin has its own upstream line)")
    elif r.get("packages"):
        named = set(r["version"] if isinstance(r["version"], list) else []) | set(r.get("unaudited") or [])
        if not isinstance(r["packages"], dict) or set(r["packages"]) - named:
            bad(f"packages names a package for each of the record's platforms ({', '.join(sorted(named))})")
        if r["upstream"].split(" ", 1)[0] not in ("git", "pypi"):
            bad("upstream is a git or pypi source, as an upstream line")
    if "pin" not in r or "version" not in r:
        return
    try:
        pinned = pin_value(tree, r)
    except ValueError as e:
        bad(str(e))
        return
    # The version against the pin.
    if r["scheme"] == "distro":
        wrote = sorted(r["version"]) if isinstance(r["version"], list) else [r["version"]]
        unaudited = sorted(r.get("unaudited") or [])
        if unaudited and not r.get("unaudited_reason"):
            bad("unaudited platforms need unaudited_reason")
        new = sorted(set(pinned) - set(wrote) - set(unaudited))
        # A platform of the table a role is still pending on may be named already: its
        # documents are read before its scenarios can pass (docs/deepops/platforms.md).
        gone = sorted((set(wrote) | set(unaudited)) - set(pinned) - known_platforms(tree, r))
        if new:
            problems.append(
                "\n".join(
                    [
                        f"{where}: {r['pin']} now names {', '.join(new)}, which the record was not written "
                        "for: re-read the distribution's documents of the package for it"
                    ]
                    + reread(r, new[0].split()[-1], str(wrote[0]).split()[-1] if wrote else None)
                )
            )
        if gone:
            bad(f"{r['pin']} no longer names {', '.join(gone)}: take it out of the record")
    else:
        kind = bump_kind(r["scheme"], str(r["version"]), pinned)
        acked = {str(p.get("version")) for p in r.get("patches") or []}
        for p in r.get("patches") or []:
            if bump_kind(r["scheme"], str(r["version"]), str(p.get("version"))) != "patch":
                bad(f"patches: {p.get('version')} is not a patch release of {r['version']}")
            if not p.get("notes") or not p.get("read"):
                bad(f"patches: {p.get('version')} needs notes (the release notes URL) and read (a date)")
        if kind == "patch" and pinned in acked:
            pass
        elif kind != "same":
            problems.append(moved_message(r, pinned, kind))
    if r.get("audit") == "pending":
        if not r.get("reason"):
            bad("audit: pending needs a reason")
        return
    if r.get("audit") not in (None, "pending"):
        bad("audit is pending or left out")
    # A full record.
    docs = r.get("documents") or []
    if not docs:
        bad("lists no documents read (or say audit: pending)")
    urls = set()
    for d in docs:
        if not (isinstance(d, dict) and d.get("url") and d.get("title")):
            bad(f"document {d!r}: needs url and title")
            continue
        if bool(d.get("read")) == bool(d.get("refused")):
            bad(f"document {d!r}: needs read, or refused (the day its site refused the tool), not both")
            continue
        urls.add(str(d["url"]).split("#")[0])
    if not r.get("release_notes"):
        bad("needs release_notes (the changelog or release notes URL)")
    roles = r.get("roles") or []
    # A submodule is run as it is: what judges it is its settings, in the anchors.
    # Nor has what scripts or playbooks run and no role installs (used_by): the validation
    # images, the charts of scripts/k8s.
    used_by = r.get("used_by") or []
    if not roles and not used_by and not tree.submodule(str(r.get("pin", "")).partition("#")[0]):
        bad(
            "needs roles (the roles whose code it judges), or used_by (what runs it, where no role installs it)"
        )
    key = str(r.get("pin", "")).partition("#")[2].split(".")[0]
    for path in used_by:
        if resolve(tree, path):
            bad(f"used_by: {resolve(tree, path)}")
        elif path not in tree.files or key not in tree.text(path):
            bad(f"used_by: {path} does not read {key}: it no longer runs this")
    for role in roles:
        if f"roles/{role}" not in tree.dirs:
            bad(f"roles: no role {role}")
    ids, reqs = set(), r.get("requirements") or []
    if not reqs:
        bad("has no requirements")
    for item in reqs + (r.get("assumptions") or []):
        if item.get("id") in ids:
            bad(f"id {item.get('id')} twice")
        ids.add(item.get("id"))
        if not item.get("id") or not item.get("text"):
            bad(f"{item.get('id', '?')}: needs id and text")
        src = str(item.get("source") or "")
        if not (src.split("#")[0] in urls or src.startswith("observed:")):
            bad(f"{item.get('id')}: source must be one of the documents' URLs (or 'observed: ...')")
        for anchor in item.get("code") or []:
            why = resolve(tree, anchor)
            if why:
                bad(f"{item.get('id')}: dead anchor {anchor} ({why})")
    for a in r.get("assumptions") or []:
        if a.get("kind", "other") not in ASSUMPTION_KINDS:
            bad(f"{a.get('id')}: kind is one of {', '.join(ASSUMPTION_KINDS)}")
    caps = {(role, k): v for role in roles for k, v in capability_defaults(tree, role).items()}
    for q in reqs:
        verdict = q.get("verdict")
        if verdict not in VERDICTS:
            bad(f"{q.get('id')}: verdict is one of {', '.join(VERDICTS)}")
            continue
        if verdict in ("deviates", "not-applicable") and not q.get("reason"):
            bad(f"{q.get('id')}: {verdict} needs the reason written")
        expect = q.get("expect") or {}
        for var, want in expect.items():
            found, value = defaults_value(tree, roles, var)
            if not found:
                bad(f"{q.get('id')}: expect names {var}, which no role of the record defines")
            elif not holds(value, want):
                if verdict == "conforms":
                    bad(
                        f"{q.get('id')}: expects {var} {json.dumps(want)}, the code has {json.dumps(value, default=str)}"
                    )
            elif verdict == "open":
                notes.append(f"{where}: {q.get('id')}: open, but its expect now holds: judge it again")
        if verdict == "conforms":
            code = set(q.get("code") or [])
            missing = sorted(
                k
                for (role, k), v in caps.items()
                if f"roles/{role}/defaults/main.yml#{k}" in code and k not in expect and literal(v)
            )
            if missing:
                bad(
                    f"{q.get('id')}: conforms on {', '.join(missing)}: say the value the documents ask in expect"
                )
        if verdict == "open":
            for anchor in q.get("code") or []:
                if "#" not in str(anchor):
                    bad(
                        f"{q.get('id')}: open, and its code names the whole of {anchor}: name the place "
                        "(path#variable, path#task, path#text), so that a change there is reminded of it"
                    )
            if not q.get("finding"):
                bad(f"{q.get('id')}: open needs finding (the report's id)")
            elif q.get("class", "other") not in CLASSES[1:]:
                bad(f"{q.get('id')}: class is risk or other (user is a requirement a user command needs)")
            else:
                try:
                    when = due(r, q, dates)
                    as_date(q.get("looked", when))
                except ValueError:
                    bad(f"{q.get('id')}: until and looked are dates (YYYY-MM-DD)")
                else:
                    if when < today:
                        overdue.append((where, q, when))
        elif {"class", "until", "looked"} & set(q):
            bad(f"{q.get('id')}: class, until and looked belong to an open requirement")
    verdicts = {q.get("id"): q.get("verdict") for q in reqs}
    for c in r.get("commands") or []:
        if not c.get("command"):
            bad(f"command {c!r}: needs command")
        for need in c.get("needs") or []:
            if need not in verdicts:
                bad(f"{c.get('command')}: needs {need}, no such requirement")
            elif verdicts[need] in ("deviates", "not-applicable"):
                bad(
                    f"{c.get('command')}: users need {need}, which {verdicts[need]}: a deviation cannot break a user command"
                )
        if c.get("smoke"):
            why = resolve(tree, c["smoke"])
            if why:
                bad(f"{c.get('command')}: dead smoke anchor {c['smoke']} ({why})")
    for var, why in (r.get("own_settings") or {}).items():
        if not why:
            bad(f"own_settings.{var}: say why it is deepops' own")
        if UPSTREAM_ONLY.search(str(var)):
            bad(f"own_settings.{var}: a package or install switch is upstream's: name it in a requirement")
        if not any(var in switch_defaults(tree, role) for role in roles):
            bad(f"own_settings.{var}: not a switch in the defaults of {', '.join(roles)}")


def referenced(recs):
    """{(role, variable)} named by any full record (code anchors, expect, own_settings)."""
    out = set()
    for comp_records in recs.values():
        for r in comp_records:
            if r.get("audit") == "pending":
                continue
            for item in (r.get("requirements") or []) + (r.get("assumptions") or []):
                for anchor in item.get("code") or []:
                    m = re.fullmatch(r"roles/([^/]+)/defaults/main\.ya?ml#(\w+)", str(anchor))
                    if m:
                        out.add(m.groups())
                for var in item.get("expect") or {}:
                    out |= {(role, var) for role in r.get("roles") or []}
            out |= {(role, var) for role in r.get("roles") or [] for var in r.get("own_settings") or {}}
    return out


def touched(tree, comp, rs, changed):
    """The first changed file that is COMP's: its record file, a file of its roles, its
    pin's file or a file its code anchors name; None when none is (CHANGED None: unknown,
    every component is touched)."""
    if changed is None:
        return "the change could not be read"
    files = {f"{RECORDS}/{comp}.yml"}
    prefixes = tuple(f"roles/{role}/" for r in rs for role in r.get("roles") or [])
    for r in rs:
        pin = str(r.get("pin", "")).partition("#")[0]
        files |= {pin, tree.submodule(pin) or pin}  # a submodule moves as one entry
        files |= {str(path).partition("#")[0] for path in r.get("used_by") or []}
        for item in (r.get("requirements") or []) + (r.get("assumptions") or []):
            files |= {str(a).partition("#")[0] for a in item.get("code") or []}
    return next((f for f in sorted(changed) if f in files or f.startswith(prefixes)), None)


def place(text, name):
    """What NAME names in TEXT: the block of a YAML key or of a task, with the comment above
    it, else each line that holds NAME. [] where there is none."""
    lines, found = text.splitlines(), []
    head = re.compile(
        rf"""(\s*)(?:- )?(?:name:\s*["']?{re.escape(name)}["']?\s*$|["']?{re.escape(name)}["']?\s*:)"""
    )
    for start, line in enumerate(lines):
        m = head.match(line)
        if not m:
            continue
        depth, end = len(m.group(1)), start + 1
        while end < len(lines) and (
            not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > depth
        ):
            end += 1
        while start and lines[start - 1].lstrip().startswith("#"):
            start -= 1
        found.append("\n".join(lines[start:end]).rstrip())
    return found or [line for line in lines if name in line]


def unjudged(tree, comp, rs, changed, old):
    """[(record, requirement, anchor)] of COMP's open requirements whose anchored place the
    change alters while the requirement stays as it was: mended, it would stay open in the
    record for good (68 of 103 did, by 2026-12-28). OLD gives a file's text
    before the change (None: there was none)."""
    before = parse(old(f"{RECORDS}/{comp}.yml") or "") or {}
    was = [q for r in before.get("upstreams") or [] for q in r.get("requirements") or []]
    out = []
    for r in rs:
        for q in r.get("requirements") or []:
            if q.get("verdict") != "open" or q not in was:
                continue
            for anchor in q.get("code") or []:
                path, _, name = str(anchor).partition("#")
                if path in changed and place(old(path) or "", name) != place(tree.text(path), name):
                    out.append((r, q, anchor))
                    break
    return out


def changed_files(root=ROOT, base="origin/main"):
    """The files the change in ROOT holds against its merge base with BASE (committed,
    staged, unstaged and untracked), or None when git cannot say."""

    def git(*args):
        out = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, errors="surrogateescape"
        )
        if out.returncode:
            raise ValueError(out.stderr.strip())
        return out.stdout.splitlines()

    try:
        since = git("merge-base", "HEAD", base)[0]
        # Untracked files are what git status lists as "??" (not ignored ones).
        untracked = {
            line[3:] for line in git("status", "--porcelain", "--untracked-files=all") if line[:3] == "?? "
        }
        return set(git("diff", "--name-only", since)) | untracked
    except (ValueError, IndexError, OSError):
        return None


def text_before(root=ROOT, base="origin/main"):
    """A function that gives a file's text (path from ROOT) at the merge base with BASE,
    None where it was not there, or None itself when git cannot say."""

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, errors="replace", check=False
        )

    since = git("merge-base", "HEAD", base)
    if since.returncode:
        return None

    def read(rel):
        out = git("show", f"{since.stdout.strip()}:{rel}")
        return None if out.returncode else out.stdout

    return read


def config_dirs(root=ROOT):
    """The configs whose switches a parked component must keep off: config.example, and
    the site's (DEEPOPS_CONFIG_DIR, else config/) when there is one."""
    site = Path(os.environ.get("DEEPOPS_CONFIG_DIR") or Path(root) / "config")
    return [Path(root) / "config.example"] + ([site] if (site / "inventory").exists() else [])


def switched_on(root, comp, switches, dirs):
    """Where SWITCHES (templates) of a parked COMP render true: [(config, host, switch)],
    each host of each config of DIRS resolved as a deploy does (settings.py; a config
    with no hosts: its all group), a switch that needs what only a host knows counted
    as on."""
    import component_expected
    import settings

    tree = settings.Tree(Path(root))
    owner_map = settings.owners(tree, private=True)
    found = []
    for d in dirs:
        config = settings.Config(settings.site_tree(d))
        for host in sorted(config.hosts) or ["@all"]:
            values = component_expected.Values.of(config, host, owner_map)
            for switch in switches:
                got = component_expected.value(switch, values)
                if isinstance(got, component_expected.Unchecked) or bools.to_bool(str(got).strip()):
                    found.append((d.name, host, switch))
    return found


def parked_switches(reg, comp, entry):
    """The switches of a parked COMP: the registry's rules, or its parked: switch."""
    rules = (reg.get(comp) or {}).get("rules") or []
    return [r["switch"] for r in rules if "switch" in r] or ([entry["switch"]] if entry.get("switch") else [])


def check(root=ROOT, today=None, changed=None, configs=None, old=None):
    """(problems, notes, warnings, summary) of the records against the tree: CHANGED
    (the files the change touches; None: unknown) decides whether a requirement past
    its date is a problem or a warning, OLD (text_before()) what the change alters of
    the places an open one names, CONFIGS (config_dirs()) whether a parked
    component may stay parked."""
    today = today or datetime.date.today()
    tree = Tree(root)
    problems, notes, warnings, summary = [], [], [], []
    try:
        recs = records(tree)
        dates = deadlines(tree)
        parks = parked(tree)
    except ValueError as e:
        return [str(e)], notes, warnings, summary
    reg, managed = registry(root)
    for comp, rs in recs.items():
        known = comp in reg or comp in managed or f"roles/{comp}" in tree.dirs
        if not known and comp not in {Path(s).name for s in tree.submodules}:
            problems.append(
                f"{RECORDS}/{comp}.yml: {comp} is no component of the registry, no role and no submodule"
            )
        names = [r.get("name") for r in rs]
        for n in {n for n in names if names.count(n) > 1}:
            problems.append(f"{RECORDS}/{comp}.yml: {n} twice")
        overdue = []
        for r in rs:
            check_record(tree, comp, r, today, problems, notes, dates, overdue)
        for r, q, anchor in unjudged(tree, comp, rs, changed, old) if changed and old else []:
            problems.append(
                f"{RECORDS}/{comp}.yml: {r.get('name')}: {q.get('id')}: this change alters {anchor}, which "
                "this open requirement names: judge it again in the same change (its verdict and text), or "
                f"say that it still stands with looked: {today}"
            )
        count = sum(q.get("verdict") == "open" for r in rs for q in r.get("requirements") or [])
        if comp in parks:
            entry = parks[comp] if isinstance(parks[comp], dict) else {}
            switches = parked_switches(reg, comp, entry)
            if not isinstance(entry.get("reason"), str) or not entry["reason"]:
                problems.append(f"{RECORDS}/{comp}.yml: parked needs reason (why no config uses it)")
            if comp in reg and entry.get("switch"):
                problems.append(
                    f"{RECORDS}/{comp}.yml: parked: switch is the registry's rules for {comp}: leave it out"
                )
            on = switched_on(root, comp, switches, configs if configs is not None else config_dirs(root))
            for config, host, switch in on:
                problems.append(
                    f"{RECORDS}/{comp}.yml: {comp} is parked, but {config} switches it on ({host}: {switch}): "
                    "take parked out, so its open requirements have their dates again"
                )
            how = (
                f"un-parked when {' or '.join(switches)}"
                if switches
                else "no switch: un-park it by hand before its playbook runs"
            )
            summary.append(f"parked: {comp}, {count} open ({entry.get('reason')}; {how})")
            continue
        for where, q, when in overdue:
            text = f"{where}: {q.get('id')}: open past its date {when} ({q['finding']})"
            hit = touched(tree, comp, rs, changed)
            if hit:
                problems.append(f"{text}, and this change touches {comp} ({hit}): fix it or judge it again")
            else:
                warnings.append(text)
    # Every pin has a record.
    covered = {}
    for rs in recs.values():
        for r in rs:
            if "pin" in r:
                path, lines = pin_lines(tree, r["pin"])
                covered.setdefault(path, set()).update(lines)
    for rel, line, what in catalog(root):
        if line not in covered.get(rel, set()):
            problems.append(
                f"{rel}:{line}: {what}: no conformance record pins it "
                f"(add one to {RECORDS}/<component>.yml: docs/deepops/conformance.md)"
            )
    # Every capability default of a recorded role is named.
    named = referenced(recs)
    roles = sorted(
        {
            role
            for rs in recs.values()
            for r in rs
            if r.get("audit") != "pending"
            for role in r.get("roles") or []
        }
    )
    for role in roles:
        for var in capability_defaults(tree, role):
            if (role, var) not in named:
                problems.append(
                    f"roles/{role}/defaults/main.yml: {var} switches what the role installs or enables, "
                    f"and no conformance record names it: cite the requirement or assumption it serves "
                    f"(or own_settings, for a boolean that is deepops' own)"
                )
    return problems, notes, warnings, summary


def moved_message(r, pinned, kind):
    old = str(r["version"])
    lines = [
        f"{r['_file']}: {r['name']}: the pin moved {old} -> {pinned} ({r['pin']}), "
        + (
            "a patch release: read its release notes and add to patches: "
            f'{{version: "{pinned}", notes: <URL>, read: <date>}} (or refresh the record)'
            if kind == "patch"
            else f"a feature release: refresh the record for {pinned} before the pin moves"
        )
    ]
    lines += reread(r, pinned, kind=kind)
    lines.append(
        f"  (scripts/deepops/conformance.py bump {Path(r['_file']).stem} {pinned} lists what each document answers)"
    )
    return "\n".join(lines)


def reread(r, new, old=None, kind="feature"):
    old = old or r.get("version")
    out = []
    notes = str(r.get("release_notes") or "")
    if notes:
        out.append(f"  release notes: {derive(notes, old, new) or notes}")
    docs = r.get("documents") or []
    if docs:
        out.append(
            f"  re-read, for {new}:"
            if kind != "patch"
            else f"  where the release notes touch them, re-read for {new}:"
        )
        for d in docs:
            url = derive(str(d.get("url")), old, new)
            seen = (
                f"read {d.get('read')} for {old}"
                if d.get("read")
                else f"refuses automated reads ({d.get('refused')}): for a person to read"
            )
            out.append(
                f"    {url or d.get('url')}  ({d.get('title')}; {seen}"
                + ("" if url else "; names no version: check it covers the new one")
                + ")"
            )
    else:
        out.append("  the record lists no documents (audit pending): this is the moment to write them")
    return out


# ---------------------------------------------------------------- commands


def find(recs, name):
    name = name.lower()
    hits = [(c, r) for c, rs in recs.items() for r in rs if str(r.get("name", "")).lower() == name]
    hits = hits or [(c, r) for c, rs in recs.items() if c.lower() == name for r in rs]
    hits = hits or [(c, r) for c, rs in recs.items() for r in rs if name in str(r.get("name", "")).lower()]
    return hits


def user_steps(reg, managed, comp):
    """The user-path suite's steps that prove COMPONENT (its `user:` in the registry,
    scripts/validation/validate_user_paths.py)."""
    steps = (reg.get(comp) or managed.get(comp) or {}).get("user")
    return steps if isinstance(steps, list) else []


def cmd_bump(root, name, new):
    tree = Tree(root)
    reg, managed = registry(root)
    hits = find(records(tree), name)
    if not hits:
        print(f"no record names {name}: {RECORDS}/*.yml", file=sys.stderr)
        return 1
    for comp, r in hits:
        old = str(r.get("version"))
        kind = bump_kind(r.get("scheme"), old, new)
        print(f"{r['name']} ({RECORDS}/{comp}.yml): {old} -> {new}, pin {r['pin']}")
        print(
            {
                "same": "  the record is already written for it",
                "patch": "  a patch release: reading its release notes is enough unless they change "
                "something below; then add a patches: entry",
                "feature": "  a feature release: refresh the whole record (documents, verdicts, version)",
            }[kind]
        )
        for line in reread(r, new, kind=kind):
            print(line)
        if r.get("audit") == "pending":
            print(f"  audit pending: {r.get('reason')}")
            continue
        by_doc = {}
        for q in r.get("requirements") or []:
            by_doc.setdefault(str(q.get("source", "")).split("#")[0], []).append(q)
        print("  assumptions (what moves first in a new release; check each):")
        for a in r.get("assumptions") or []:
            print(f"    [{a.get('kind', 'other')}] {a['id']}: {a['text']}")
            for anchor in a.get("code") or []:
                print(f"        code: {anchor}")
        print("  requirements, by the document that states them:")
        for src, qs in by_doc.items():
            print(f"    {derive(src, old, new) or src}")
            for q in qs:
                extra = f" ({q.get('finding')}, until {q.get('until')})" if q.get("verdict") == "open" else ""
                print(f"      {q['verdict']:15} {q['id']}: {q['text']}{extra}")
                for anchor in q.get("code") or []:
                    print(f"          code: {anchor}")
        needed = [c for c in r.get("commands") or [] if c.get("needs")]
        if needed:
            print("  user commands to run after the bump:")
            for c in needed:
                print(
                    f"    {c['command']}  (needs {', '.join(c['needs'])}; smoke: {c.get('smoke') or 'none yet'})"
                )
        steps = user_steps(reg, managed, comp)
        print(
            "  user-path steps that prove it (scripts/validation/validate_user_paths.py): "
            + (", ".join(steps) if steps else "none in the registry")
        )
    return 0


def open_items(recs):
    out = []
    for comp, rs in sorted(recs.items()):
        for r in rs:
            for q in r.get("requirements") or []:
                if q.get("verdict") == "open":
                    out.append((comp, r["name"], q))
    return out


def open_dates(tree):
    """[(due date or "parked", class, component, record, requirement)] of every open
    requirement."""
    recs, dates, parks = records(tree), deadlines(tree), parked(tree)
    out = []
    for comp, rs in sorted(recs.items()):
        for r in rs:
            for q in r.get("requirements") or []:
                if q.get("verdict") == "open":
                    when = "parked" if comp in parks else str(due(r, q, dates))
                    out.append((when, item_class(r, q), comp, r["name"], q))
    return out


def cmd_open(root):
    items = open_dates(Tree(root))
    for when, cls, comp, name, q in sorted(items, key=lambda i: (i[0], i[2])):
        print(f"{when}  {cls:5}  {comp}/{name}  {q['id']}  [{q.get('finding')}]  {q['text']}")
    print(f"{len(items)} open")
    return 0


def cmd_list(root):
    tree = Tree(root)
    recs = records(tree)
    reg, managed = registry(root)
    for comp, rs in sorted(recs.items()):
        for r in rs:
            state = (
                "pending: " + str(r.get("reason"))
                if r.get("audit") == "pending"
                else (
                    f"{len(r.get('requirements') or [])} requirements, "
                    f"{sum(q.get('verdict') == 'open' for q in r.get('requirements') or [])} open"
                )
            )
            print(f"{comp:28} {r['name']:30} {str(r['version']):18} {state}")
    missing = sorted(n for n, c in reg.items() if n not in recs and "retired" not in (c or {}))
    missing += sorted(n for n, e in managed.items() if n not in recs and (e or {}).get("kind") != "operation")
    print(f"\nRegistry components and managed roles with no record ({len(missing)}): " + ", ".join(missing))
    return 0


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("command", choices=["check", "open", "list", "bump"])
    parser.add_argument("args", nargs="*", metavar="NAME VERSION")
    args = parser.parse_args(argv)
    if args.command == "bump":
        if len(args.args) != 2:
            parser.error("bump takes NAME VERSION")
        return cmd_bump(ROOT, *args.args)
    if args.args:
        parser.error(f"{args.command} takes no arguments")
    if args.command == "open":
        return cmd_open(ROOT)
    if args.command == "list":
        return cmd_list(ROOT)
    problems, notes, warnings, summary = check(ROOT, changed=changed_files(ROOT), old=text_before(ROOT))
    for n in notes:
        print(f"note: {n}")
    # scripts/check.sh shows the warning lines of a step that passes.
    for w in warnings:
        print(f"warning: {w}, in a component this change does not touch")
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"{len(problems)} conformance problem(s): docs/deepops/conformance.md", file=sys.stderr)
        return 1
    recs = records(Tree(ROOT))
    for s in summary:
        print(f"summary: {s}")
    print(f"{sum(map(len, recs.values()))} records, {len(open_items(recs))} open requirements")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
