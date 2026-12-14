#!/usr/bin/env python3
"""Check that `module` works in every way each given shell starts, as a user meets it:
an unprivileged account (nobody) with a clean environment. A shell not installed is
skipped. Prints each case that fails and exits 1; roles/lmod runs it after installing.
A shell started without a login gets `module` from roles/login_shells' hook in the
system file it reads then; a shell that reads none on this OS family (--user-rc-only:
the RHEL family's bash) gets it from the user's own rc file, so its starts without a
login are checked from a home made from the skeleton (/etc/skel), as useradd makes one.

  lmod-shell-check.py --version 9.5.1 --shells bash,zsh --user-rc-only bash
"""

import argparse
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile

# How each shell starts: (case, argv after the shell). A zsh exports no function, so an
# sh script started from one has no `module` (Lmod's "Bash Shell Scripts"): not a case. "ssh" is a command run over ssh:
# stdin a socket and SSH_CLIENT set, which is how bash recognizes it. The starts without
# a login, which read the system file roles/login_shells hooks (or the user's own).
CASES = {
    "bash": [
        ("login", ["-l", "-c"]),
        ("interactive", ["-i", "-c"]),
        ("ssh command", ["-c"]),
        ("script started from a login", ["-l", "-c", "bash -c {cmd}"]),
        # bash as sh reads no BASH_ENV: the function Lmod's bash init exports defines it.
        ("sh script started from a login", ["-l", "-c", "sh -c {cmd}"]),
    ],
    "zsh": [
        ("login", ["-l", "-c"]),
        ("interactive", ["-i", "-c"]),
        ("not interactive", ["-c"]),
        ("bash script started from a login", ["-l", "-c", "bash -c {cmd}"]),
    ],
}
WITHOUT_LOGIN = {"interactive", "ssh command", "not interactive"}
SKELETON = "/etc/skel"
BINARIES = {"bash": "/bin/bash", "zsh": "/bin/zsh"}
COMMAND = "module --version"


def skeleton_home(user: pwd.struct_passwd) -> str:
    """A new home for USER as useradd makes one: the skeleton's files, the user's own."""
    home = tempfile.mkdtemp(prefix="lmod-shell-check.")
    shutil.copytree(SKELETON, home, dirs_exist_ok=True, symlinks=True)
    for directory, dirs, files in os.walk(home):
        for name in [directory] + [os.path.join(directory, n) for n in dirs + files]:
            os.lchown(name, user.pw_uid, user.pw_gid)
    return home


def run(
    shell: str, case: str, args: list[str], user: pwd.struct_passwd, home: str
) -> subprocess.CompletedProcess:
    if "{cmd}" in args[-1]:
        argv = [BINARIES[shell], *args[:-1], args[-1].format(cmd=f"'{COMMAND}'")]
    else:
        argv = [BINARIES[shell], *args, COMMAND]
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "USER": user.pw_name,
        "LOGNAME": user.pw_name,
        "TERM": "dumb",
        "LMOD_REDIRECT": "no",
    }
    if case == "ssh command":
        env |= {"SSH_CLIENT": "192.0.2.1 50000 22", "SHLVL": "0"}
    stdin, theirs = socket.socketpair() if case == "ssh command" else (subprocess.DEVNULL, None)

    def drop() -> None:
        os.setgid(user.pw_gid)
        os.setgroups([])
        os.setuid(user.pw_uid)

    try:
        return subprocess.run(
            argv,
            stdin=stdin,
            env=env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            preexec_fn=drop,
            cwd="/",
        )
    finally:
        if theirs is not None:
            stdin.close()
            theirs.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--shells", required=True)
    parser.add_argument("--user-rc-only", default="", help="shells that read no system file without a login")
    parser.add_argument("--user", default="nobody")
    opts = parser.parse_args()
    user = pwd.getpwnam(opts.user)
    user_rc_only = set(filter(None, opts.user_rc_only.split(",")))
    home = skeleton_home(user) if user_rc_only else None
    failed = []
    try:
        for shell in filter(None, opts.shells.split(",")):
            if not os.path.exists(BINARIES[shell]):
                continue
            for case, args in CASES[shell]:
                own = shell in user_rc_only and case in WITHOUT_LOGIN
                out = run(shell, case, args, user, home if own else user.pw_dir)
                text = out.stdout + out.stderr
                if f"Version {opts.version}" not in text:
                    where = " (a home from the skeleton)" if own else ""
                    failed.append(
                        f"{shell} ({case}{where}): {text.strip()[-300:] or f'exit {out.returncode}'}"
                    )
    finally:
        if home:
            shutil.rmtree(home, ignore_errors=True)
    if failed:
        print(
            f"Lmod {opts.version} is missing in (a shell without a login: is roles/login_shells deployed?):"
        )
        print("\n".join(f"  {f}" for f in failed))
        return 1
    print(f"Lmod {opts.version} in every start of: {opts.shells}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
