"""The Ubuntu kernel flavour a host boots, from its installed packages.

ansible_facts.packages | kernel_flavour(ansible_facts.kernel)  -> "generic-hwe-24.04"

Ubuntu builds each per-kernel package (linux-tools-, linux-headers-,
linux-modules-nvidia-...-) for every kernel, and a flavour metapackage of the same
name depends on the newest kernel's (linux-tools-generic-hwe-24.04). The flavour is
named by the installed linux-image-<flavour> metapackage that starts with the running
kernel's flavour (6.8.0-149-generic: generic); with several (generic and
generic-hwe-24.04), the newest, whose kernel boots by default. With none, the running
kernel's own flavour.

[paths of /boot/vmlinuz-*] | kernel_default  -> "6.8.0-151-generic"

The kernel a host boots by default: the newest of those installed, which GRUB's
configuration lists first (/etc/grub.d/10_linux sorts them with version_sort -r)
unless GRUB_TOP_LEVEL names another; a rescue image is never the default. A host
running another after a reboot came up on an older one (a fallback, or a kernel
chosen by GRUB_DEFAULT or GRUB_TOP_LEVEL). A Warewulf node image boots its newest too
(internal/pkg/kernel, Default): of /boot/vmlinuz-<release>, /boot/Image-<release> and
/lib/modules/<release>/vmlinuz(.gz), never a -rescue or +debug kernel.

[lines of `dkms status -m <module>`] | dkms_missing("nvidia", kernel)  -> "620.70.10"

The newest version DKMS holds of the module when it is not installed for the kernel
(what `dkms install <module>/<version> -k <kernel>` builds and installs), "" when it is
or DKMS holds none. dkms 3 prints "<module>/<version>, <kernel>, <arch>: <state>" per
kernel and "<module>/<version>: added" for one built for none.
"""

import re

RELEASE = re.compile(r"\d+\.\d+\.\d+-\d+-(?P<flavour>[a-z][a-z0-9.-]*)")  # whole: fullmatch
META = re.compile(r"linux-image-(?P<name>[a-z][a-z0-9.-]*)")


def _version(version):
    return tuple(int(n) for n in re.findall(r"\d+", str(version)))


def kernel_flavour(packages, kernel):
    match = RELEASE.fullmatch(str(kernel))
    if not match:
        raise ValueError(f"{kernel!r} is not an Ubuntu kernel release (<x.y.z>-<abi>-<flavour>)")
    running = match.group("flavour")
    metas = {}
    for name, installed in (packages or {}).items():
        meta = META.fullmatch(name)
        if meta and meta.group("name") != "unsigned" and not meta.group("name").startswith("unsigned-"):
            flavour = meta.group("name")
            if flavour == running or flavour.startswith(running + "-"):
                metas[flavour] = max(_version(p.get("version", "")) for p in installed or [{}])
    return max(metas, key=lambda f: (metas[f], f)) if metas else running


def kernel_release(path):
    """The release a kernel image's path names (/boot/vmlinuz-<release>,
    /boot/Image-<release>, /lib/modules/<release>/vmlinuz[.gz]), or None."""
    parts = str(path).split("/")
    name = parts[-1]
    if name.startswith(("vmlinuz-", "Image-")):
        return name.split("-", 1)[1]
    if name in ("vmlinuz", "vmlinuz.gz") and len(parts) >= 3 and parts[-3] == "modules":
        return parts[-2]
    return None


def kernel_default(paths):
    releases = {
        release
        for release in map(kernel_release, paths or [])
        if release and "rescue" not in release and "+debug" not in release
    }
    if not releases:
        raise ValueError(
            "no kernel image (/boot/vmlinuz-<release>, /lib/modules/<release>/vmlinuz) among the paths given"
        )
    return max(releases, key=lambda r: (_version(r), r))


def dkms_missing(lines, module, kernel):
    versions, installed = set(), set()
    for line in lines or []:
        head, _, state = str(line).rpartition(": ")
        name, _, version = head.split(",")[0].partition("/")
        if name != module or not version:
            continue
        versions.add(version)
        fields = [f.strip() for f in head.split(",")]
        if state.strip() == "installed" and len(fields) >= 2 and fields[1] == kernel:
            installed.add(version)
    if not versions:
        return ""
    newest = max(versions, key=lambda v: (_version(v), v))
    return "" if newest in installed else newest


class FilterModule:
    def filters(self):
        return {
            "kernel_flavour": kernel_flavour,
            "kernel_default": kernel_default,
            "kernel_release": kernel_release,
            "dkms_missing": dkms_missing,
        }
