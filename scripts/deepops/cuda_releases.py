#!/usr/bin/env python3
"""Refresh the CUDA toolkit catalog: the newest patch of every CUDA minor release, with
its runfile and NVIDIA's checksum, written into roles/cuda_toolkit_defaults/defaults.

The catalog is data the role installs from (cuda_toolkit_oldest picks how far back a
site goes; the driver branch caps the newest). It is checked in, so a deploy is pinned
and verified; this script only regenerates it from NVIDIA's own listings:

  versions   https://developer.download.nvidia.com/compute/cuda/redist/ (redistrib_X.Y.Z.json)
  runfiles   <base>/<X.Y.Z>/docs/sidebar/md5sum.txt (NVIDIA's only checksum for them)
  compat     each CUDA repository's package index: the newest cuda-compat-<X>-<Y> of each
             minor (NVIDIA's forward compatibility libraries, a newer toolkit's user-mode
             driver for an older kernel driver) with its sha256 and the driver version it
             carries; the Debian family's from DEBIAN_REPO (Packages.gz), the RHEL
             family's from each RHEL release's own (rhel<N>, repodata's primary index)
  shipped    the repositories that ship the release's toolkit (cuda-toolkit-<X>-<Y> at its
             version; Ubuntu 26.04's starts at 13.3, RHEL 10's at 13.0), for every
             platform of the platforms table (roles/platforms): the role offers a toolkit
             only where NVIDIA ships it, but on Ubuntu 24.04 (cuda_toolkit_platforms)

The runfile name cannot be derived from the version: up to 13.3 it carries the bundled
driver version (cuda_13.3.1_610.43.02_linux.run), from 13.4 it does not.

Usage:
  cuda_releases.py           rewrite the generated block
  cuda_releases.py --check   exit 1 if NVIDIA lists a newer patch or minor than the block
"""

import gzip
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET  # noqa: S405 (NVIDIA's repository metadata over https)
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402
import platforms  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "roles" / "cuda_toolkit_defaults" / "defaults" / "main.yml"
BASE = "https://developer.download.nvidia.com/compute/cuda"
# The repositories' root (cuda_toolkit_repos_url in the role defaults): a repository is
# <REPOS>/<dir>/x86_64. The Debian family takes its compat packages from one directory:
# they hold the same libraries for every Ubuntu release (roles/nvidia_cuda_toolkit
# unpacks them; it never installs them).
REPOS = f"{BASE}/repos"
DEBIAN_REPO = "ubuntu2404"
REPO_NS = {"repo": "http://linux.duke.edu/metadata/repo", "c": "http://linux.duke.edu/metadata/common"}
OLDEST = (11, 0)  # the catalog reaches back this far; sites choose with cuda_toolkit_oldest
BEGIN = "# BEGIN GENERATED: cuda_releases (scripts/deepops/cuda_releases.py)"
END = "# END GENERATED: cuda_releases"
TIMEOUT = 60


def fetch(url):
    with urllib.request.urlopen(url, timeout=TIMEOUT) as reply:  # noqa: S310 (fixed https URLs)
        data = reply.read()
    return (gzip.decompress(data) if url.endswith(".gz") else data).decode()


def releases_in(index_html):
    """Every X.Y.Z the redist index lists, as tuples."""
    return {tuple(map(int, v)) for v in re.findall(r"redistrib_(\d+)\.(\d+)\.(\d+)\.json", index_html)}


def newest_per_minor(versions, oldest=OLDEST):
    """The highest patch of each minor at or after `oldest`, oldest minor first."""
    best = {}
    for v in versions:
        if v[:2] >= oldest and v > best.get(v[:2], (0, 0, -1)):
            best[v[:2]] = v
    return [best[m] for m in sorted(best)]


def runfile_in(md5sum_text, version):
    """(runfile, md5) of the x86_64 Linux runfile of `version` in an md5sum.txt."""
    name = re.escape(".".join(map(str, version)))
    for line in md5sum_text.splitlines():
        m = re.fullmatch(rf"([0-9a-f]{{32}})\s+(cuda_{name}(?:_[0-9.]+)?_linux\.run)", line.strip())
        if m:
            return m.group(2), m.group(1)
    raise LookupError(f"no x86_64 runfile for {name} in md5sum.txt")


def _deb_version(version):
    """Sortable form of a deb version: "620.70.10-1ubuntu1" -> ((620, 70, 10), (1,))."""
    upstream, _, revision = version.partition("-")
    return tuple(map(int, re.findall(r"\d+", upstream))), tuple(map(int, re.findall(r"\d+", revision)))


def compat_in(packages_text):
    """{(major, minor): (file name, sha256, driver version)}: the newest cuda-compat-X-Y
    package of each minor in a Packages index."""
    best = {}
    for stanza in packages_text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line and line[0] != " ")
        m = re.fullmatch(r"cuda-compat-(\d+)-(\d+)", fields.get("Package", ""))
        if not m or "SHA256" not in fields:
            continue
        minor, version = (int(m.group(1)), int(m.group(2))), fields["Version"]
        if minor not in best or _deb_version(version) > _deb_version(best[minor][0]):
            best[minor] = (version, fields["Filename"].rsplit("/", 1)[-1], fields["SHA256"])
    return {k: (name, sha, version.partition("-")[0]) for k, (version, name, sha) in best.items()}


def toolkits_in(packages_text):
    """The (X, Y, Z) of every cuda-toolkit-X-Y a Packages index lists."""
    found = re.findall(r"^Package: cuda-toolkit-\d+-\d+\n(?:.+\n)*?Version: ([\d.]+)", packages_text, re.M)
    return {tuple(map(int, version.split("."))) for version in found}


def ubuntu_dirs(table):
    """The repository directory (ubuntu<YYMM>) of every Ubuntu release in the platforms
    table, oldest first."""
    entries = [e["facts"] for e in table.values() if e["facts"].get("distribution") == "Ubuntu"]
    return [f"ubuntu{v.replace('.', '')}" for v in sorted(f["distribution_version"] for f in entries)]


def rhel_dirs(table):
    """The RHEL repository directory (rhel<N>) of every Enterprise Linux major in the
    platforms table (deepops_platforms), oldest first."""
    majors = {e["facts"].get("distribution_major_version") for e in table.values()} - {None}
    return [f"rhel{m}" for m in sorted(majors, key=int)]


def primary_href(repomd_xml):
    """Where a repository's repomd.xml puts its primary index."""
    for data in ET.fromstring(repomd_xml).findall("repo:data", REPO_NS):  # noqa: S314
        if data.get("type") == "primary":
            return data.find("repo:location", REPO_NS).get("href")
    raise LookupError("repomd.xml names no primary index")


def _rpm_version(version):
    """Sortable form of an rpm version-release: "620.70.10-1.el9" -> ((620, 70, 10), (1, 9))."""
    upstream, _, release = version.partition("-")
    return tuple(map(int, re.findall(r"\d+", upstream))), tuple(map(int, re.findall(r"\d+", release)))


def rhel_in(primary_xml):
    """(toolkits, compat) of a RHEL repository's primary index: the (X, Y, Z) of every
    cuda-toolkit-X-Y it ships, and compat_in's mapping of its cuda-compat-X-Y packages."""
    toolkits, best = set(), {}
    for package in ET.fromstring(primary_xml).findall("c:package", REPO_NS):  # noqa: S314
        name, v = package.find("c:name", REPO_NS).text, package.find("c:version", REPO_NS)
        if re.fullmatch(r"cuda-toolkit-\d+-\d+", name):
            toolkits.add(tuple(map(int, v.get("ver").split("."))))
            continue
        m = re.fullmatch(r"cuda-compat-(\d+)-(\d+)", name)
        checksum = package.find("c:checksum", REPO_NS)
        if not m or checksum is None or checksum.get("type") != "sha256":
            continue
        minor, version = (int(m.group(1)), int(m.group(2))), f"{v.get('ver')}-{v.get('rel')}"
        if minor not in best or _rpm_version(version) > _rpm_version(best[minor][0]):
            name = package.find("c:location", REPO_NS).get("href").rsplit("/", 1)[-1]
            best[minor] = (version, name, checksum.text)
    return toolkits, {k: (name, sha, version.partition("-")[0]) for k, (version, name, sha) in best.items()}


def render(entries, compat=None, shipped=None):
    """The generated block: ENTRIES [(version, runfile, md5)]; COMPAT {repository
    directory: compat_in's mapping}; SHIPPED {repository directory: the versions whose
    toolkit it ships}."""
    lines = [BEGIN, "cuda_releases:"]
    for version, runfile, md5 in entries:
        lines += [
            f'  - version: "{".".join(map(str, version))}"',
            f'    runfile: "{runfile}"',
            f'    checksum: "md5:{md5}"',
            f"    shipped: [{', '.join(d for d, versions in (shipped or {}).items() if version in versions)}]",
        ]
        packages = [(d, found[version[:2]]) for d, found in (compat or {}).items() if version[:2] in found]
        if packages:
            lines.append("    compat:")
        for directory, (name, sha, driver) in packages:
            lines.append(
                f'      {directory}: {{package: "{name}", checksum: "sha256:{sha}", driver: "{driver}"}}'
            )
    return "\n".join(lines + [END])


def replace_block(text, block):
    start, end = text.index(BEGIN), text.index(END) + len(END)
    return text[:start] + block + text[end:]


def current_block(text):
    return text[text.index(BEGIN) : text.index(END) + len(END)]


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("--check", action="store_true", help="exit 1 if NVIDIA lists newer releases")
    args = parser.parse_args(argv)
    versions = newest_per_minor(releases_in(fetch(f"{BASE}/redist/")))
    entries = []
    for v in versions:
        runfile, md5 = runfile_in(fetch(f"{BASE}/{'.'.join(map(str, v))}/docs/sidebar/md5sum.txt"), v)
        entries.append((v, runfile, md5))
    text = DEFAULTS.read_text()
    indexes = {d: fetch(f"{REPOS}/{d}/x86_64/Packages.gz") for d in ubuntu_dirs(platforms.table())}
    compat = {DEBIAN_REPO: compat_in(indexes[DEBIAN_REPO])}
    shipped = {directory: toolkits_in(index) for directory, index in indexes.items()}
    for directory in rhel_dirs(platforms.table()):
        repo = f"{REPOS}/{directory}/x86_64"
        shipped[directory], compat[directory] = rhel_in(
            fetch(f"{repo}/{primary_href(fetch(f'{repo}/repodata/repomd.xml'))}")
        )
    block = render(entries, compat, shipped)
    if args.check:
        if current_block(text) != block:
            print(
                f"{DEFAULTS.relative_to(ROOT)}: NVIDIA lists newer CUDA releases; run {Path(__file__).name}"
            )
            return 1
        return 0
    DEFAULTS.write_text(replace_block(text, block))
    print(
        f"{len(entries)} CUDA minor releases, {versions[0][0]}.{versions[0][1]} to {versions[-1][0]}.{versions[-1][1]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
