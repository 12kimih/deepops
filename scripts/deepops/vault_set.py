#!/usr/bin/env python3
"""Vault a value typed twice, never shown: the line to put in config/.

A value typed blind once may hold a typo nobody sees until the day it is needed. This
asks for it twice and writes nothing unless both are the same. vault_show.py shows it
again once it is in the config.

Usage (from the deepops directory):
  uv run scripts/deepops/vault_set.py slack_app_token            # prints NAME: !vault ...
  uv run scripts/deepops/vault_set.py break_glass_password --recovery -o ~/vault-recovery.txt
"""

import getpass
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cli  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# The recovery password (roles/people_defaults break_glass_password), which the BMCs take
# too: at most 20 characters there, and none ipmitool reads as its own (roles/bmc).
RECOVERY = re.compile(r"""[^\s"#~']{8,20}""", re.ASCII)


def ask(name, recovery=False, read=getpass.getpass):
    """The value for NAME, typed twice alike; exits otherwise."""
    value = read(f"{name}: ")
    if not value:
        sys.exit("nothing typed; nothing written")
    if recovery and not (value.isascii() and value.isprintable() and RECOVERY.fullmatch(value)):
        sys.exit("8 to 20 letters, digits or signs, no spaces, none of \" # ~ '; nothing written")
    if read(f"{name}, again: ") != value:
        sys.exit("the two differ; nothing written")
    return value


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("name")
    parser.add_argument("--recovery", action="store_true", help="hold it to the recovery password's rules")
    parser.add_argument("-o", "--output", type=Path, help="a file to write it to, instead of the terminal")
    args = parser.parse_args(argv)
    value = ask(args.name, args.recovery)
    vault = shutil.which("ansible-vault", path=str(Path(sys.executable).parent)) or "ansible-vault"
    done = subprocess.run([vault, "encrypt_string", "--stdin-name", args.name], input=value.encode(), cwd=ROOT,
                          capture_output=True)  # fmt: skip
    if done.returncode != 0:
        sys.exit(done.stderr.decode(errors="replace").strip())
    text = done.stdout.decode().rstrip("\n") + "\n"
    if args.output:
        args.output.write_text(text)
        print(f"typed twice alike; vaulted in {args.output}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main(sys.argv[1:])
