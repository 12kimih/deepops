"""A removal or a purge never leaves a unit of the host down, and a removed package whose
purge would touch what an installed one took over is left for a person.

2026-12-05: host_baseline purged every package in dpkg state rc. One was
mariadb-server-10.6, left by an OS release upgrade beside the mariadb-server that
replaced it; its postrm, run with "purge", stopped mariadb.service, the unit the new
package runs. Nothing started it again and the accounting database was down for three
hours. Two things hold now (plugins/module_utils/package_purge.py and unit_guard.py,
roles/host_baseline/library): the plan reads what dpkg and systemd can tell of a purge
beforehand, and the units the host keeps up are read before and after every removal.
"""

import os
import stat
import sys
import re
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402
from repo_scan import ansible_files, module, tasks  # noqa: E402
from sandbox_path import sandbox_path  # noqa: E402

plan_module = in_tree.load("roles/host_baseline/library/purge_plan.py")
guard_module = in_tree.load("roles/host_baseline/library/unit_guard.py")
purge = sys.modules["ansible.module_utils.package_purge"]
guard = sys.modules["ansible.module_utils.unit_guard"]

# The successor's fields as dpkg prints them on the host of the incident (shortened).
MARIADB_SERVER = {
    "replaces": (
        "handlersocket-mysql-5.5, mariadb-galera-server, mariadb-server-10.5 (<< 1:10.11), "
        "mariadb-server-10.6, mysql-server-8.0, virtual-mysql-server"
    ),
    "conflicts": "mysql-server-core-8.0, virtual-mysql-server",
    "provides": "virtual-mysql-server",
}
INSTALLED = {
    "mariadb-server": MARIADB_SERVER,
    "mariadb-client": {
        "replaces": "mariadb-client-10.5, mariadb-client-10.6, mysql-client-8.0",
        "conflicts": "",
        "provides": "",
    },
    "chrony": {"replaces": "time-daemon", "conflicts": "time-daemon", "provides": "time-daemon"},
    "libc6:amd64": {"replaces": "libc6-amd64", "conflicts": "", "provides": "libc6-amd64"},
    "docker-ce": {
        "replaces": "docker-engine",
        "conflicts": "docker, docker-engine, docker.io, lxc-docker",
        "provides": "",
    },
}
# What the old package's postrm does at a purge, as Debian ships it (the lines that matter).
MARIADB_POSTRM = """#!/bin/bash
stop_server() {
  set +e
  invoke-rc.d mariadb stop
  invoke-rc.d mysql stop # Backwards compatibility
  errno=$?
  set -e
}
case "$1" in
  purge|remove|upgrade|failed-upgrade|abort-install|abort-upgrade|disappear)
    if [ -n "$($MYADMIN ping 2>/dev/null)" ]; then stop_server; sleep 2; fi
  ;;
esac
if [ "$1" = "purge" ]; then
	if [ -x "/usr/bin/deb-systemd-helper" ]; then
		deb-systemd-helper purge 'mariadb.service' >/dev/null || true
	fi
fi
"""
ACPID_POSTRM = """#!/bin/sh
if [ "$1" = "purge" ] ; then
	update-rc.d acpid remove >/dev/null
	deb-systemd-helper purge 'acpid.path' 'acpid.service' 'acpid.socket' >/dev/null || true
fi
"""
UNITS = {
    "mariadb.service": {"active": True, "owners": ["mariadb-server"]},
    # Left by the removed package itself: generated from its own init script, not running.
    "acpid.service": {"active": False, "owners": []},
}


class Relations(unittest.TestCase):
    def test_a_field_names_its_packages_whatever_the_versions_and_alternatives(self):
        self.assertEqual(
            purge.relation_names("a (<< 1:2), b | c:any, d-1.0 , libstdc++6"),
            {"a", "b", "c", "d-1.0", "libstdc++6"},
        )
        self.assertEqual(purge.relation_names(""), set())
        self.assertIn("mariadb-server-10.6", purge.relation_names(MARIADB_SERVER["replaces"]))

    def test_the_package_that_replaced_a_removed_one_is_its_successor(self):
        got = purge.successors(
            ["mariadb-server-10.6", "mariadb-client-10.6", "acpid", "docker.io"], INSTALLED
        )
        self.assertEqual(
            got,
            {
                "mariadb-server-10.6": ["mariadb-server"],
                "mariadb-client-10.6": ["mariadb-client"],
                "docker.io": ["docker-ce"],
            },
        )

    def test_a_package_is_never_its_own_successor(self):
        # A Multi-Arch package replacing an older name of itself.
        self.assertEqual(
            purge.successors(
                ["libc6:i386"], {"libc6:amd64": {"replaces": "libc6", "conflicts": "", "provides": ""}}
            ),
            {},
        )


class ScriptUnits(unittest.TestCase):
    def test_the_units_a_postrm_names(self):
        self.assertEqual(purge.script_units(MARIADB_POSTRM), ["mariadb.service", "mysql.service"])
        self.assertEqual(purge.script_units(ACPID_POSTRM), ["acpid.path", "acpid.service", "acpid.socket"])

    def test_a_name_in_a_variable_or_a_path_is_not_a_unit(self):
        text = 'invoke-rc.d "$NAME" stop\nrm -f /etc/systemd/system/x.service.d/y.conf\nsystemctl stop ${UNIT}.service\n'
        self.assertEqual(purge.script_units(text), [])
        self.assertEqual(purge.script_units(""), [])


class Plan(unittest.TestCase):
    def plan(self, removed, scripts=None, conffiles=None, reviewed=()):
        return purge.plan(removed, INSTALLED, scripts or {}, conffiles or {}, UNITS, reviewed)

    def test_the_incident_is_held_with_its_reasons(self):
        got = self.plan(
            ["mariadb-server-10.6", "acpid"], {"mariadb-server-10.6": MARIADB_POSTRM, "acpid": ACPID_POSTRM}
        )
        self.assertEqual(got["purge"], ["acpid"])
        reasons = got["held"]["mariadb-server-10.6"]
        self.assertTrue(any("mariadb-server replaced it" in r for r in reasons), reasons)
        self.assertTrue(
            any("names mariadb.service, which mariadb-server ships now" in r for r in reasons), reasons
        )

    def test_the_script_alone_holds_it_without_a_declared_successor(self):
        got = purge.plan(["old-db"], {}, {"old-db": MARIADB_POSTRM}, {}, UNITS)
        self.assertEqual(list(got["held"]), ["old-db"])

    def test_a_unit_that_only_runs_holds_it_too(self):
        units = {"mysql.service": {"active": True, "owners": []}}
        got = purge.plan(["old-db"], {}, {"old-db": MARIADB_POSTRM}, {}, units)
        self.assertIn("names mysql.service, which the host runs now", got["held"]["old-db"][0])

    def test_leftovers_nothing_took_over_are_purged(self):
        # Desktop leftovers and an old kernel: scripts naming only their own, gone units.
        removed = ["acpid", "linux-image-6.5.0-14-generic", "systemd-timesyncd", "network-manager"]
        got = self.plan(
            removed,
            {
                "acpid": ACPID_POSTRM,
                "systemd-timesyncd": "deb-systemd-helper purge 'systemd-timesyncd.service'\n",
            },
        )
        self.assertEqual(got, {"purge": sorted(removed), "held": {}})

    def test_a_shared_configuration_file_holds_it(self):
        got = self.plan(["old"], conffiles={"old": {"/etc/default/x": ["new"], "/etc/old.conf": []}})
        self.assertEqual(got["held"], {"old": ["its configuration file /etc/default/x is also new's"]})

    def test_a_person_clears_a_held_package_by_name(self):
        scripts = {"mariadb-server-10.6": MARIADB_POSTRM}
        got = self.plan(
            ["mariadb-server-10.6", "mariadb-client-10.6"], scripts, reviewed=["mariadb-server-10.6"]
        )
        self.assertEqual(got["purge"], ["mariadb-server-10.6"])
        self.assertEqual(list(got["held"]), ["mariadb-client-10.6"])


class Kept(unittest.TestCase):
    LISTING = "default.target\n● ├─mariadb.service\n  │ ├─system.slice\n  ○ nfs-server.service\n  ssh.socket\n  basic.target\n    fstrim.timer\n  -.mount\n"
    SHOW = (
        "Id=mariadb.service\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nJob=\n\n"
        "Id=nfs-server.service\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\n\n"
        "Id=ssh.socket\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\n\n"
        "Id=fwupd.service\nLoadState=loaded\nActiveState=active\nUnitFileState=static\n\n"
        "Id=dmesg.service\nLoadState=loaded\nActiveState=inactive\nUnitFileState=enabled\n"
    )

    def after(self, **changed):
        shown = guard.parse(self.SHOW)
        for name, fields in changed.items():
            shown[name.replace("_", ".")] = {**shown.get(name.replace("_", "."), {}), **fields}
        return shown

    def test_the_units_of_a_dependency_listing(self):
        self.assertEqual(
            guard.wanted(self.LISTING),
            ["fstrim.timer", "mariadb.service", "nfs-server.service", "ssh.socket"],
        )

    def test_only_what_runs_now_is_watched(self):
        before = guard.watched(guard.parse(self.SHOW))
        self.assertEqual(
            sorted(before), ["fwupd.service", "mariadb.service", "nfs-server.service", "ssh.socket"]
        )
        self.assertEqual(before["mariadb.service"], {"enabled": "enabled"})

    def test_the_incident_a_unit_still_on_the_host_stopped(self):
        before = guard.watched(guard.parse(self.SHOW))
        stopped, disabled = guard.lost(before, self.after(mariadb_service={"ActiveState": "inactive"}))
        self.assertEqual((stopped, disabled), ({"mariadb.service": "inactive"}, []))

    def test_a_unit_gone_with_its_package_is_the_removals_own(self):
        before = guard.watched(guard.parse(self.SHOW))
        gone = {
            "Id": "fwupd.service",
            "LoadState": "not-found",
            "ActiveState": "inactive",
            "UnitFileState": "",
        }
        self.assertEqual(guard.lost(before, self.after(fwupd_service=gone)), ({}, []))
        # systemctl show answers nothing for it at all: the same.
        shown = self.after()
        del shown["fwupd.service"]
        self.assertEqual(guard.lost(before, shown), ({}, []))

    def test_a_unit_restarting_is_waited_for_not_counted(self):
        before = guard.watched(guard.parse(self.SHOW))
        shown = self.after(mariadb_service={"ActiveState": "activating"})
        self.assertEqual(guard.moving(before, shown), ["mariadb.service"])
        self.assertEqual(guard.lost(before, shown), ({}, []))

    def test_a_unit_with_a_start_job_queued_is_on_its_way(self):
        """On a new boot what is ordered later is inactive with a job queued: not lost."""
        before = guard.watched(guard.parse(self.SHOW))
        shown = self.after(mariadb_service={"ActiveState": "inactive", "Job": "311"})
        self.assertEqual(guard.moving(before, shown), ["mariadb.service"])
        self.assertEqual(guard.lost(before, shown), ({}, []))
        self.assertEqual(guard.lost(before, self.after(mariadb_service={"ActiveState": "inactive", "Job": ""}))[0],
                         {"mariadb.service": "inactive"})  # fmt: skip

    def test_a_unit_no_longer_enabled_or_masked(self):
        before = guard.watched(guard.parse(self.SHOW))
        shown = self.after(
            mariadb_service={"UnitFileState": "disabled"},
            ssh_socket={"LoadState": "masked", "ActiveState": "inactive", "UnitFileState": "masked"},
        )
        self.assertEqual(guard.lost(before, shown), ({"ssh.socket": "masked"}, ["mariadb.service"]))

    def test_a_static_unit_is_never_said_to_be_disabled(self):
        before = guard.watched(guard.parse(self.SHOW))
        self.assertEqual(
            guard.lost(before, self.after(fwupd_service={"UnitFileState": "disabled"})), ({}, [])
        )


class Failed(Exception):
    pass


class Done(Exception):
    pass


class FakeModule:
    """What the modules use of AnsibleModule."""

    def __init__(self, **params):
        self.params, self.check_mode = params, False

    def fail_json(self, **result):
        raise Failed(result["msg"])

    def exit_json(self, **result):
        raise Done(result)


class ReadsTheHost(unittest.TestCase):
    """purge_plan against a dpkg database and a systemctl of the incident's shape."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.root)
        (self.root / "info").mkdir()
        (self.root / "info" / "mariadb-server-10.6.postrm").write_text(MARIADB_POSTRM)
        (self.root / "info" / "acpid.postrm").write_text(ACPID_POSTRM)
        fakes = self.root / "bin"
        fakes.mkdir()
        self.fake(
            fakes / "dpkg-query",
            r"""
case "$1 $2" in
  "-W -f")
    case "$3" in
      *Status-Abbrev*)
        printf 'ii \tmariadb-server\tmariadb-server-10.5 (<< 1:10.11), mariadb-server-10.6\t\tvirtual-mysql-server\n'
        printf 'rc \tmariadb-server-10.6\t\t\t\n'
        printf 'rc \tacpid\t\t\t\n'
        printf 'ii \tapache2\t\t\t\n'
        printf 'un \tmariadb-test\t\t\t\n' ;;
      *Conffiles*)
        printf 'mariadb-server-10.6\n\n /etc/init.d/mariadb 0123\n /etc/mysql/old.cnf 4567 obsolete\nacpid\n\n /etc/init.d/acpid 89ab\n' ;;
    esac ;;
  "-S "*)
    shift
    for p in "$@"; do
      case "$p" in
        /etc/init.d/mariadb) echo "mariadb-server-10.6, mariadb-server: $p" ;;
        /usr/lib/systemd/system/mariadb.service) echo "mariadb-server: $p" ;;
        /etc/init.d/acpid) echo "acpid: $p" ;;
        /etc/mysql/old.cnf) echo "mariadb-server-10.6: $p" ;;
        *) echo "dpkg-query: no path found matching pattern $p" >&2 ;;
      esac
    done ;;
esac
""",
        )
        self.fake(
            fakes / "systemctl",
            r"""
for u in "$@"; do
  case "$u" in
    mariadb.service) printf 'Id=%s\nLoadState=loaded\nActiveState=active\nFragmentPath=/lib/systemd/system/mariadb.service\nSourcePath=\n\n' "$u" ;;
    acpid.service) printf 'Id=%s\nLoadState=loaded\nActiveState=inactive\nFragmentPath=/run/systemd/generator.late/acpid.service\nSourcePath=/etc/init.d/acpid\n\n' "$u" ;;
    *.service|*.socket|*.path) printf 'Id=%s\nLoadState=not-found\nActiveState=inactive\nFragmentPath=\nSourcePath=\n\n' "$u" ;;
  esac
done
""",
        )
        path = os.environ["PATH"]
        os.environ["PATH"] = sandbox_path(fakes, ["sh"])
        self.addCleanup(os.environ.__setitem__, "PATH", path)

    @staticmethod
    def fake(path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def test_the_removed_database_package_is_held_and_the_leftover_purged(self):
        m = FakeModule(reviewed=[], admindir=str(self.root))
        removed, installed = plan_module.packages(m)
        self.assertEqual(removed, ["mariadb-server-10.6", "acpid"])
        self.assertEqual(sorted(installed), ["apache2", "mariadb-server"])
        scripts = {name: plan_module.script(str(self.root), name) for name in removed}
        named = sorted({u for text in scripts.values() for u in purge.script_units(text)})
        units = plan_module.units(m, named, installed)
        # The unit's file is found under either spelling of a merged /usr.
        self.assertEqual(units["mariadb.service"], {"active": True, "owners": ["mariadb-server"]})
        self.assertEqual(units["acpid.service"], {"active": False, "owners": []})
        conffiles = plan_module.conffiles(m, removed, installed)
        self.assertEqual(
            conffiles["mariadb-server-10.6"],
            {"/etc/init.d/mariadb": ["mariadb-server"], "/etc/mysql/old.cnf": []},
        )
        got = purge.plan(removed, installed, scripts, conffiles, units)
        self.assertEqual(got["purge"], ["acpid"])
        self.assertEqual(len(got["held"]["mariadb-server-10.6"]), 3, got["held"])


class Verifies(unittest.TestCase):
    """unit_guard verify against a systemctl that shows the database stopped."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.root)
        fakes = self.root / "bin"
        fakes.mkdir()
        ReadsTheHost.fake(
            fakes / "systemctl",
            f"""
log={self.root}/calls
shift  # --no-pager
case "$1" in
  show)
    state=inactive; [ -e {self.root}/started ] && state=active
    printf 'Id=mariadb.service\nLoadState=loaded\nActiveState=%s\nUnitFileState=enabled\n\n' "$state"
    printf 'Id=fwupd.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n' ;;
  start) echo "$@" >> "$log"; : > {self.root}/started ;;
  *) echo "$@" >> "$log" ;;
esac
""",
        )
        path = os.environ["PATH"]
        os.environ["PATH"] = sandbox_path(fakes, ["sh"])
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        self.before = {"mariadb.service": {"enabled": "enabled"}, "fwupd.service": {"enabled": "enabled"}}

    def module(self, check=False):
        m = FakeModule(state="verify", before=self.before, change="removing mariadb-server-10.6, fwupd",
                       target="default.target", settle=0)  # fmt: skip
        m.check_mode = check
        return m

    def test_a_stopped_unit_is_started_again_and_the_task_fails_naming_it(self):
        with self.assertRaises(Failed) as failed:
            guard_module.verify(self.module())
        said = str(failed.exception)
        self.assertIn("mariadb.service was running and was inactive: started again", said)
        self.assertIn("removing mariadb-server-10.6, fwupd", said)
        self.assertNotIn("fwupd.service", said, "gone with its package")
        self.assertEqual((self.root / "calls").read_text(), "start mariadb.service\n")

    def test_a_preview_starts_nothing(self):
        with self.assertRaises(Failed):
            guard_module.verify(self.module(check=True))
        self.assertFalse((self.root / "calls").exists())

    def test_nothing_lost_passes(self):
        (self.root / "started").write_text("")
        with self.assertRaises(Done) as done:
            guard_module.verify(self.module())
        self.assertEqual(done.exception.args[0], {"changed": False, "stopped": {}, "disabled": []})


def includes(task, name):
    """Whether TASK includes roles/host_baseline's task file NAME (units_before,
    units_after), from inside the role or from another one."""
    module_name, args = module(task)
    if module_name == "include_tasks":
        return str(args.get("_raw_params") or args.get("file") or "") == f"{name}.yml"
    return (
        module_name == "include_role"
        and args.get("name") == "host_baseline"
        and args.get("tasks_from") == name
    )


class EveryRemovalIsHeld(unittest.TestCase):
    """Each task that removes or purges packages, or upgrades them all, sits in a block
    that reads the host's units first (units_before.yml) and verifies them in its always
    (units_after.yml), so no such path lacks the guard; a reboot by Ansible has the
    reading before it and the verification after it."""

    REMOVES = (
        "dpkg --purge",
        "apt-get purge",
        "apt-get remove",
        "apt-get autoremove",
        "apt-get -y autoremove",
    )

    def removing(self, task):
        name, args = module(task)
        if name in ("apt", "dnf", "yum", "package") and args.get("state") == "absent":
            return True
        if name in ("command", "shell", "change_command", "change_shell"):
            argv = args.get("argv")
            line = (
                " ".join(map(str, argv))
                if isinstance(argv, list)
                else str(argv or args.get("cmd") or args.get("_raw_params") or "")
            )
            line = line.replace("'", "").replace(",", "").replace("[", "").replace("]", "")
            # apt's options before the operation (deepops_apt_mark: -o NAME ~ =ROLE) say nothing of it.
            line = re.sub(r" -o \S+( ~ \S+)?", "", line)
            if any(word in line for word in ("dpkg --purge", "apt-get purge", "apt-get remove")) or (
                "autoremove" in line
                and " -s" not in line
                and "--simulate" not in line
                and "_simulation" not in line
            ):
                return True
            if "deepops-upgrade" in line or "_os_updates_upgrade_command" in line or "dist-upgrade" in line:
                return "-s " not in line  # the full upgrade, not its simulation
        if name in ("apt", "dnf", "yum", "package") and (
            args.get("state") == "latest" or args.get("upgrade")
        ):
            return args.get("name") in ("*", ["*"]) or bool(args.get("upgrade"))
        return False

    def test_every_removal_has_the_guard_around_it(self):
        seen, offenders = 0, []

        def walk(items, guarded):
            nonlocal seen
            for task in items or []:
                if not isinstance(task, dict):
                    continue
                if "block" in task:
                    inner = [t for t in task["block"] if isinstance(t, dict) and "block" not in t]
                    after = [t for t in task.get("always") or [] if isinstance(t, dict)]
                    held = any(includes(t, "units_before") for t in inner) and any(
                        includes(t, "units_after") for t in after
                    )
                    walk(task["block"], guarded or held)
                    walk(task.get("rescue"), guarded)
                    walk(task.get("always"), guarded)
                elif self.removing(task):
                    seen += 1
                    if not guarded:
                        offenders.append(task.get("name"))

        for path in ansible_files():
            data = yaml.safe_load(path.read_text())
            if isinstance(data, list):
                for play in data:
                    if isinstance(play, dict) and "hosts" in play:
                        for key in ("pre_tasks", "tasks", "post_tasks", "handlers"):
                            walk(play.get(key), False)
                if not any(isinstance(p, dict) and "hosts" in p for p in data):
                    walk(data, False)
        self.assertGreaterEqual(seen, 3, "the removal by package, by apt-get and the dpkg purge")
        self.assertEqual(
            offenders, [], "a removal sits in a block with unit_guard snapshot first and verify in always"
        )

    def test_the_purge_of_removed_packages_runs_under_the_hold_on_services(self):
        """A removed package has no service of its own: no script of its purge may start,
        stop or restart one (roles/quiet_install), and the hold goes whatever happened."""
        doc = yaml.safe_load((ROOT / "roles/host_baseline/tasks/purge_removed.yml").read_text())
        block = next(t for t in doc if "block" in t)
        names = [t["name"] for t in block["block"]]
        self.assertLess(
            names.index("Hold every service where it is for the purge"), names.index("Purge them")
        )
        self.assertEqual(block["block"][names.index("Purge them")]["change_command"]["argv"],
                         "{{ ['dpkg', '--purge'] + host_baseline_purge.purge }}", "only what the plan cleared")  # fmt: skip
        after = [t["name"] for t in block["always"]]
        self.assertEqual(
            after, ["Let services start again", "Refuse a purge that left a unit of the host down"]
        )

    def test_only_the_two_task_files_use_the_module(self):
        """One way in: a role holds a change through units_before.yml and units_after.yml."""
        users = [
            path.relative_to(ROOT).as_posix()
            for path in ansible_files()
            for task in tasks(path)
            if module(task)[0] == "unit_guard"
        ]
        self.assertEqual(
            sorted(users),
            ["roles/host_baseline/tasks/units_after.yml", "roles/host_baseline/tasks/units_before.yml"],
        )

    def test_a_reboot_by_ansible_reads_the_units_before_and_verifies_after(self):
        """What the host kept up before a reboot must be up after it, or the play stops
        before it returns the node."""
        seen = 0
        for path in ansible_files():
            flat = list(tasks(path))
            for i, task in enumerate(flat):
                if module(task)[0] != "reboot":
                    continue
                seen += 1
                self.assertTrue(any(includes(t, "units_before") for t in flat[:i]), path)
                self.assertTrue(any(includes(t, "units_after") for t in flat[i + 1 :]), path)
        self.assertGreaterEqual(seen, 1)

    def test_the_walker_sees_what_the_repository_walks(self):
        self.assertTrue(any(True for _ in tasks(ROOT / "roles/host_baseline/tasks/absent.yml")))


if __name__ == "__main__":
    unittest.main()
