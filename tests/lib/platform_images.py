"""The platforms deepops deploys to (roles/platforms), for a container test that runs on
each: the image its scenarios run in, with the packages the test needs.

    class Kernel:                       # no TestCase itself; PLATFORM is the table's key
        PLATFORM = ""
        def setUpClass(cls): ... platform_images.dockerfile(cls.PLATFORM, {"Debian": [...], "RedHat": [...]})
    platform_images.each(globals(), Kernel)             # Kernel_ubuntu_24_04, ...
    platform_images.each(globals(), Kernel, "Debian")   # one family's alone
"""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PLATFORMS = yaml.safe_load((ROOT / "roles/platforms/vars/main.yml").read_text())["deepops_platforms"]


def family(platform):
    """ansible_facts.os_family of the platform."""
    return "Debian" if PLATFORMS[platform]["facts"]["distribution"] == "Ubuntu" else "RedHat"


def dockerfile(platform, packages):
    """The first lines of a Dockerfile: PLATFORM's image with PACKAGES (by family)."""
    names = " ".join(packages[family(platform)])
    install = {
        "Debian": "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "
        f"--no-install-recommends {names} >/dev/null && rm -rf /var/lib/apt/lists/*",
        "RedHat": f"dnf -y -q install {names} >/dev/null && dnf -q clean all",
    }[family(platform)]
    return f"FROM {PLATFORMS[platform]['image']}\nRUN {install}\n"


def each(namespace, tests, only=None):
    """A TestCase of TESTS (a class) for each platform, of family ONLY when given, in
    NAMESPACE (the test module's globals())."""
    for platform in PLATFORMS:
        if only in (None, family(platform)):
            name = f"{tests.__name__}_{platform.replace('-', '_').replace('.', '_')}"
            namespace[name] = type(
                name, (tests, unittest.TestCase), {"PLATFORM": platform, "__module__": tests.__module__}
            )
