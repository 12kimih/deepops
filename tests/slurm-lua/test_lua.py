#!/usr/bin/env python3
"""Inert package build and version regressions; run with Ansible's Python.

The build's edits to the shipped debian/ directory are applied to excerpts of the
26.05 control and rules files as Ansible's replace and blockinfile would apply them,
and the version checks are evaluated for upgrades Slurm does and does not support.
"""

import os
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from ansible_yaml import condition, load, render, role_variables, same_name  # noqa: E402

ROOT = Path(os.environ.get("DEEPOPS_TEST_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from repo_scan import tracked  # noqa: E402

DEFAULTS = role_variables("slurm")
# The release the role pins: what the packages are named by, whichever it is.
PINNED = DEFAULTS["slurm_version"]
SHARED = load("roles/slurm/tasks/packages-build.yml")
# The Debian build's tasks after the shared ones: find() takes the first of a name.
BUILD = SHARED + load("roles/slurm/tasks/packages-build-deb.yml")
RPM = load("roles/slurm/tasks/packages-build-rpm.yml")
VERSION = load("roles/slurm/tasks/version.yml")
UBUNTU = {
    "architecture": "x86_64",
    "processor_nproc": 4,
    "os_family": "Debian",
    "distribution_major_version": "24",
}
ROCKY = {
    "architecture": "x86_64",
    "processor_nproc": 4,
    "os_family": "RedHat",
    "distribution_major_version": "9",
}

# From slurm-26.11.1/debian (the lines the build edits, and their neighbours).
CONTROL = """Source: slurm-smd
Build-Depends:
 bash-completion,
 debhelper (>= 12),
 libhwloc-dev,
 liblua5.3-dev,
 libpmix-dev,
 python3,
Homepage: https://slurm.schedmd.com
"""
CHANGELOG = """slurm-smd (26.11.1-1) UNRELEASED; urgency=medium

  * Initial release.
"""
RULES = """override_dh_auto_configure:
\tdh_auto_configure -- --sysconfdir=/etc/slurm --disable-debug --with-pmix --enable-pam

override_dh_installsystemd:
\tdh_installsystemd -pslurm-smd-slurmctld --name=slurmctld
\tdh_installsystemd -pslurm-smd-slurmd --name=slurmd
"""


def find(tasks, name):
    for item in tasks:
        if same_name(item.get("name"), name):
            return item
        found = find(item.get("block", []), name) if "block" in item else None
        if found:
            return found
    return None


def variables(**overrides):
    return {**DEFAULTS, "ansible_facts": UBUNTU, **overrides}


# The CUDA release NVML is built from: the driver branch's (roles/nvidia_versions), so
# a new driver pin moves it and nothing here names a release.
CUDA = render("{{ slurm_nvml_cuda_version }}", variables())


def replace(text, task_name, **overrides):
    """What ansible.builtin.replace does: re.sub of regexp with replace, multiline."""
    task = find(BUILD, task_name)
    args = task["replace"]
    values = variables(**overrides)
    values.update(find(BUILD, "Build the packages")["vars"])
    values.update({key: render(value, values) for key, value in task.get("vars", {}).items()})
    return re.sub(args["regexp"], render(args["replace"], values), text, flags=re.MULTILINE)


def paragraphs(text):
    """Deb822 paragraphs, split at empty lines as dpkg splits them."""
    return [block.splitlines() for block in re.split(r"\n\s*\n", text.strip()) if block.strip()]


def field(paragraph, name):
    """A field's entries: its value with the continuation lines, split at commas."""
    value, inside = [], False
    for line in paragraph:
        if line[:1] in (" ", "\t"):
            if inside:
                value.append(line)
        else:
            inside = line.startswith(f"{name}:")
            if inside:
                value.append(line.split(":", 1)[1])
    return [entry.strip() for entry in ",".join(value).split(",") if entry.strip()]


class PackageBuild(unittest.TestCase):
    def test_lua_54_replaces_the_shipped_53(self):
        control = replace(CONTROL, "Build against Lua {{ slurm_deb_lua_dev }}")
        self.assertIn(" liblua5.4-dev,\n", control)
        self.assertNotIn("liblua5.3", control)

    def test_extra_build_dependencies_and_nvml_package(self):
        control = replace(CONTROL, "Add the build dependencies debian/control lacks")
        # An empty line ends the paragraph: mk-build-deps then refuses the file
        # ("continued value line not in field"), as the first live build did.
        self.assertEqual(len(paragraphs(control)), 1, control)
        names = field(paragraphs(control)[0], "Build-Depends")
        self.assertEqual(names[0], "cuda-nvml-dev-" + CUDA.replace(".", "-"))
        for dep in DEFAULTS["slurm_deb_build_extra_deps"]:
            self.assertIn(dep, names)
        self.assertIn("libpmix-dev", names)  # the shipped ones stay

    def test_nvml_from_its_package_never_usr_local_cuda(self):
        rules = replace(RULES, "Configure with NVML from its package")
        self.assertIn(
            f"dh_auto_configure -- --with-nvml=/usr/local/cuda-{CUDA}/targets/x86_64-linux --sysconfdir",
            rules,
        )
        rules = replace(
            RULES, "Configure with NVML from its package", ansible_facts={"architecture": "aarch64"}
        )
        self.assertIn(f"--with-nvml=/usr/local/cuda-{CUDA}/targets/sbsa-linux", rules)

    def test_dpkg_starts_no_daemon(self):
        rules = replace(RULES, "Leave the daemons to the role")
        self.assertEqual(rules.count("dh_installsystemd --no-start --no-stop-on-upgrade -p"), 2)

    def test_the_driver_library_stays_out_of_the_dependencies(self):
        block = find(BUILD, "Keep the driver's libnvidia-ml out of the package dependencies")["blockinfile"][
            "block"
        ]
        self.assertEqual(block, "override_dh_shlibdeps:\n\tdh_shlibdeps -Xgpu_nvml.so")

    def test_the_version_carries_the_packaging_revision(self):
        self.assertEqual(render(DEFAULTS["slurm_deb_version"], variables()), f"{PINNED}-1+deepops2")
        out = replace(CHANGELOG, "Version the packages {{ slurm_deb_version }}")
        self.assertTrue(out.startswith(f"slurm-smd ({PINNED}-1+deepops2) UNRELEASED;"), out)

    def test_the_contribs_are_installed_and_packaged(self):
        """SchedMD's debian/ packages no contribs; seff is in the user guide."""
        values = variables()
        rules = render(
            find(BUILD, "Install the contribs debian/rules leaves out")["blockinfile"]["block"], values
        )
        self.assertTrue(rules.startswith("execute_after_dh_auto_install:\n"))
        for line in rules.splitlines()[1:]:
            self.assertTrue(line.startswith("\t"), line)  # a make recipe line
        for contrib in ("seff", "sgather", "sjobexit"):
            self.assertIn(f"/contribs/{contrib} install DESTDIR=$(CURDIR)/debian/tmp", rules)
        self.assertIn("install -D -m755 contribs/sjstat debian/tmp/usr/bin/sjstat", rules)
        files = find(BUILD, "Package the contribs")
        listed = {item["name"]: render(item["lines"], values) for item in files["loop"]}
        self.assertEqual(
            sorted(listed["slurm-smd-contribs.install"]),
            [f"usr/bin/{c}" for c in ("seff", "sgather", "sjobexitmod", "sjstat", "smail")],
        )
        self.assertIn("slurm-smd-contribs", DEFAULTS["slurm_packages_common"]["Debian"])
        self.assertIn("slurm-contribs", DEFAULTS["slurm_packages_common"]["RedHat"])

    def test_the_contribs_package_is_a_paragraph_of_its_own(self):
        block = render(find(BUILD, "Declare the contribs package")["blockinfile"]["block"], variables())
        control = CONTROL + "# BEGIN slurm-smd-contribs\n" + block + "\n# END slurm-smd-contribs\n"
        paragraphs = [p for p in re.split(r"\n\s*\n", control) if p.strip()]
        self.assertEqual(len(paragraphs), 2)
        self.assertRegex(paragraphs[1], r"(?m)^Package: slurm-smd-contribs$")
        self.assertIn(" slurm-smd-libslurm-perl (>= ${source:Version}),", paragraphs[1])

    def test_required_plugins_include_lua_nvml_metrics_pmix(self):
        for plugin in ("job_submit_lua.so", "gpu_nvml.so", "metrics_openmetrics.so", "mpi_pmix.so"):
            self.assertIn(plugin, DEFAULTS["slurm_required_plugins"])

    def test_every_build_holds_an_http_parser_its_platform_has(self):
        """slurmctld's metrics endpoints need an http_parser plugin, which configure
        builds only where its library is (2026-12-15: an RPM build without one)."""
        cases = {
            ("Debian", "24"): ("libhttp-parser-dev", "http_parser_libhttp_parser.so", "25.11"),
            ("RedHat", "9"): ("http-parser-devel", "http_parser_libhttp_parser.so", "25.11"),
            ("RedHat", "10"): ("llhttp-devel", "http_parser_llhttp_parser.so", "26.05"),
        }
        rpm_install = find(RPM, "Install the build dependencies in the container")
        deb_deps = find(BUILD, "Add the build dependencies debian/control lacks")
        for (family, major), (package, plugin, since) in cases.items():
            with self.subTest(family=family, major=major):
                facts = {**(UBUNTU if family == "Debian" else ROCKY), "distribution_major_version": major}
                values = variables(ansible_facts=facts)
                values["_slurm_pkg"] = render("{{ _slurm_pkg }}", values)
                required = render("{{ _slurm_required_plugins }}", values)
                self.assertIn(plugin, required)
                self.assertEqual(render("{{ _slurm_required_plugins_since }}", values)[plugin], since)
                if family == "Debian":
                    deps = render(deb_deps["vars"]["_deps"], values)
                else:
                    values.update(_with_requires=[], _srpm="slurm.src.rpm")
                    deps = render(rpm_install["docker_container_exec"]["argv"][2], values)
                self.assertIn(package, deps)
        # Each check reads the list with the parser's plugin, never the defaults' alone.
        for task in ("Refuse a build in the repository that lacks a required plugin",
                     "Check the packages hold every required plugin"):  # fmt: skip
            self.assertIn("_slurm_required_plugins |", str(find(SHARED, task)["vars"]))


class VersionCheck(unittest.TestCase):
    SUPPORTED = find(VERSION, "Refuse a Slurm version change Slurm does not support")
    PLAYBOOK = find(VERSION, "Refuse a version change outside the upgrade playbook")
    CONVERSION = find(VERSION, "Refuse a release the configuration is not written for, but to convert state")
    NOTE = find(VERSION, "Note the installed Slurm")

    def supported(self, installed, wanted):
        values = variables(slurm_installed_version=installed, slurm_version=wanted)
        values.update(self.SUPPORTED["vars"])
        return condition(self.SUPPORTED["assert"]["that"], values)

    def allowed(self, installed, wanted, upgrade, source=False, foreign=(), tags=("all",)):
        values = variables(
            ansible_run_tags=tags,
            slurm_installed_version=installed,
            slurm_version=wanted,
            slurm_upgrade=upgrade,
            slurm_source_build=source,
            slurm_foreign_packages=list(foreign),
        )
        return condition(self.PLAYBOOK["assert"]["that"], values)

    def converts(self, installed, wanted, upgrade):
        values = variables(slurm_installed_version=installed, slurm_version=wanted, slurm_upgrade=upgrade)
        values["slurm_state_conversion"] = render(self.NOTE["set_fact"]["slurm_state_conversion"], values)
        return condition(self.CONVERSION["assert"]["that"], values)

    def noted(self, facts, lines):
        """(slurm_installed_version, slurm_foreign_packages) of what the query printed."""
        values = variables(
            ansible_facts=facts,
            slurm_installed_pkg={"rc": 0, "stdout_lines": lines},
            slurm_source_version={"stdout": ""},
        )
        values.update(self.NOTE["vars"])
        facts_set = self.NOTE["set_fact"]
        return tuple(
            render(facts_set[k], values) for k in ("slurm_installed_version", "slurm_foreign_packages")
        )

    def test_one_or_two_majors_up(self):
        self.assertTrue(self.supported("25.11.6", "26.05.6"))
        self.assertTrue(self.supported("25.05.3", "26.05.6"))
        self.assertTrue(self.supported("26.05.5", "26.05.6"))

    def test_slurm_s_compatibility_window(self):
        """The three previous major releases from 24.11 on, two before (upgrades.html)."""
        self.assertTrue(self.supported("24.11.7", "26.05.6"))
        self.assertTrue(self.supported("23.11.6", "25.05.9"))
        self.assertFalse(self.supported("24.05.8", "26.05.6"))
        self.assertFalse(self.supported("23.11.6", "26.05.6"))
        self.assertTrue(self.supported("23.02.7", "24.05.8"))
        self.assertFalse(self.supported("22.05.11", "23.11.6"))

    def test_down_is_refused(self):
        self.assertFalse(self.supported("26.05.6", "25.11.6"))
        self.assertFalse(self.supported("26.05.7", "26.05.6"))

    def test_a_packaging_revision_is_no_version_change(self):
        # dpkg-query's ${db:Status-Abbrev} is three characters: two spaces after "ii".
        for status, version in (("ii ", "26.05.6"), ("hi ", "26.05.6"), ("rc ", ""), ("un ", "")):
            line = f"{status} slurm-smd {'26.05.6-1+deepops2' if version else ''}"
            self.assertEqual(self.noted(UBUNTU, [line]), (version, []), line)
        self.assertTrue(self.allowed("26.05.6", "26.05.6", upgrade=False))

    def test_every_build_of_slurm_counts(self):
        """Slurm's state does not care who built the daemons that wrote it: OpenHPC's,
        EPEL's or the distribution's Slurm is the installed one, and only the upgrade
        playbook replaces it, within Slurm's window."""
        self.assertEqual(self.noted(ROCKY, ["slurm 26.05.6-1.deepops1.el9"]), ("26.05.6", []))
        self.assertEqual(self.noted(ROCKY, ["slurm 22.05.11-1.el9"]), ("22.05.11", ["slurm"]))
        ohpc = ["slurm-ohpc 23.11.6-310.ohpc.5.1", "slurm-slurmctld-ohpc 23.11.6-310.ohpc.5.1"]
        self.assertEqual(self.noted(ROCKY, ohpc), ("23.11.6", ["slurm-ohpc", "slurm-slurmctld-ohpc"]))
        self.assertEqual(self.noted(UBUNTU, ["ii  slurmd 23.11.4-1.2"]), ("23.11.4", ["slurmd"]))
        self.assertEqual(self.noted(ROCKY, []), ("", []))
        self.assertFalse(self.allowed("23.11.6", "23.11.6", upgrade=False, foreign=["slurm-ohpc"]))
        self.assertTrue(self.allowed("23.11.6", "25.05.9", upgrade=True, foreign=["slurm-ohpc"]))

    def test_an_older_release_only_converts_a_running_cluster(self):
        """The role writes its configuration for the parameter tables' release; an older
        one is only crossed by an upgrade (tasks/convert.yml)."""
        self.assertTrue(self.converts("23.11.6", "25.05.9", upgrade=True))
        self.assertFalse(self.converts("23.11.6", "25.05.9", upgrade=False))
        self.assertFalse(self.converts("", "25.05.9", upgrade=True))
        self.assertTrue(self.converts("", DEFAULTS["slurm_version"], upgrade=False))

    def test_a_change_needs_the_upgrade_playbook(self):
        self.assertFalse(self.allowed("25.11.6", "26.05.6", upgrade=False))
        self.assertTrue(self.allowed("25.11.6", "26.05.6", upgrade=True))
        self.assertTrue(self.allowed("26.05.6", "26.05.6", upgrade=False))
        self.assertTrue(self.allowed("", "26.05.6", upgrade=False))

    def test_the_roster_alone_needs_no_upgrade(self):
        """An upgrade held back kept anyone from being added or ended (playbooks/roster.yml)."""
        self.assertTrue(self.allowed("25.11.6", "26.05.6", upgrade=False, tags=("people",)))
        self.assertFalse(self.allowed("25.11.6", "26.05.6", upgrade=False, tags=("people", "config")))
        # what the tag runs of the role installs and configures nothing
        for name in ("packages.yml", "service-files.yml", "munge.yml"):
            for task in walk(load(ROOT / "roles/slurm/tasks" / name)):
                self.assertNotIn("people", task.get("tags") or [], task.get("name"))

    def test_the_source_build_needs_the_upgrade_playbook_even_at_the_same_version(self):
        self.assertFalse(self.allowed("26.05.6", "26.05.6", upgrade=False, source=True))
        self.assertTrue(self.allowed("26.05.6", "26.05.6", upgrade=True, source=True))


def walk(tasks):
    """Every task, inside block, rescue and always too."""
    for item in tasks:
        yield item
        for key in ("block", "rescue", "always"):
            yield from walk(item.get(key, []))


class TestCleanBuild(unittest.TestCase):
    """The packages build in a container, so nothing the build host has installed (a
    retired Slurm under /usr/local linked the Perl bindings on 2026-11-20) reaches them."""

    BUILD_COMMANDS = ("mk-build-deps", "dpkg-buildpackage", "debuild", "apt-get", "rpmbuild", "builddep")

    def test_build_commands_run_in_the_container(self):
        for task in walk(BUILD + RPM):
            for module in ("command", "shell"):
                args = task.get(module)
                if args is None:
                    continue
                text = " ".join(args.get("argv", [])) if isinstance(args, dict) else str(args)
                text += " " + (args.get("cmd", "") if isinstance(args, dict) else "")
                for command in self.BUILD_COMMANDS:
                    if command == "apt-get" and "--simulate" in text:
                        continue  # the read-only look at the host's orphans
                    self.assertNotIn(command, text, f"{task.get('name')}: {command} runs on the host")

    def test_build_dependencies_are_not_installed_on_the_host(self):
        for task in walk(BUILD + RPM):
            for module in ("apt", "dnf", "repo_package"):
                args = task.get(module)
                if args and args.get("state", "present") == "present" and args.get("name"):
                    self.assertEqual(args["name"], "{{ _slurm_pkg.repo_tools }}", task.get("name"))

    def test_the_container_sees_only_the_trees_the_repository_and_the_cuda_source(self):
        task = find(BUILD, "Start the build container")
        cuda = {"Debian": ["/keyring.gpg", "/cuda.list"], "RedHat": ["/cuda.repo"]}
        for facts, files in ((UBUNTU, cuda["Debian"]), (ROCKY, cuda["RedHat"])):
            values = variables(
                ansible_facts=facts,
                _slurm_build_account={"home": "/build"},
                slurm_repo_dir="/repo",
                package_repos_cuda_files=cuda,
            )
            values["_cuda_mounts"] = render(task["vars"]["_cuda_mounts"], values)
            mounts = render(task["docker_container"]["mounts"], values)
            self.assertEqual([m["target"] for m in mounts], ["/build", "/repo"] + files)
            self.assertEqual([m["source"] for m in mounts], ["/build", "/repo"] + files)
            self.assertTrue(all(m.get("read_only") for m in mounts[1:]))

    def test_the_container_is_removed_however_the_build_ends(self):
        block = find(BUILD, "Build in a clean container")
        removal = [
            t for t in block.get("always", []) if t.get("docker_container", {}).get("state") == "absent"
        ]
        self.assertEqual(len(removal), 1)

    def test_the_build_runs_as_the_build_account(self):
        clean = find(BUILD, "Build in a clean container")
        include = find(clean["block"], "Build the packages of the host's format")["include_tasks"]
        self.assertEqual(include, "packages-build-{{ _slurm_pkg.format }}.yml")
        ids = find(SHARED, "Build the packages")["vars"]["_build_ids"]
        self.assertIn("_slurm_build_account.uid", ids)
        deb = find(load("roles/slurm/tasks/packages-build-deb.yml"), "Build the packages")[
            "docker_container_exec"
        ]
        self.assertEqual(deb["user"], "{{ _build_ids }}")
        self.assertIn("'dpkg-buildpackage', '-b'", deb["argv"])
        self.assertIn("_slurm_build_logged", deb["argv"])
        rpm = find(RPM, "Build the packages")["docker_container_exec"]
        self.assertEqual(rpm["user"], "{{ _build_ids }}")
        self.assertIn("'rpmbuild', '-ta'", rpm["argv"])
        self.assertIn("_slurm_build_logged", rpm["argv"])


# From pyxis-0.24.0/debian (NVIDIA's packaging: the first changelog entry and the
# binary package's Depends, with an older entry the version edit must leave alone).
PYXIS_CHANGELOG = """nvslurm-plugin-pyxis (0.24.0-1) UNRELEASED; urgency=medium

  * Release v0.24.0

 -- NVIDIA CORPORATION <cudatools@nvidia.com>  Tue, 12 May 2026 04:06:41 +0000

nvslurm-plugin-pyxis (0.23.0-1) UNRELEASED; urgency=medium
"""
PYXIS_CONTROL = """Source: nvslurm-plugin-pyxis
Build-Depends: debhelper (>= 10), slurm-smd-dev | libslurm-dev

Package: nvslurm-plugin-pyxis
Architecture: any
Depends: ${shlibs:Depends}, ${misc:Depends}, enroot (>= 3.1.0) | enroot-hardened (>= 3.1.0)
"""


class PyxisPackage(unittest.TestCase):
    """pyxis is packaged with Slurm: versioned for it and depending on exactly it, so the
    plugin and the Slurm that loads it change in one apt transaction."""

    def deb_version(self):
        return render(render(DEFAULTS["slurm_pyxis_deb_version"], variables()), variables())

    def test_the_version_names_this_slurm(self):
        self.assertEqual(self.deb_version(), f"0.24.0-1+slurm{PINNED}.1+deepops2")

    def test_only_the_first_changelog_entry_is_renamed(self):
        values = variables()
        values["slurm_pyxis_deb_version"] = self.deb_version()
        task = find(BUILD, "Version pyxis for this Slurm")["replace"]
        out = re.sub(
            render(task["regexp"], values), render(task["replace"], values), PYXIS_CHANGELOG, flags=re.M
        )
        self.assertTrue(
            out.startswith(f"nvslurm-plugin-pyxis (0.24.0-1+slurm{PINNED}.1+deepops2) UNRELEASED;")
        )
        self.assertIn("nvslurm-plugin-pyxis (0.23.0-1) UNRELEASED;", out)

    def test_it_depends_on_exactly_this_slurm_not_on_enroot(self):
        out = replace(PYXIS_CONTROL, "Make pyxis depend on this Slurm")
        self.assertIn(
            f"Depends: ${{shlibs:Depends}}, ${{misc:Depends}}, slurm-smd (= {PINNED}-1+deepops2)\n", out
        )
        self.assertNotIn("enroot", out)
        self.assertIn("Build-Depends: debhelper (>= 10), slurm-smd-dev | libslurm-dev", out)

    def test_it_is_installed_with_slurm(self):
        install = find(load("roles/slurm/tasks/packages.yml"), "Install the Slurm packages")
        self.assertIn("slurm_pyxis_package", install["repo_package"]["name"])

    def test_no_host_builds_pyxis(self):
        for path in tracked("roles/pyxis/tasks/*.yml", root=ROOT):
            text = path.read_text()
            for word in ("make", "gcc", "build-essential"):
                self.assertIsNone(re.search(rf"\b{word}\b", text), f"{path.name} mentions {word}")


class PyxisEntry(unittest.TestCase):
    """The slurm role that installs pyxis also writes its `required` plugstack entry, in
    every run: an entry left by another play named a plugin path the upgrade deleted and
    stopped every slurmd (2026-11-20)."""

    PLUGSTACK = load("roles/slurm/tasks/plugstack.yml")

    def runs(self, name, wanted, enroot=0):
        task = find(self.PLUGSTACK, name)
        self.assertIsNotNone(task, name)
        return condition(
            task.get("when"), variables(slurm_pyxis_wanted=wanted, slurm_enroot_runs={"rc": enroot})
        )

    def test_the_entry_is_rendered_wherever_pyxis_is_wanted_and_enroot_runs(self):
        self.assertFalse(self.runs("Configure pyxis", True, enroot=2))
        self.assertTrue(self.runs("Remove pyxis's plugstack entry", True, enroot=2))
        self.assertTrue(self.runs("Configure pyxis", True))
        self.assertFalse(self.runs("Configure pyxis", False))
        self.assertIn("Restart slurmd", find(self.PLUGSTACK, "Configure pyxis")["notify"])

    def test_the_entry_names_the_path_the_package_is_checked_for(self):
        entry = (ROOT / "roles/slurm/templates/etc/slurm/plugstack.conf.d/pyxis.conf").read_text()
        self.assertTrue(entry.startswith("required {{ slurm_plugin_dir }}/spank_pyxis.so "))
        check = find(BUILD, "Check the pyxis package puts the plugin where Slurm loads it, for this Slurm")
        self.assertIn(
            "slurm_plugin_dir ~ '/spank_pyxis.so'", " ".join(check["assert"]["that"]).replace('"', "'")
        )

    def test_switched_off_the_entry_and_the_package_go(self):
        self.assertTrue(self.runs("Remove pyxis's plugstack entry", False))
        self.assertFalse(self.runs("Remove pyxis's plugstack entry", True))
        remove = find(load("roles/slurm/tasks/packages.yml"), "Remove pyxis")
        self.assertEqual(remove["include_role"], {"name": "host_baseline", "tasks_from": "absent"})
        self.assertFalse(condition(remove["when"], variables(slurm_pyxis_wanted=True)))
        self.assertTrue(condition(remove["when"], variables(slurm_pyxis_wanted=False)))

    def test_no_other_role_writes_the_entry(self):
        for path in tracked("roles/*/tasks/*.yml", "roles/*/templates/*plugstack*", root=ROOT):
            if path.relative_to(ROOT).parts[1] != "slurm":
                self.assertNotIn("plugstack.conf", path.read_text(), str(path))
                self.assertNotRegex(path.read_text(), r"(dest|src): .*slurm_pyxis_entry", str(path))


class NodeAccess(unittest.TestCase):
    """pam_slurm_adopt fatal()s the sshd process when it cannot initialise Slurm, which
    closed every SSH login to the nodes on 2026-11-20: the operators must never reach it,
    and the configuration it reads must not go before slurmd has its own copy."""

    # The operators' list before pam_slurm_adopt: tests/slurm-node-access, on the rendered stack.

    def test_local_configuration_goes_only_after_the_daemon_has_its_copy(self):
        for path, daemon in (("compute.yml", "slurmd"), ("misc-node.yml", "sackd")):
            with self.subTest(path):
                tasks = load(f"roles/slurm/tasks/{path}")
                names = [t.get("name") for t in tasks]
                remove = names.index("Remove local copies of the configuration slurmctld serves")
                self.assertLess(names.index(f"Start {daemon}"), remove)
                check = names.index(f"Check that {daemon} runs on the controller's configuration")
                self.assertLess(check, remove)
                self.assertEqual(tasks[check]["include_tasks"]["file"], "node_registered.yml")

    def test_the_check_waits_for_the_daemons_copy(self):
        block = load("roles/slurm/tasks/node_registered.yml")[0]["block"]
        wait = next(t for t in block if "wait_for" in t)
        self.assertEqual(wait["wait_for"]["path"], "/run/slurm/conf/slurm.conf")


# From pyxis-0.24.0/pyxis.spec (NVIDIA's packaging: the lines the RPM build edits).
PYXIS_SPEC = """Release:        1.%{slurm_version}%{?dist}
BuildRequires:  make gcc slurm-devel
%if 0%{?fedora} >= 23 || 0%{?rhel} >= 8 || 0%{?suse_version} >= 1500
Requires:       (enroot >= 3.1.0 or enroot-hardened >= 3.1.0)
%else
Requires:       enroot >= 3.1.0
%endif
"""


class RpmBuild(unittest.TestCase):
    """The RHEL family's build: slurm.spec's own options and release, and pyxis.spec
    made to name and require exactly this Slurm."""

    def values(self, **overrides):
        return variables(ansible_facts=ROCKY, cluster_tools_lib_usable_cpus=4, **overrides)

    def test_the_options_slurm_spec_lists(self):
        task = find(RPM, "Build in the container")
        values = self.values()
        values["_nvml"] = render(find(SHARED, "Build the packages")["vars"]["_nvml"], values)
        options = render(task["vars"]["_rpmbuild_options"], values)
        for name in ("cgroupv2", "hwloc", "lua", "numa", "pmix", "yaml"):
            self.assertIn(f"--with={name}", options)
        self.assertIn(f"--define=_with_nvml --with-nvml=/usr/local/cuda-{CUDA}/targets/x86_64-linux", options)
        # slurm.spec: Release: %{rel}%{?extraver}%{?dist}, rel 1.
        self.assertIn("--define=extraver .deepops3", options)

    def test_the_packages_are_named_as_the_hosts_ask(self):
        pkg = render(DEFAULTS["_slurm_pkg"], self.values())
        self.assertEqual(pkg["version"], f"-{PINNED}-1.deepops3.el9")
        self.assertEqual(pkg["main_file"], f"slurm-{PINNED}-1.deepops3.el9.x86_64.rpm")
        self.assertEqual(
            pkg["pyxis_file"], f"nvslurm-plugin-pyxis-0.24.0-1.slurm{PINNED}.1.deepops3.el9.x86_64.rpm"
        )
        self.assertRegex(f"slurm(x86-64) = {PINNED}-1.deepops3.el9", pkg["pyxis_requires"])
        self.assertNotRegex(f"slurm(x86-64) = {PINNED}-1.deepops1.el9", pkg["pyxis_requires"])

    def test_dnf_sees_only_this_build_in_the_repository(self):
        repo = render(
            DEFAULTS["_slurm_repo"],
            self.values(slurm_repo_dir="/shared/.slurm-repo", slurm_repo_signing_pubkey_file="/k.asc"),
        )
        self.assertEqual(repo["uris"], "file:///shared/.slurm-repo")
        self.assertEqual(repo["signed"], ["packages", "metadata"])
        self.assertEqual(
            repo["includepkgs"],
            [f"*-{PINNED}-1.deepops3.el9", f"nvslurm-plugin-pyxis-0.24.0-1.slurm{PINNED}.1.deepops3.el9"],
        )
        apt = render(
            DEFAULTS["_slurm_repo"],
            variables(slurm_repo_dir="/shared/.slurm-repo", slurm_repo_signing_pubkey_file="/k.asc"),
        )
        self.assertEqual(apt["uris"], "file:/shared/.slurm-repo")

    def test_pyxis_names_and_requires_exactly_this_slurm(self):
        values = self.values()
        out = PYXIS_SPEC
        for name in ("Version pyxis for this Slurm", "Make pyxis depend on this Slurm"):
            task = find(RPM, name)["replace"]
            out = re.sub(render(task["regexp"], values), render(task["replace"], values), out, flags=re.M)
        self.assertIn(f"Release:        1.slurm{PINNED}.1.deepops3%{{?dist}}\n", out)
        self.assertEqual(out.count(f"Requires:       slurm%{{?_isa}} = {PINNED}-1.deepops3%{{?dist}}\n"), 2)
        self.assertNotIn("enroot", out)
        self.assertIn("BuildRequires:  make gcc slurm-devel\n", out)

    def test_the_distributions_slurm_goes_and_this_build_stays(self):
        task = find(
            load("roles/slurm/tasks/packages.yml"),
            "Remove the distribution's Slurm, which would conflict with the packages",
        )
        lines = [
            "slurm 22.05.11-1.el9",
            "slurm-slurmd 22.05.11-1.el9",
            "slurm-perlapi 26.05.6-1.deepops1.el9",
            "slurmx 1-1",
        ]
        values = self.values(slurm_distro_installed={"stdout_lines": lines})
        self.assertEqual(
            render(task["vars"]["host_baseline_absent_packages"], values), ["slurm", "slurm-slurmd"]
        )


if __name__ == "__main__":
    unittest.main()
