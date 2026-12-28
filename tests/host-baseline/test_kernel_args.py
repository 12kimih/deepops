"""A kernel argument a role sets is the one the kernel gets (roles/host_baseline
kernel_args_debian.yml).

GRUB puts GRUB_CMDLINE_LINUX_DEFAULT after GRUB_CMDLINE_LINUX, and the kernel takes the last
of a name. Ubuntu's installer, run over a serial line, leaves its console= arguments in the
former: a node installed so sent its boot messages to the screen, not to the line the role
names (2026-12-28).
"""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
from ansible_yaml import load, render  # noqa: E402


def arguments(defaults, wanted):
    """What GRUB gives a kernel with DEFAULTS in /etc/default/grub and the drop-in of WANTED."""
    write = next(
        t
        for t in load("roles/host_baseline/tasks/kernel_args_debian.yml")
        if t["name"] == "Write the boot loader settings"
    )
    dropin = render(
        write["copy"]["content"],
        {
            "host_baseline_kernel_args_requester": "r",
            "host_baseline_kernel_args_owner": "o",
            "host_baseline_kernel_args": wanted,
            "host_baseline_kernel_args_grub": {},
        },
    )
    said = subprocess.run(
        ["sh", "-e", "-c", f'{defaults}\n{dropin}\necho "$GRUB_CMDLINE_LINUX|$GRUB_CMDLINE_LINUX_DEFAULT"'],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return [x.split() for x in said.stdout.strip().split("|")]


class Last(unittest.TestCase):
    CONSOLE = ("console=tty0", "console=ttyS1,115200n8")

    def test_the_installers_arguments_of_the_same_name_go(self):
        for left, kept in (
            ("console=ttyS1,115200n8 console=tty0", []),
            ("quiet console=ttyS1,115200n8 console=tty0 splash", ["quiet", "splash"]),
            ("quiet splash", ["quiet", "splash"]),
            ("", []),
            ("netconsole=x consoleblank=0", ["netconsole=x", "consoleblank=0"]),
        ):
            with self.subTest(left=left):
                got = arguments(f'GRUB_CMDLINE_LINUX="ro"\nGRUB_CMDLINE_LINUX_DEFAULT="{left}"', self.CONSOLE)
                self.assertEqual(got, [["ro", *self.CONSOLE], kept])

    def test_a_dot_in_a_name_is_a_dot_and_a_bare_word_counts(self):
        got = arguments(
            'GRUB_CMDLINE_LINUX_DEFAULT="nvme_coreXa=1 nvme_core.a=5 nosmt mitigations=off"',
            ["nvme_core.a=0", "nosmt"],
        )
        self.assertEqual(got, [["nvme_core.a=0", "nosmt"], ["nvme_coreXa=1", "mitigations=off"]])


if __name__ == "__main__":
    unittest.main()
