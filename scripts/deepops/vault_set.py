#!/usr/bin/env python3
"""Vault a value typed twice, never shown: the line to put in config/.

A value typed blind once may hold a typo nobody sees until the day it is needed. This
asks for it twice and writes nothing unless both are the same. vault_show.py shows it
again once it is in the config. A value that already exists (a running service's own
secret, which deepops takes over) comes in on standard input instead, from its file
through a pipe: one line, taken once, never on the terminal.

Usage (from the deepops directory):
  uv run scripts/deepops/vault_set.py slack_app_token            # prints NAME: !vault ...
  uv run scripts/deepops/vault_set.py break_glass_password --recovery -o ~/vault-recovery.txt
  uv run scripts/deepops/vault_set.py slack_manager_token \
    --into config/group_vars/all.yml --into ../other-cluster/config/group_vars/all.yml
--into adds the line to each FILE, vaulted with the password of the config FILE is in
(the nearest directory above it holding .vault-pass): a value several clusters share
(the Slack manager app's token, in one workspace) is typed once for all of them.
  sudo sed -n 's/^StoragePass=//p' /etc/slurm/slurmdbd.conf \
    | uv run scripts/deepops/vault_set.py slurm_db_password --stdin
"""

import getpass
import os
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


def held(value, recovery=False):
    """VALUE, held to the recovery password's rules when RECOVERY; exits otherwise."""
    if recovery and not (value.isascii() and value.isprintable() and RECOVERY.fullmatch(value)):
        sys.exit("8 to 20 letters, digits or signs, no spaces, none of \" # ~ '; nothing written")
    return value


def ask(name, recovery=False, read=getpass.getpass):
    """The value for NAME, typed twice alike; exits otherwise."""
    value = read(f"{name}: ")
    if not value:
        sys.exit("nothing typed; nothing written")
    held(value, recovery)
    if read(f"{name}, again: ") != value:
        sys.exit("the two differ; nothing written")
    return value


def piped(name, stream=sys.stdin):
    """The value on STREAM: one line, its newline dropped; exits on none, or more."""
    if stream.isatty():
        sys.exit("--stdin reads a pipe, not the terminal: type it without --stdin")
    lines = stream.read().splitlines()
    if len(lines) != 1 or not lines[0]:
        sys.exit(f"{name}: standard input holds {len(lines)} lines, not one value; nothing written")
    return lines[0]


def vault_pass(path):
    """The .vault-pass of the config PATH is in: the nearest directory above it holding one."""
    for d in Path(path).resolve().parents:
        if (d / ".vault-pass").is_file():
            return d / ".vault-pass"
    sys.exit(f"{path}: no .vault-pass in any directory above it, so no config it belongs to; nothing written")


def sets(path, name):
    """Whether the YAML file at PATH already sets NAME at its top level."""
    text = path.read_text() if path.exists() else ""
    return re.search(rf"^{re.escape(name)}\s*:", text, re.M) is not None


def _ansible_vault(args, value, password_file=None):
    """What ansible-vault ARGS makes of VALUE (bytes) on its standard input."""
    vault = shutil.which("ansible-vault", path=str(Path(sys.executable).parent)) or "ansible-vault"
    # in place of ansible.cfg's file, not beside it (two would be two vault IDs)
    env = dict(os.environ, ANSIBLE_VAULT_PASSWORD_FILE=str(password_file)) if password_file else None
    done = subprocess.run([vault, *args], input=value, cwd=ROOT, env=env, capture_output=True)
    if done.returncode != 0:
        sys.exit(done.stderr.decode(errors="replace").strip())
    return done.stdout


def encrypt(name, value, password_file=None):
    """NAME: !vault ... for VALUE, with PASSWORD_FILE or this checkout's own (ansible.cfg)."""
    text = _ansible_vault(["encrypt_string", "--stdin-name", name], value.encode(), password_file)
    return text.decode().rstrip("\n") + "\n"


def vault(content, password_file=None):
    """A whole file's CONTENT (bytes) vaulted, with PASSWORD_FILE as encrypt() takes it."""
    return _ansible_vault(["encrypt", "--output", "-"], content, password_file).rstrip(b"\n") + b"\n"


def main(argv):
    parser = cli.parser(__doc__)
    parser.add_argument("name")
    parser.add_argument("--recovery", action="store_true", help="hold it to the recovery password's rules")
    parser.add_argument("-o", "--output", type=Path, help="a file to write it to, instead of the terminal")
    parser.add_argument(
        "--stdin", action="store_true", help="read the value from a pipe (one line), not typed"
    )
    parser.add_argument(
        "--into", type=Path, action="append", default=[], metavar="FILE",
        help="add it to FILE, vaulted for the config FILE is in; may be given again",
    )  # fmt: skip
    args = parser.parse_args(argv)
    if args.into and args.output:
        sys.exit("--into or -o, not both")
    # Every file is checked before anything is asked or written: all of them or none.
    places = [(path, vault_pass(path)) for path in args.into]
    for path, _ in places:
        if sets(path, args.name):
            sys.exit(f"{path} sets {args.name} already: remove it there first; nothing written")
    value = held(piped(args.name), args.recovery) if args.stdin else ask(args.name, args.recovery)
    if places:
        texts = [(path, encrypt(args.name, value, password)) for path, password in places]
        for path, text in texts:
            before = path.read_text() if path.exists() else ""
            path.write_text(before + ("\n" if before and not before.endswith("\n") else "") + text)
            print(f"{'read' if args.stdin else 'typed twice alike'}; vaulted in {path}")
        return
    text = encrypt(args.name, value)
    if args.output:
        args.output.write_text(text)
        print(f"{'read' if args.stdin else 'typed twice alike'}; vaulted in {args.output}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main(sys.argv[1:])
