"""Which CUDA toolkits a cluster offers as modules, and the host compiler each one uses.

    {{ cuda_releases | cuda_toolkits_offered(oldest, driver_release, driver_branch,
                                             compat_branches, platform, gpus, old_gpus,
                                             old_last_major) }}
        -> the catalog entries offered, each with newer_than_driver, compat_package,
           compat and skips_old_gpus

Every catalog minor from OLDEST through the driver's CUDA major that NVIDIA ships for the
platform is offered: people need the version their framework was built with. PLATFORM
(cuda_toolkit_platform, roles/cuda_toolkit_defaults) names the NVIDIA repository whose
availability bounds it (shipped_in: a catalog entry's `shipped`; empty for none) and the
one its compat packages come from (compat_repo). The driver's CUDA release
(nvidia_driver_cuda_release, roles/nvidia_versions) splits them. Up to it, a toolkit is
fully supported. Past it, the toolkit runs on the driver only by NVIDIA's minor version
compatibility: code built for the GPU's architecture runs, PTX the driver would compile
does not ("Applications that compile device code to PTX will not work on older
drivers", https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html),
and nvcc's default output carries PTX for every GPU newer than its default target. Such a
toolkit is marked newer_than_driver. Where NVIDIA's forward compatibility package of its
release supports the driver's branch, its module puts that package's libraries (a newer
user-mode driver over the older kernel driver) first, and its programs run, PTX included,
while the module is loaded (compat). A later major is not offered.

GPUS are the device IDs of the GPUs the toolkits serve, OLD_GPUS those of them older
than Turing, OLD_LAST_MAJOR the last CUDA major that builds for those: CUDA 13.0 removed
"offline compilation and library support" for Maxwell, Pascal and Volta (its release
notes, Deprecated Architectures). Where every GPU is older, no later major is offered:
nothing it builds runs. Where some are, a later major is offered and marked
skips_old_gpus, and is never the default.

    {{ offered | cuda_default_toolkit(policy) }} -> "13.0": the default module

    {{ offered | cuda_host_compilers(gcc_table, default_major, available) }}
        -> the same entries, each with gcc (a major, or None), gcc_package (empty for
           the default g++), ccbin (the compiler's absolute path) and no_compiler (why
           there is none, else empty)

nvcc refuses a GCC newer than its release supports (crt/host_config.h, "#error --
unsupported GNU version!"). GCC_TABLE gives the newest GCC major each CUDA minor accepts,
DEFAULT_MAJOR the major of the distribution's default g++, AVAILABLE the majors of the
versioned g++-N packages the distribution carries. A toolkit that accepts the default
compiler uses it; one that does not gets the newest g++-N it accepts; one with neither
has no compiler and is not offered. Each module names its compiler by absolute path
(GXX_DIR): a g++ found on PATH is whatever a module loaded last put there (a GCC module
of the site's, OpenHPC's gnu12 or newer), which an older nvcc refuses.
"""

import os
import re


def _minor(version):
    return tuple(int(p) for p in str(version).split(".")[:2])


def _text(minor):
    return f"{minor[0]}.{minor[1]}"


def cuda_minor(version):
    """ "12.4.1" -> "12.4"."""
    return _text(_minor(version))


def cuda_shipped(release, platform=None):
    """Whether NVIDIA ships RELEASE (a catalog entry) for PLATFORM (its shipped_in
    repository among the entry's `shipped`; every release where it names none)."""
    repo = (platform or {}).get("shipped_in", "")
    return not repo or repo in (release.get("shipped") or [])


def cuda_toolkits_offered(
    releases,
    oldest,
    driver_release,
    driver_branch="",
    compat_branches=None,
    platform=None,
    gpus=None,
    old_gpus=None,
    old_last_major=None,
):
    """The catalog entries offered, each with newer_than_driver, compat_package (the
    platform's forward compatibility package of its release, {} for none: its `compat`
    in the catalog under PLATFORM's compat_repo), for a newer one compat: whether that
    package supports the driver's branch (COMPAT_BRANCHES, NVIDIA's matrix), and
    skips_old_gpus: whether it builds for none of OLD_GPUS (see the module's text)."""
    driver = _minor(driver_release)
    old = len(old_gpus or []) if old_last_major not in (None, "") else 0
    only_old = old > 0 and old == len(gpus or [])
    supported = {_minor(k): {int(b) for b in v} for k, v in (compat_branches or {}).items()}
    repo = (platform or {}).get("compat_repo", "")
    out = []
    for r in releases or []:
        minor = _minor(r["version"])
        if minor < _minor(oldest) or minor[0] > driver[0] or not cuda_shipped(r, platform):
            continue
        skips_old = old > 0 and minor[0] > int(old_last_major)
        if skips_old and only_old:
            continue
        newer = minor > driver
        package = (r.get("compat") or {}).get(repo) or {}
        compat = bool(
            newer
            and package
            and str(driver_branch).isdigit()
            and int(driver_branch) in supported.get(minor, set())
        )
        out.append(
            dict(r, newer_than_driver=newer, compat_package=package, compat=compat, skips_old_gpus=skips_old)
        )
    return out


def cuda_default_toolkit(offered, policy="driver"):
    """The default minor: with policy driver the newest the driver itself supports (a
    program built with it runs without the module); with newest the newest that runs,
    a newer one through its forward compatibility libraries. Either way one that runs on
    every GPU served (never one marked skips_old_gpus)."""
    if policy not in ("driver", "newest"):
        from ansible.errors import AnsibleFilterError

        raise AnsibleFilterError(f"cuda_toolkit_default_from must be driver or newest, not {policy}")
    fits = [
        _minor(e["version"])
        for e in offered or []
        if not e.get("skips_old_gpus")
        and (not e.get("newer_than_driver") or (policy == "newest" and e.get("compat")))
    ]
    return _text(max(fits)) if fits else ""


# Where the distribution's g++ and its versioned g++-N live, on every supported platform.
GXX_DIR = "/usr/bin"


def cuda_host_compilers(offered, gcc_table, default_major, available):
    table = {_minor(k): int(v) for k, v in (gcc_table or {}).items()}
    default = int(default_major) if str(default_major or "").strip() else None
    versioned = sorted({int(n) for n in available or []})
    out = []
    for entry in offered or []:
        minor = _minor(entry["version"])
        newest = table.get(minor)
        choice = {"gcc": None, "gcc_package": "", "ccbin": "", "no_compiler": ""}
        if newest is None:
            choice["no_compiler"] = f"CUDA {_text(minor)} has no row in cuda_toolkit_host_gcc"
        elif default is not None and default <= newest:
            choice.update(gcc=default, ccbin=f"{GXX_DIR}/g++")
        else:
            fits = [n for n in versioned if n <= newest]
            if fits:
                name = f"g++-{fits[-1]}"
                choice.update(gcc=fits[-1], gcc_package=name, ccbin=f"{GXX_DIR}/{name}")
            else:
                carried = ", ".join(f"g++-{n}" for n in versioned) or "none"
                choice["no_compiler"] = (
                    f"CUDA {_text(minor)} accepts GCC up to {newest}; the default g++ is "
                    f"{default if default is not None else 'unknown'}, versioned ones carried: {carried}"
                )
        out.append(dict(entry, **choice))
    return out


def cuda_gcc_major(text, package="g++"):
    """The GCC major of PACKAGE's version, from `apt-cache show` (the stanza of PACKAGE
    itself) or a bare version (dnf): "4:13.2.0-7ubuntu1" -> 13 (Debian's g++ metapackage
    carries an epoch); "" when there is none."""
    text = str(text or "")
    version = text.strip()
    if "Package:" in text:
        version = ""
        for stanza in text.split("\n\n"):
            fields = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line)
            if fields.get("Package") == package:
                version = fields.get("Version", "")
                break
    head = version.split(":", 1)[-1].split(".", 1)[0]
    return int(head) if head.isdigit() else ""


_VERSIONED = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?(?:\.lua)?$")


def cuda_replaced_paths(entries, dirs, offered, oldest):
    """What a site's earlier CUDA trees lose (cuda_toolkit_replaces): of ENTRIES (paths
    found in DIRS), each named by a version (<minor>, <minor>.<patch>, either with .lua)
    whose minor is OFFERED (versions of the toolkits whose modules now serve it) or below
    OLDEST (no module serves it); then each of DIRS left with nothing. Any other entry
    stays, and keeps its directory."""
    served = {_minor(v) for v in offered or []}
    floor = _minor(oldest)
    gone = []
    for path in entries or []:
        match = _VERSIONED.match(os.path.basename(path))
        if match and ((int(match[1]), int(match[2])) in served or (int(match[1]), int(match[2])) < floor):
            gone.append(path)
    emptied = []
    for d in dirs or []:
        held = [p for p in entries or [] if os.path.dirname(p) == d.rstrip("/")]
        if held and all(p in gone for p in held):
            emptied.append(d)
    return gone + emptied


def cuda_tree_links(replaces, offered, root):
    """The links that keep a site's earlier paths (cuda_toolkit_replaces, each `tree`)
    answering: {path, src} per tree and minor of OFFERED, to its toolkit under ROOT."""
    return [
        {"path": f"{entry['tree'].rstrip('/')}/{cuda_minor(version)}", "src": f"{root.rstrip('/')}/{version}"}
        for entry in replaces or []
        for version in offered or []
    ]


class FilterModule:
    def filters(self):
        return {
            "cuda_minor": cuda_minor,
            "cuda_shipped": cuda_shipped,
            "cuda_toolkits_offered": cuda_toolkits_offered,
            "cuda_default_toolkit": cuda_default_toolkit,
            "cuda_host_compilers": cuda_host_compilers,
            "cuda_gcc_major": cuda_gcc_major,
            "cuda_replaced_paths": cuda_replaced_paths,
            "cuda_tree_links": cuda_tree_links,
        }
