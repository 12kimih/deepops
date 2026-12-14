"""The users' environment (roles/user_environment_defaults): one list, rendered into the
login's profile.d files (roles/cluster_tools), the job's task prolog part (roles/slurm)
and the docs' table (scripts/docs/site_facts.py). Each is rendered from the role
defaults and run; a name of the list set anywhere else in the code fails."""

import importlib.util
import os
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
import in_tree  # noqa: E402
from repo_scan import tracked  # noqa: E402

_filters = in_tree.load("plugins/filter/user_environment.py")
user_environment = _filters.user_environment
spec = importlib.util.spec_from_file_location("site_facts", ROOT / "scripts/docs/site_facts.py")
site_facts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site_facts)

DEFAULTS = yaml.safe_load((ROOT / "roles/user_environment_defaults/defaults/main.yml").read_text())
# The defaults as a host renders them with the role defaults alone (a derived one, such as
# SHARED_HF_HUB_CACHE without a shared cache, empty and so not set).
_ROLE_SETTINGS = site_facts.settings(None)
RENDERED_DEFAULTS = {
    k: site_facts._resolve(v, _ROLE_SETTINGS) for k, v in DEFAULTS["user_environment_defaults"].items()
}
assert None not in RENDERED_DEFAULTS.values(), RENDERED_DEFAULTS
PROFILE_SH = "roles/cluster_tools/templates/profile.sh.j2"
PROLOG = "roles/slurm/templates/etc/slurm/task-prolog.d/60-user-environment"
THREADS = "roles/slurm/templates/etc/slurm/task-prolog.d/65-thread-counts"
KNOBS = DEFAULTS["user_environment_cpu_knobs"]
# The only files that may set a name of the list: the list, its function, its renderers.
OWNERS = {
    "roles/user_environment_defaults/defaults/main.yml",
    "plugins/filter/user_environment.py",
    PROFILE_SH,
    PROLOG,
}


def render(template, entries, cpus_command="/nonexistent", knobs=KNOBS):
    """TEMPLATE as Ansible renders it (trim_blocks), with ENTRIES."""
    env = Environment(  # noqa: S701 (shell, not HTML)
        loader=FileSystemLoader(str(ROOT)),
        undefined=StrictUndefined,
        trim_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["quote"] = shlex.quote
    env.filters["cpu_knob_lines"] = _filters.cpu_knob_lines
    profile = [e for e in entries if e["login"]]
    return env.get_template(template).render(
        ansible_managed="test",
        cluster_tools_profile_entries=profile,
        user_environment_entries=entries,
        user_environment_cpu_knobs=knobs,
        user_environment_cpus_command=cpus_command,
        slurm_task_shell="/usr/bin/busybox",
    )


# The task prolog's parts run with a static busybox (roles/slurm slurm_task_shell); a
# host without one runs them with sh, which takes the same POSIX shell.
TASK_SHELL = ("busybox", "sh") if shutil.which("busybox") else ("sh",)


def run(shell, script, env, *argv):
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
        f.write(script)
        f.flush()
        return subprocess.run(
            [shell, *argv, f.name], env=env, capture_output=True, text=True, check=True
        ).stdout


class List(unittest.TestCase):
    def test_site_entry_replaces_and_null_drops(self):
        got = user_environment(
            {"A": "/a", "B": {"login": "~/b", "job": "/tmp/b"}, "C": "x"}, {"A": {"job": "/j"}, "C": None}
        )
        self.assertEqual(
            got, [{"name": "A", "login": "", "job": "/j"}, {"name": "B", "login": "~/b", "job": "/tmp/b"}]
        )

    def test_job_equal_to_login_is_no_job_value(self):
        self.assertEqual(user_environment({"A": {"login": "/a", "job": "/a"}})[0]["job"], "")

    def test_bad_name_or_key_refused(self):
        with self.assertRaises(ValueError):
            user_environment({"A-B": "/x"})
        with self.assertRaises(ValueError):
            user_environment({"A": {"logn": "/x"}})

    def test_a_library_cache_on_shared_storage_is_refused(self):
        # huggingface_hub writes into HF_HUB_CACHE for any file not yet in it: a shared,
        # writer-owned default fails those downloads for everyone else.
        for site in ({"HF_HUB_CACHE": "/srv/models/hub"}, {"HF_HOME": "/home/shared/hf"},
                     {"PIP_CACHE_DIR": {"login": "/tmp/pip"}}, {"UV_CACHE_DIR": {"login": "~/u", "job": "/scratch/uv"}}):  # fmt: skip
            with self.subTest(site=site), self.assertRaisesRegex(ValueError, "never shared storage"):
                user_environment(RENDERED_DEFAULTS, site)
        got = user_environment(
            {}, {"HF_HUB_CACHE": "~/.cache/hub", "PIP_CACHE_DIR": {"login": "~/p", "job": "/tmp/p"}}
        )
        self.assertEqual([e["name"] for e in got], ["HF_HUB_CACHE", "PIP_CACHE_DIR"], "per user: allowed")
        self.assertEqual(
            user_environment({}, {"SHARED_HF_HUB_CACHE": "/srv/models/hub"})[0]["login"], "/srv/models/hub"
        )


class NoHome(unittest.TestCase):
    """The task prolog's busybox has no getent, so a task without HOME gets no value under
    ~ (it became one under /); the others are set as ever."""

    def test_a_value_under_home_needs_one(self):
        entries = [{"name": "A", "login": "", "job": "~/a"}, {"name": "B", "login": "~/b", "job": "/tmp/b"}]
        script = render(PROLOG, entries)
        for env, want in (({"HOME": "/h"}, "export A=/h/a\nexport B=/tmp/b\n"), ({}, "export B=/tmp/b\n")):
            got = run(shutil.which(TASK_SHELL[0]), script, env, *TASK_SHELL[1:])
            self.assertEqual(got, want, env)


class NotTheClusters(unittest.TestCase):
    """Owner 2026-12-02: the profile set HF_HOME and the logins' uv and pip caches to the
    libraries' own defaults (hiding each user's XDG_CACHE_HOME) and SINFO_FORMAT over
    sinfo's documented output. None is the cluster's to set: each is refused where the
    list is made, as is what only the terminal knows. COLORTERM is the cluster's default
    (owner 2026-12-02), the client's own winning through sshd."""

    def test_the_defaults_set_none_of_them(self):
        self.assertEqual(
            {e["name"]: e["login"] for e in user_environment(RENDERED_DEFAULTS) if e["login"]},
            {"COLORTERM": "truecolor"},
        )

    def test_each_kind_is_refused(self):
        for site, why in (
            ({"HF_HOME": "~/.cache/huggingface"}, "own default"),
            ({"UV_CACHE_DIR": {"login": "~/.cache/uv/", "job": "/tmp/uv"}}, "own default"),
            ({"XDG_CACHE_HOME": "~/.cache"}, "own default"),
            ({"TERM": "xterm-256color"}, "terminal"),
            ({"NO_COLOR": "1"}, "terminal"),
            ({"SINFO_FORMAT": "%9P %5t"}, "output format"),
            ({"SQUEUE_FORMAT2": "jobid,name"}, "output format"),
            ({"SACCT_FORMAT": "JobID,State"}, "output format"),
        ):
            with self.subTest(site=site), self.assertRaisesRegex(ValueError, why):
                user_environment(RENDERED_DEFAULTS, site)

    def test_what_differs_from_the_default_stays_allowed(self):
        got = user_environment(
            {},
            {
                "HF_HOME": "~/hf",
                "UV_CACHE_DIR": {"job": "/tmp/uv"},
                "SQ_OPTIONS": "-W",
                "COLORTERM": "truecolor",
            },
        )
        self.assertEqual([e["name"] for e in got], ["COLORTERM", "HF_HOME", "SQ_OPTIONS", "UV_CACHE_DIR"])


class Rendered(unittest.TestCase):
    # The defaults set one login value of their own (COLORTERM): a site's two beside it.
    entries = user_environment(RENDERED_DEFAULTS, {"SQ_OPTIONS": "--no-users", "MY_TOOL_HOME": "~/tool"})

    def login_env(self, shell, script, **preset):
        names = [e["name"] for e in self.entries if e["login"]]
        body = script + "".join(f"printf '%s=%s\\n' {n} \"${n}\"\n" for n in names)
        out = run(
            shell,
            body,
            {"PATH": os.environ["PATH"], "HOME": "/h", **preset},
            *(["-f"] if shell != "sh" else []),
        )
        return dict(line.split("=", 1) for line in out.splitlines())

    def test_profile_sh_gives_every_login_value_and_keeps_the_users(self):
        got = self.login_env("sh", render(PROFILE_SH, self.entries), SQ_OPTIONS="/mine")
        want = {e["name"]: e["login"].replace("~/", "/h/", 1) for e in self.entries if e["login"]}
        want["SQ_OPTIONS"] = "/mine"
        self.assertEqual(got, want)

    def test_a_terminal_default_in_every_shell_and_the_clients_wins(self):
        # Owner 2026-12-02: the server sets COLORTERM for every login, a client's own wins.
        entries = user_environment(RENDERED_DEFAULTS)
        script = render(PROFILE_SH, entries) + 'printf "%s" "$COLORTERM"\n'
        env = {"PATH": os.environ["PATH"], "HOME": "/h"}
        self.assertEqual(run("sh", script, env), "truecolor")
        self.assertEqual(run("sh", script, {**env, "COLORTERM": "24bit"}), "24bit", "the client's")

    def prolog(self, **preset):
        out = run(
            TASK_SHELL[0],
            render(PROLOG, self.entries),
            {"PATH": os.environ["PATH"], **preset},
            *TASK_SHELL[1:],
        )
        return out.splitlines()

    def test_prolog_sets_job_values_unless_the_user_chose_one(self):
        home = os.path.expanduser("~" + __import__("pwd").getpwuid(os.getuid()).pw_name)
        jobs = {e["name"]: e for e in self.entries if e["job"]}
        self.assertTrue(jobs, "the defaults give a job value")
        want = sorted(f"export {n}={e['job']}" for n, e in jobs.items())
        self.assertEqual(sorted(self.prolog()), want, "unset")
        inherited = {n: e["login"].replace("~/", home + "/", 1) for n, e in jobs.items()}
        self.assertEqual(sorted(self.prolog(**inherited)), want, "the login value, inherited")
        self.assertEqual(self.prolog(**{n: "/mine" for n in jobs}), [], "the user's own")

    def test_prolog_lines_pass_the_task_prologs_filter(self):
        line = re.compile(r"^(export [A-Za-z_][A-Za-z0-9_]*=|unset [A-Za-z_][A-Za-z0-9_]*$)")
        self.assertTrue(all(line.match(x) for x in self.prolog()))


class CpuKnobs(unittest.TestCase):
    """The knobs that size work by the machine (user_environment_cpu_knobs): every one set in
    a login from its usable CPUs and in a task from its share (threads: the worker's; build:
    the job's on the node), the user's own kept in both."""

    LOGIN, WORKER, NODE = "6", "3", "12"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.command = Path(tmp.name) / "cluster-cpus"
        # A login's usable CPUs, or a job's worker share and CPUs on the node (--job), as
        # cluster_tools.cpus prints them.
        self.command.write_text(
            f'#!/bin/sh\n[ "$1" = --job ] && echo {self.WORKER} {self.NODE} || echo {self.LOGIN}\n'
        )
        self.command.chmod(0o755)

    def want(self, n_threads, n_build):
        n = {"threads": n_threads, "build": n_build}
        return {k["name"]: str(k.get("value", "{n}")).replace("{n}", n[k["kind"]]) for k in KNOBS}

    def login(self, shell, template, **preset):
        names = ["CLUSTER_CPUS", "CLUSTER_BUILD_JOBS", *(k["name"] for k in KNOBS)]
        script = render(template, [], str(self.command)) + "".join(
            f"printf '%s=%s\\n' {n} \"${n}\"\n" for n in names
        )
        env = {"PATH": os.environ["PATH"], "HOME": "/h", **preset}
        out = run(shell, script, env, *(["-f"] if shell != "sh" else []))
        return dict(line.split("=", 1) for line in out.splitlines())

    def test_every_knob_in_a_login_from_its_usable_cpus_and_the_users_kept(self):
        got = self.login("sh", PROFILE_SH, OMP_NUM_THREADS="2", MAKEFLAGS="-s")
        want = {**self.want(self.LOGIN, self.LOGIN), "OMP_NUM_THREADS": "2", "MAKEFLAGS": "-s"}
        self.assertEqual(got, {"CLUSTER_CPUS": self.LOGIN, "CLUSTER_BUILD_JOBS": self.LOGIN, **want})

    def test_without_the_command_a_login_sets_none(self):
        script = render(PROFILE_SH, []) + 'printf "%s" "${OMP_NUM_THREADS:-unset}"\n'
        self.assertEqual(run("sh", script, {"PATH": os.environ["PATH"], "HOME": "/h"}), "unset")

    def prolog(self, **preset):
        out = run(
            TASK_SHELL[0],
            render(THREADS, [], str(self.command)),
            {"PATH": os.environ["PATH"], **preset},
            *TASK_SHELL[1:],
        )
        return dict(line.removeprefix("export ").split("=", 1) for line in out.splitlines())

    def test_every_knob_in_a_task_threads_per_worker_builds_per_node(self):
        want = {
            **self.want(self.WORKER, self.NODE),
            "CLUSTER_CPUS": self.WORKER,
            "CLUSTER_BUILD_JOBS": self.NODE,
        }
        self.assertEqual(self.prolog(), want, "unset")
        login = {
            **self.want(self.LOGIN, self.LOGIN),
            "CLUSTER_CPUS": self.LOGIN,
            "CLUSTER_BUILD_JOBS": self.LOGIN,
        }
        self.assertEqual(self.prolog(**login), want, "the login's, inherited")
        mine = self.prolog(**{**login, "OMP_NUM_THREADS": "2", "MAKEFLAGS": "-j1"})
        self.assertNotIn("OMP_NUM_THREADS", mine, "the user's own")
        self.assertNotIn("MAKEFLAGS", mine, "the user's own")
        self.assertEqual(mine["MAX_JOBS"], self.NODE)

    def test_the_table_names_kinds_and_values(self):
        self.assertEqual(_filters.cpu_knobs(KNOBS)[0]["value"], "{n}")
        for bad in ({"name": "X Y", "kind": "threads"}, {"name": "X", "kind": "io"},
                    {"name": "X", "kind": "build", "value": "$(id)"}, {"name": "CLUSTER_CPUS", "kind": "threads"}):  # fmt: skip
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _filters.cpu_knobs([bad])
        with self.assertRaisesRegex(ValueError, "twice"):
            _filters.cpu_knobs([{"name": "X", "kind": "threads"}] * 2)
        self.assertTrue(
            all(
                k.get("reader") and k.get("default") and k.get("doc", "").startswith("https://")
                for k in KNOBS
            )
        )

    def test_nvcc_threads_keeps_a_flash_attn_build_within_max_jobs(self):
        knobs = {k["name"]: k for k in KNOBS}
        self.assertEqual((knobs["NVCC_THREADS"]["kind"], knobs["NVCC_THREADS"]["value"]), ("build", "1"))
        self.assertEqual(knobs["MAX_JOBS"]["kind"], "build")

    def test_none_listed_sets_none(self):
        self.assertEqual(render(THREADS, [], str(self.command), []).count("export"), 0)
        self.assertNotIn("CLUSTER_CPUS", render(PROFILE_SH, [], str(self.command), []))


class Docs(unittest.TestCase):
    def test_the_docs_table_is_the_same_list(self):
        every = site_facts.facts(None)
        entries = user_environment(RENDERED_DEFAULTS)
        self.assertEqual(every["environment"], entries)
        public = site_facts.public(every)["environment"]
        self.assertEqual(
            public, [e for e in entries if all(v == "" or v[0] in "/~" for v in (e["login"], e["job"]))]
        )

    def test_a_value_that_is_not_a_path_stays_private(self):
        every = {"environment": user_environment({"P": "/p", "F": "%9P %5t"})}
        self.assertEqual([e["name"] for e in site_facts.public(every)["environment"]], ["P"])

    def environment(self, all_yml):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config"
            (config / "group_vars").mkdir(parents=True)
            (config / "group_vars" / "all.yml").write_text(all_yml)
            return {e["name"]: e for e in site_facts.environment(config)}

    def test_a_derived_setting_resolves_as_ansible_would(self):
        got = self.environment(
            "model_cache_mount: /srv\nmodel_cache_root: /srv/models\nuser_environment:\n"
            '  UV_CACHE_DIR: null\n  X: "{{ undefined_here }}"\n  G: "{{ groups.all }}"\n'
        )
        self.assertEqual(got["SHARED_HF_HUB_CACHE"]["login"], "/srv/models/hub", "through model_cache_hub")
        self.assertNotIn("UV_CACHE_DIR", got, "null drops a default")
        self.assertNotIn("X", got, "a template left unresolved is left out")
        self.assertNotIn("G", got, "what only a host knows is left out")
        self.assertEqual(self.environment("model_cache_mount: /srv\n")["SHARED_HF_HUB_CACHE"]["login"],
                         "/srv/hf-cache/hub", "the root's default")  # fmt: skip
        self.assertNotIn("SHARED_HF_HUB_CACHE", self.environment("x: 1\n"), "no shared cache: not set")


class NoSecondWriter(unittest.TestCase):
    def test_no_name_of_the_list_is_set_anywhere_else(self):
        example = (ROOT / "config.example/group_vars/slurm-cluster.yml").read_text()
        block = example.split("#user_environment:", 1)[1].split("\n\n", 1)[0]
        names = set(DEFAULTS["user_environment_defaults"]) | set(
            re.findall(r"^#  ([A-Z][A-Z0-9_]*):", block, re.M)
        )
        self.assertIn("SHARED_HF_HUB_CACHE", names)
        alt = "|".join(sorted(names))
        setting = re.compile(rf"(?:\bexport|\bsetenv|\benv)\s+(?:{alt})\b|^\s*(?:{alt})\s*[:=]", re.M)
        offenders = []
        files = tracked("roles", "playbooks", "scripts", "plugins", "virtual", "src")
        self.assertGreater(len(files), 100)
        for path in files:
            rel = str(path.relative_to(ROOT))
            if rel in OWNERS or not path.is_file() or "/molecule/" in rel or "/tests/" in rel:
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            offenders += [f"{rel}:{text[: m.start()].count(chr(10)) + 1}" for m in setting.finditer(text)]
        self.assertEqual(
            offenders, [], "set these through user_environment (roles/user_environment_defaults)"
        )


if __name__ == "__main__":
    unittest.main()
