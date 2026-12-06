#!/usr/bin/env python3
"""Refresh the CUDA toolkit catalog: the newest patch of every CUDA minor release, with
its runfile and NVIDIA's checksum, written into roles/cuda_toolkit_defaults/defaults.

The catalog is data the role installs from (cuda_toolkit_oldest picks how far back a
site goes; the driver branch caps the newest). It is checked in, so a deploy is pinned
and verified; this script only regenerates it from NVIDIA's own listings:

  versions   https://developer.download.nvidia.com/compute/cuda/redist/ (redistrib_X.Y.Z.json)
  runfiles   <base>/<X.Y.Z>/docs/sidebar/md5sum.txt (NVIDIA's only checksum for them)
  compat     the CUDA repository's package index (COMPAT_REPO/Packages.gz): the newest
             cuda-compat-<X>-<Y> of each minor (NVIDIA's forward compatibility libraries,
             a newer toolkit's user-mode driver for an older kernel driver) with its sha256
             and the driver version it carries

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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = ROOT / "roles" / "cuda_toolkit_defaults" / "defaults" / "main.yml"
BASE = "https://developer.download.nvidia.com/compute/cuda"
# One repository directory for the compat packages: they hold the same libraries for every
# distribution (roles/nvidia_cuda_toolkit unpacks them; it never installs them).
COMPAT_REPO = f"{BASE}/repos/ubuntu2404/x86_64"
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


def render(entries, compat=None):
    lines = [BEGIN, "cuda_releases:"]
    for version, runfile, md5 in entries:
        v = ".".join(map(str, version))
        extra = ""
        if (compat or {}).get(version[:2]):
            name, sha, driver = compat[version[:2]]
            extra = f', compat_deb: "{name}", compat_checksum: "sha256:{sha}", compat_driver: "{driver}"'
        lines.append(f'  - {{version: "{v}", runfile: "{runfile}", checksum: "md5:{md5}"{extra}}}')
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
    block = render(entries, compat_in(fetch(f"{COMPAT_REPO}/Packages.gz")))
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
