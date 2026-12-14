"""The cluster's environment in a shell started without a login (roles/login_shells): the
hook each shell's rc file gets, rendered from the one list of the cluster's environment
files (roles/user_environment_defaults), run by bash and zsh. A shell without a login
reads each listed file once and no other; a login and `zsh -f` skip it; a shell started
from one that read them reads none again (a zsh only Lmod's init, for its function); and
none of the files prints a byte in a shell that is not interactive."""

import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "validation"))
import bounds  # noqa: E402
import host_guard  # noqa: E402
import in_tree  # noqa: E402

_filters = in_tree.load("plugins/filter/user_environment.py")
ENV_VARS = yaml.safe_load((ROOT / "roles/user_environment_defaults/vars/main.yml").read_text())
MARKER = ENV_VARS["user_environment_marker"]
SHELLS_VARS = yaml.safe_load((ROOT / "roles/login_shells/vars/main.yml").read_text())
FILES = ENV_VARS["user_environment_files"]
SHELLS = ENV_VARS["user_environment_shells"]
KNOBS = yaml.safe_load((ROOT / "roles/user_environment_defaults/defaults/main.yml").read_text())[
    "user_environment_cpu_knobs"
]


def jinja():
    env = Environment(  # noqa: S701 (shell, not HTML)
        loader=FileSystemLoader(str(ROOT)),
        undefined=StrictUndefined,
        trim_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["regex_replace"] = lambda s, pattern, repl: re.sub(pattern, repl, s)
    env.filters["quote"] = shlex.quote
    env.filters["cpu_knob_lines"] = _filters.cpu_knob_lines
    return env


def hook(shell, profile_d):
    """SHELL's hook as the role renders it, its files in PROFILE_D instead of /etc/profile.d."""
    env = jinja()
    files = env.from_string(SHELLS_VARS["_login_shells_files"]).render(user_environment_files=FILES)
    self_check = files.split()
    assert self_check == sorted(self_check) and all(f.startswith("/etc/profile.d/") for f in self_check), (
        files
    )
    text = env.from_string(SHELLS_VARS["login_shells_startup"][shell]["hook"]).render(
        _login_shells_files=files, user_environment_marker=MARKER, user_environment_files=FILES
    )
    return text.replace("/etc/profile.d/", f"{profile_d}/")


def marker_file():
    """The last file's content as tasks/hooks.yml writes it."""
    task = next(t for t in yaml.safe_load((ROOT / "roles/login_shells/tasks/hooks.yml").read_text())
                if t["name"] == "Mark an environment that read the cluster's files")  # fmt: skip
    return (
        jinja()
        .from_string(task["ansible.builtin.copy"]["content"])
        .render(ansible_managed="test", user_environment_marker=MARKER)
    )


def clean(**extra):
    return {"PATH": host_guard.path("/usr/bin:/bin"), "HOME": "/nonexistent", "TERM": "dumb", **extra}


def run(argv, **extra):
    out = subprocess.run(argv, env=clean(**extra), capture_output=True, timeout=bounds.CHILD)
    return out.returncode, out.stdout, out.stderr


def available(shell):
    return shutil.which(shell) is not None


class Hook(unittest.TestCase):
    """Each listed file counts itself; an unlisted one beside them would print."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in FILES.values():
            (self.dir / name).write_text('READ="${READ:-}x"\n')
        (self.dir / FILES["login_shells"]).write_text('READ="${READ:-}x"\n' + marker_file())
        (self.dir / FILES["lmod"]).write_text('READ="${READ:-}x"\nmodule() { :; }\n')
        (self.dir / "zz-other-package.sh").write_text("echo noise\n")
        self.rc = {s: self.dir / f"rc.{s}" for s in SHELLS}
        for shell, path in self.rc.items():
            path.write_text(hook(shell, self.dir))

    def reads(self, argv):
        rc, out, err = run(argv)
        self.assertEqual((rc, err), (0, b""), argv)
        return out.decode()

    def test_every_supported_shell_has_its_hook(self):
        self.assertEqual(sorted(SHELLS_VARS["login_shells_startup"]), sorted(SHELLS))

    @unittest.skipUnless(available("bash"), "bash not installed")
    def test_bash_without_a_login_reads_each_listed_file_once(self):
        got = self.reads(["bash", "--norc", "--noprofile", "-c", f'. {self.rc["bash"]}; printf %s "$READ"'])
        self.assertEqual(got, "x" * len(FILES))

    @unittest.skipUnless(available("bash"), "bash not installed")
    def test_a_bash_login_skips_it(self):
        got = self.reads(
            ["bash", "--norc", "--noprofile", "-l", "-c", f'. {self.rc["bash"]}; printf %s "$READ"']
        )
        self.assertEqual(got, "")

    @unittest.skipUnless(available("zsh"), "zsh not installed")
    def test_zsh_without_a_login_reads_each_listed_file_once(self):
        got = self.reads(["zsh", "-f", "-c", f'setopt rcs; . {self.rc["zsh"]}; printf %s "$READ"'])
        self.assertEqual(got, "x" * len(FILES))

    @unittest.skipUnless(available("zsh"), "zsh not installed")
    def test_a_zsh_login_and_zsh_f_skip_it(self):
        login = self.reads(["zsh", "-f", "-l", "-c", f'setopt rcs; . {self.rc["zsh"]}; printf %s "$READ"'])
        no_rcs = self.reads(["zsh", "-f", "-c", f'. {self.rc["zsh"]}; printf %s "$READ"'])
        self.assertEqual((login, no_rcs), ("", ""))

    @unittest.skipUnless(available("bash"), "bash not installed")
    def test_a_bash_started_from_one_that_read_them_reads_none(self):
        rc = self.rc["bash"]
        child = self.dir / "child.sh"
        child.write_text(f'. {rc}\nprintf %s "$READ"\n')
        parent = f". {rc}; export READ; bash --norc --noprofile {child}"
        self.assertEqual(self.reads(["bash", "--norc", "--noprofile", "-c", parent]), "x" * len(FILES))
        # Without the marker (an environment cleared of it) the child reads them again.
        cleared = f". {rc}; export READ; env -u {MARKER} bash --norc --noprofile {child}"
        self.assertEqual(self.reads(["bash", "--norc", "--noprofile", "-c", cleared]), "x" * 2 * len(FILES))

    @unittest.skipUnless(available("zsh"), "zsh not installed")
    def test_a_zsh_started_from_one_that_read_them_reads_lmod_alone(self):
        rc = self.rc["zsh"]
        child = self.dir / "child.zsh"
        # The host's own zshenv may define module already: the child starts without it.
        child.write_text(
            f"unfunction module 2>/dev/null; setopt rcs; . {rc}\n"
            'printf %s "$READ"; (( $+functions[module] )) && printf +module\n'
        )
        got = self.reads(["zsh", "-f", "-c", f"setopt rcs; . {rc}; export READ; zsh -f {child}"])
        self.assertEqual(got, "x" * (len(FILES) + 1) + "+module")

    @unittest.skipUnless(available("bash"), "bash not installed")
    def test_a_missing_file_is_skipped_quietly(self):
        (self.dir / FILES["cluster_tools"]).unlink()
        got = self.reads(["bash", "--norc", "--noprofile", "-c", f'. {self.rc["bash"]}; printf %s "$READ"'])
        self.assertEqual(got, "x" * (len(FILES) - 1))


class Quiet(unittest.TestCase):
    """The listed files the repository writes, rendered as a site would and read the way a
    command over ssh reads them: not one byte on stdout or stderr, and the environment
    set. (Lmod's init is TACC's; validate_user_paths.py's env_*_command steps check it on
    a host.)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        cpus = self.dir / "cluster-cpus"
        cpus.write_text("#!/bin/sh\necho 4\n")
        cpus.chmod(0o755)
        env = jinja()
        entries = _filters.user_environment({"SHARED_HF_HUB_CACHE": "/srv/hub", "COLORTERM": "truecolor"})
        (self.dir / FILES["cluster_tools"]).write_text(
            env.get_template("roles/cluster_tools/templates/profile.sh.j2").render(
                ansible_managed="test",
                cluster_tools_profile_entries=[e for e in entries if e["login"]],
                user_environment_cpu_knobs=KNOBS,
                user_environment_cpus_command=str(cpus),
            )
        )
        shutil.copy(ROOT / "roles/nvidia_cuda/files/cuda-vars.sh", self.dir / FILES["cuda"])
        (self.dir / FILES["hpcsdk"]).write_text(
            env.get_template("roles/nvidia_hpc_sdk/templates/z95_nvhpc.sh").render(
                ansible_managed="test", hpcsdk_install_dir="/sw/hpc-sdk", hpcsdk_version_dir="2X.Y"
            )
        )
        (self.dir / FILES["login_shells"]).write_text(marker_file())
        for shell in SHELLS:
            (self.dir / f"rc.{shell}").write_text(hook(shell, self.dir))

    def command(self, shell, script):
        rc_file = self.dir / f"rc.{shell}"
        argv = {
            "bash": ["bash", "--norc", "--noprofile", "-c", f". {rc_file}; {script}"],
            "zsh": ["zsh", "-f", "-c", f"setopt rcs; . {rc_file}; {script}"],
        }[shell]
        return run(argv, SSH_CLIENT="192.0.2.1 50000 22")

    def test_nothing_printed_and_the_environment_set(self):
        for shell in SHELLS:
            if not available(shell):
                continue
            with self.subTest(shell=shell):
                self.assertEqual(self.command(shell, ":"), (0, b"", b""))
                rc, out, err = self.command(
                    shell, 'printf "%s|%s|%s" "$OMP_NUM_THREADS" "$SHARED_HF_HUB_CACHE" "$PATH"'
                )
                omp, hub, path = out.decode().split("|")
                self.assertEqual((rc, err, omp, hub), (0, b"", "4", "/srv/hub"))
                self.assertTrue(path.startswith("/usr/local/cuda/bin") or "/sw/hpc-sdk/" in path, path)

    def test_the_marker_is_set(self):
        for shell in SHELLS:
            if available(shell):
                with self.subTest(shell=shell):
                    self.assertEqual(self.command(shell, f'printf %s "${MARKER}"'), (0, b"1", b""))


class Suite(unittest.TestCase):
    def test_the_suite_proves_every_supported_shell(self):
        import validate_user_paths as vup

        self.assertEqual(list(vup.SHELLS), SHELLS)
        for shell in SHELLS:
            for kind in ("login", "command"):
                self.assertIn(f"env_{shell}_{kind}", vup.STEPS)
        self.assertEqual(vup.PROFILE, Path("/etc/profile.d") / FILES["cluster_tools"])
        self.assertIn("env_ssh_command", vup.STEPS)

    def test_the_os_family_comes_from_os_release(self):
        import validate_user_paths as vup

        cases = {
            'ID="rocky"\nID_LIKE="rhel centos fedora"\n': "RedHat",
            "ID=ubuntu\nID_LIKE=debian\n": "Debian",
            "ID=debian\n": "Debian",
            "ID=alpine\n": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            for text, family in cases.items():
                path = Path(tmp) / "os-release"
                path.write_text(text)
                with self.subTest(text=text):
                    self.assertEqual(vup.os_family(path), family)

    def test_only_a_shell_without_a_system_file_starts_from_the_skeleton(self):
        import validate_user_paths as vup

        for shell, rc in ENV_VARS["user_environment_system_rc"].items():
            for family in ("Debian", "RedHat"):
                with self.subTest(shell=shell, family=family):
                    self.assertEqual(vup.user_rc_only(shell, family), family not in rc)
        self.assertTrue(vup.user_rc_only("bash", "RedHat"))
        self.assertFalse(vup.user_rc_only("bash", "Debian"))


if __name__ == "__main__":
    unittest.main()
