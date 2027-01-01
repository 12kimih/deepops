#!/usr/bin/env python3
"""Which pinned versions have a newer upstream release.

    upstream.py          report every pin and its newest upstream release
    upstream.py --check  exit 1 when any pin is behind (or its upstream cannot be read)
    upstream.py --json   the same as JSON
    upstream.py --distro also each distribution package against its upstream (report only)

Every version deepops installs is pinned in a role's defaults, and the line above each
pin says where its releases are published, so the pin and its source sit together:

    # upstream: git https://github.com/NVIDIA/enroot v?(\\d+)\\.(\\d+)\\.(\\d+)
    enroot_version: "4.2.1"

  git URL REGEX      the repository's tags (git ls-remote, no API limits); REGEX matches
                     a release tag whole, its groups are the version's numbers
  release URL REGEX  the release its GitHub project calls the latest, its tag as for git:
                     for one that publishes each first as a pre-release, which a tag
                     does not say
  pypi NAME [PY]     PyPI's newest release of NAME; with PY (3.9), the newest final
                     release whose Requires-Python admits that interpreter
  helm INDEX CHART   the newest non-prerelease version of CHART in a chart index.yaml
  deb PACKAGES NAME  the newest version of NAME in an APT Packages index (.gz or plain)
  oci REF REGEX      the tags of an OCI artifact (a Helm chart in a registry) matching
                     REGEX, as for git
  cuda               NVIDIA's CUDA listings (scripts/deepops/cuda_releases.py)
  manual URL         checked by a person (no machine-readable release list); listed
  hold REASON        deliberately not moved (REASON says why and until when); listed

Container images need no line: every repo:tag@sha256 pin (scripts/deepops/image_pins.py)
is compared with the newest tag of the same shape in its registry (v3.15.0 with vN.N.N,
4.6.1-4.8.4-distroless with N.N.N-N.N.N-distroless). An image pinned at more than one
major (a build image per platform: Rocky Linux's 9 and 10) is a pin per major, each
compared within its own: 9 is not behind 10. A line above an image pin narrows
it (`# upstream: registry REGEX`, e.g. Ubuntu's LTS releases only) or holds it
(`# upstream: hold REASON`). Python's pins are pyproject.toml's.

What deepops installs from a distribution is no pin: it moves with the platform's
updates. Its conformance record (scheme distro) may name the package on each platform
and its project's releases, in the grammar above (git or pypi):

    packages: {ubuntu-24.04: unbound, rocky-9: unbound}
    upstream: git https://github.com/NLnetLabs/unbound release-(\\d+)\\.(\\d+)\\.(\\d+)

and --distro reads each package's newest version in its platform's indexes (ARCHIVES:
every pocket a host takes updates from) beside the project's newest release, so what
lags is seen. A lag is no failure: --check leaves these rows out.
The standard library, PyYAML and packaging (the locked .venv).
"""

import functools
import gzip
import json
import lzma
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from compression import zstd
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import cuda_releases  # noqa: E402
import image_pins  # noqa: E402
import platforms  # noqa: E402
from repo_files import tracked  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ANNOTATION = re.compile(r"^\s*#\s*upstream:\s*(\S+)\s*(.*)$")
TIMEOUT = 60


def numbers(version):
    """The comparable form of a version: its numbers, in order (v4.2.1-1 -> (4, 2, 1, 1))."""
    return tuple(int(n) for n in re.findall(r"\d+", str(version)))


def is_behind(current, latest):
    """LATEST is newer than CURRENT, compared over CURRENT's precision: a pin of 29.10.0
    is current for the package 29.10.0-1~ubuntu.24.04~noble."""
    have = numbers(current)
    return numbers(latest)[: len(have)] > have


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "deepops-upstream"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        body = response.read()
    decompress = {".gz": gzip.decompress, ".xz": lzma.decompress, ".zst": zstd.decompress}
    return decompress.get(Path(url).suffix, bytes)(body)


def newest_git(url, pattern):
    out = subprocess.run(
        ["git", "ls-remote", "--tags", "--refs", url],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=TIMEOUT,
        check=True,
    ).stdout
    return newest_tag([line.split("refs/tags/", 1)[-1] for line in out.splitlines()], pattern)


def newest_release(url, pattern):
    """The tag /releases/latest leads to: never a pre-release or a draft."""
    request = urllib.request.Request(f"{url}/releases/latest", headers={"User-Agent": "deepops-upstream"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return newest_tag([urllib.parse.unquote(response.url.rsplit("/", 1)[-1])], pattern)


def newest_tag(names, pattern):
    """The newest of NAMES matching PATTERN whole; its groups are the version's numbers."""
    tag = re.compile(pattern)
    # An optional group that took nothing (v(\d+)\.(\d+)(?:\.(\d+))?) is no number of it.
    found = [
        ".".join(g for g in m.groups() if g is not None) if m.groups() else m.group(0)
        for m in map(tag.fullmatch, names)
        if m
    ]
    return max(found, key=numbers) if found else None


def newest_pypi(name, python=None):
    data = json.loads(fetch(f"https://pypi.org/pypi/{name}/json"))
    if python is None:
        return data["info"]["version"]
    found = [
        version
        for version, files in data["releases"].items()
        if re.fullmatch(r"\d+(\.\d+)*", version)
        and files
        and not all(f.get("yanked") for f in files)
        and all(admits(f.get("requires_python"), python) for f in files if not f.get("yanked"))
    ]
    return max(found, key=numbers) if found else None


def admits(spec, python):
    """Whether a Requires-Python SPEC (">=3.9, !=3.10.*") admits the interpreter PYTHON
    ("3.9"): the comparisons Requires-Python uses, over release numbers."""
    have = numbers(python)
    for clause in filter(None, (c.strip() for c in (spec or "").split(","))):
        op, version = re.fullmatch(r"(~=|==|!=|<=|>=|<|>)\s*(\S+)", clause).groups()
        if version.endswith(".*"):
            want = numbers(version[:-2])
            same = have[: len(want)] == want
            if (op == "==") != same:
                return False
            continue
        want = numbers(version)
        size = max(len(want), len(have))
        a, b = have + (0,) * (size - len(have)), want + (0,) * (size - len(want))
        ok = {
            "==": a == b,
            "!=": a != b,
            "<=": a <= b,
            ">=": a >= b,
            "<": a < b,
            ">": a > b,
            "~=": a >= b and have[: len(want) - 1] == want[:-1],
        }[op]
        if not ok:
            return False
    return True


def newest_helm(index, chart):
    entries = yaml.safe_load(fetch(index.rstrip("/") + "/index.yaml"))["entries"].get(chart, [])
    stable = [e["version"] for e in entries if not re.search(r"-(rc|alpha|beta|pre)", e["version"], re.I)]
    return max(stable, key=numbers) if stable else None


def newest_deb(packages, name):
    text = fetch(packages).decode(errors="replace")
    versions = re.findall(rf"^Package: {re.escape(name)}\n(?:[^\n]+\n)*?Version: (\S+)", text, re.M)
    versions = [v.split(":", 1)[-1] for v in versions]  # the epoch (5:29.10.0-1~...) aside
    return max(versions, key=numbers) if versions else None


def newest_cuda():
    found = cuda_releases.newest_per_minor(
        cuda_releases.releases_in(cuda_releases.fetch(f"{cuda_releases.BASE}/redist/"))
    )
    return ".".join(map(str, max(found)))


def current_cuda():
    block = cuda_releases.current_block(cuda_releases.DEFAULTS.read_text())
    return max(re.findall(r"\d+\.\d+\.\d+", block), key=numbers)


def newest_oci(ref, pattern):
    return newest_tag(image_pins.tags(ref.removeprefix("oci://") + ":latest"), pattern)


# Each kind of source that is asked: what asks it, and into how many words its line goes at most
# (a pattern is the rest of the line).
ASKED = {
    "git": (newest_git, 2), "release": (newest_release, 2), "oci": (newest_oci, 2),
    "pypi": (newest_pypi, 0), "helm": (newest_helm, 0), "deb": (newest_deb, 0), "cuda": (newest_cuda, 0),
}  # fmt: skip
# And all a line above a pin may say: these, and what a person sees to.
KINDS = (*ASKED, "manual", "hold")


def newest(kind, args):
    if kind not in ASKED:
        raise ValueError(f"unknown upstream kind {kind!r}")
    ask, words = ASKED[kind]
    return ask(*args.split(None, words - 1))


# Where the roles' pins are; and those of what this repository's own checks run, which no
# host is given (so no conformance record).
ROLES = ("roles/*/defaults/main.yml", "roles/*/vars/*.yml", "roles/*/vars/*.yaml")
TOOLS = ("scripts/deepops/go_tool.py",)


def annotated_pins(root=ROOT, where=ROLES):
    """[(variable, value, kind, args, file:line)] for every `# upstream:` line in the files
    WHERE names, with the pin on the line below it."""
    found = []
    for path in tracked(*where, root=root):
        rel = path.relative_to(root).as_posix()
        lines = path.read_text().splitlines()
        for number, line in enumerate(lines, 1):
            m = ANNOTATION.match(line)
            if not m or m.group(1) == "registry":
                continue  # a registry line narrows the image pin below it: the image pass reads it
            pin = re.match(
                r"^([a-zA-Z_][a-zA-Z0-9_]*)(?::| =)\s*\"?([^\"#]*?)\"?\s*(#.*)?$",
                lines[number] if number < len(lines) else "",
            )
            if not pin:
                raise ValueError(f"{rel}:{number}: an upstream line names the pin on the line below it")
            found.append((pin.group(1), pin.group(2), m.group(1), m.group(2).strip(), f"{rel}:{number + 1}"))
    return found


def annotation_above(where):
    """(kind, args) of an `# upstream:` line right above FILE:LINE, or None."""
    rel, number = where.rsplit(":", 1)
    lines = (ROOT / rel).read_text().splitlines()
    m = ANNOTATION.match(lines[int(number) - 2]) if int(number) > 1 else None
    return (m.group(1), m.group(2).strip()) if m else None


def python_pins(text=None):
    """(name, version, "pypi", name, "pyproject.toml") of each requirement pinned with ==
    in pyproject.toml's dependencies and dependency groups, read as pip reads one
    (packaging.requirements): ara[server]==1.8.0 is ara at 1.8.0."""
    import tomllib

    from packaging.requirements import Requirement

    data = tomllib.loads(text if text is not None else (ROOT / "pyproject.toml").read_text())
    lines = list(data.get("project", {}).get("dependencies") or [])
    for group in (data.get("dependency-groups") or {}).values():
        lines += [line for line in group if isinstance(line, str)]  # {include-group = ...} names no pin
    pins = []
    for line in lines:
        req = Requirement(line)
        exact = [s.version for s in req.specifier if s.operator == "=="]
        if len(exact) == 1:
            pins.append((req.name, exact[0], "pypi", req.name, "pyproject.toml"))
    return pins


def image_shape(tag):
    """A tag's shape: its numbers as \\d+, the rest literal (v3.15.0 -> v\\d+\\.\\d+\\.\\d+)."""
    return re.compile(
        "".join(r"\d+" if part.isdigit() else re.escape(part) for part in re.split(r"(\d+)", tag))
    )


def majors(pins):
    """{image: the leading numbers its tags are pinned at}, for each image pinned at
    more than one: those are compared within their own major."""
    seen = {}
    for ref, _sha, _where in pins:
        image, tag = ref.rsplit(":", 1)
        lead = re.match(r"\D*(\d+)", tag)
        seen.setdefault(image, set()).add(lead.group(1) if lead else None)
    return {image: leads for image, leads in seen.items() if len(leads) > 1}


def within_major(shape, tag):
    """SHAPE with TAG's leading number fixed: 9.9 -> 9\\.\\d+."""
    lead = re.match(r"(\D*)(\d+)", tag)
    if not lead:
        return shape
    pattern = shape.pattern.replace(r"\d+", re.escape(lead.group(2)), 1)
    return re.compile(pattern)


def report():
    rows = []
    for name, value, kind, args, where in annotated_pins() + annotated_pins(where=TOOLS) + python_pins():
        row = {"pin": name, "current": value, "where": where, "source": f"{kind} {args}".strip()}
        if kind in ("manual", "hold"):
            row["status"] = "held" if kind == "hold" else "manual"
        else:
            try:
                latest = newest(kind, args)
                current = current_cuda() if kind == "cuda" else value
                row.update(current=current, latest=latest)
                row["status"] = (
                    "unknown" if latest is None else "behind" if is_behind(current, latest) else "current"
                )
            except Exception as e:  # an unreadable upstream is a finding, not a crash
                row.update(status="unknown", error=f"{type(e).__name__}: {e}"[:200])
        rows.append(row)
    seen = {r["where"] for r in rows}  # an image pin with its own upstream line is reported once
    pins = image_pins.pins()
    per_major = majors(pins)
    for ref, _sha, where in pins:
        image, tag = ref.rsplit(":", 1)
        key = ref if image in per_major else image
        if key in seen or where in seen:
            continue
        seen.add(key)
        row = {"pin": key, "current": tag, "where": where, "source": "registry"}
        kind, args = annotation_above(where) or ("registry", "")
        if kind == "hold":
            rows.append({**row, "status": "held", "source": f"hold {args}"})
            continue
        try:
            shape = re.compile(args) if kind == "registry" and args else image_shape(tag)
            if image in per_major and not (kind == "registry" and args):
                shape = within_major(shape, tag)
            same = [t for t in image_pins.tags(ref) if shape.fullmatch(t)]
            latest = max(same, key=numbers) if same else None
            row.update(
                latest=latest,
                status="unknown" if latest is None else "behind" if is_behind(tag, latest) else "current",
            )
        except Exception as e:
            row.update(status="unknown", error=f"{type(e).__name__}: {e}"[:200])
        rows.append(row)
    return rows


# Where each platform's packages are published, as its hosts take them: Ubuntu's archive
# with its updates and security pockets (main and universe), Rocky Linux's BaseOS,
# AppStream and CRB and EPEL (roles/package_repos).
_UBUNTU = "http://archive.ubuntu.com/ubuntu/dists/{suite}/{component}/binary-amd64/Packages.gz"
_ROCKY = "https://dl.rockylinux.org/pub/rocky/{release}/{repo}/x86_64/os/"
_EPEL = "https://dl.fedoraproject.org/pub/epel/{release}/Everything/x86_64/"
ARCHIVES = {
    **{key: [_UBUNTU.format(suite=entry["release"] + pocket, component=c)
             for pocket in ("", "-updates", "-security") for c in ("main", "universe")]
       for key, entry in platforms.table().items() if key.startswith("ubuntu-")},
    **{f"rocky-{r}": [_ROCKY.format(release=r, repo=repo) for repo in ("BaseOS", "AppStream", "CRB")]
       + [_EPEL.format(release=r)] for r in ("9", "10")},
}  # fmt: skip
RPM = "{http://linux.duke.edu/metadata/common}"
REPO = "{http://linux.duke.edu/metadata/repo}"


def upstream_version(version):
    """The project's version within a distribution's (epoch and packaging revision aside):
    1:9.6p1-3ubuntu13.5 -> 9.6p1."""
    return version.split(":", 1)[-1].rsplit("-", 1)[0] if "-" in version else version.split(":", 1)[-1]


def package_order(version):
    """A distribution version's order: its epoch, then every number of the rest
    (1:9.6p1-3ubuntu13.5 -> (1, (9, 6, 1, 3, 13, 5))), revisions included."""
    epoch, _, rest = version.rpartition(":")
    return int(epoch or 0), numbers(rest)


@functools.lru_cache(maxsize=None)
def index(url):
    """{package: newest version} of one index: an APT Packages file, or the primary
    metadata of the rpm repository at URL (epoch:version-release)."""
    found = {}
    if url.endswith("Packages.gz"):
        text = fetch(url).decode(errors="replace")
        for name, version in re.findall(r"^Package: (\S+)\n(?:[^\n]+\n)*?Version: (\S+)", text, re.M):
            if name not in found or package_order(version) > package_order(found[name]):
                found[name] = version
        return found
    repomd = ET.fromstring(fetch(url + "repodata/repomd.xml"))
    primary = next(d for d in repomd.iter(REPO + "data") if d.get("type") == "primary")
    href = primary.find(REPO + "location").get("href")
    for package in ET.fromstring(fetch(url + href)).iter(RPM + "package"):
        name, v = package.find(RPM + "name").text, package.find(RPM + "version")
        version = f"{v.get('epoch') or 0}:{v.get('ver')}-{v.get('rel')}"
        if name not in found or package_order(version) > package_order(found[name]):
            found[name] = version
    return found


def distro_version(platform, package):
    """PACKAGE's newest version on PLATFORM over all its indexes, or None."""
    versions = [v for url in ARCHIVES[platform] if (v := index(url).get(package))]
    return max(versions, key=package_order) if versions else None


def distro_records(root=ROOT):
    """(record name, file, {platform: package}, kind, args) of every conformance record
    that names its packages and its project's releases."""
    found = []
    for path in tracked("conformance/*.yml", root=root):
        for r in (yaml.safe_load(path.read_text()) or {}).get("upstreams") or []:
            if r.get("packages") and r.get("upstream"):
                kind, _, args = r["upstream"].partition(" ")
                found.append(
                    (r["name"], path.relative_to(root).as_posix(), r["packages"], kind, args.strip())
                )
    return found


def distro_report():
    rows = []
    for name, where, packages, kind, args in distro_records():
        try:
            latest, error = newest(kind, args), None
        except Exception as e:  # an unreadable upstream is a finding, not a crash
            latest, error = None, f"{type(e).__name__}: {e}"[:200]
        for platform, package in sorted(packages.items()):
            row = {"pin": f"{package} ({platform})", "record": name, "where": where, "latest": latest,
                   "source": f"distro {platform}"}  # fmt: skip
            try:
                have = distro_version(platform, package)
            except Exception as e:
                have, error = None, error or f"{type(e).__name__}: {e}"[:200]
            row["current"] = have or "?"
            if have is None or latest is None:
                row.update(status="distro?", **({"error": error} if error else {}))
            else:
                row["status"] = "lags" if is_behind(upstream_version(have), latest) else "distro"
            rows.append(row)
    return rows


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 when any pin is behind or unreadable")
    parser.add_argument("--json", action="store_true", help="the report as JSON")
    parser.add_argument(
        "--distro", action="store_true", help="also each distribution package against its upstream"
    )
    args = parser.parse_args(argv)
    rows = report()
    distro = distro_report() if args.distro else []
    if args.json:
        print(json.dumps(rows + distro, indent=2))
    else:
        for r in sorted(rows, key=lambda r: (r["status"] != "behind", r["status"] != "unknown", r["pin"])):
            latest = f" -> {r['latest']}" if r.get("latest") and r["status"] == "behind" else ""
            extra = (
                f"  ({r['error']})"
                if r.get("error")
                else f"  [{r['source']}]"
                if r["status"] in ("manual", "held")
                else ""
            )
            print(f"{r['status']:8} {r['pin']} {r['current']}{latest}  {r['where']}{extra}")
        for r in sorted(distro, key=lambda r: (r["status"] != "lags", r["pin"])):
            latest = f" (upstream {r['latest']})" if r.get("latest") else ""
            extra = f"  ({r['error']})" if r.get("error") else ""
            print(f"{r['status']:8} {r['pin']} {r['current']}{latest}  {r['where']}{extra}")
    bad = [r for r in rows if r["status"] in ("behind", "unknown")]
    return 1 if args.check and bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
