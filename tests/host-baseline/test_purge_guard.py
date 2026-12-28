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
    def units(self, text, argument="purge"):
        return sorted(
            {t for a in purge.actions(text, argument, "pkg") if a["kind"] == "unit" for t in a["targets"]}
        )

    def test_the_units_a_postrm_acts_on(self):
        self.assertEqual(self.units(MARIADB_POSTRM), ["mariadb.service", "mysql.service"])
        self.assertEqual(self.units(ACPID_POSTRM), ["acpid.path", "acpid.service", "acpid.socket"])

    def test_a_name_in_a_variable_is_not_known(self):
        found = purge.actions('invoke-rc.d "$NAME" stop\nsystemctl stop ${UNIT}.service\n', "purge", "pkg")
        self.assertEqual([a["kind"] for a in found], ["unknown", "unknown"])
        self.assertEqual(purge.actions("", "purge", "pkg"), [])


def facts(units=None, paths=None, conffiles=None, running=()):
    return {"units": units if units is not None else UNITS, "paths": paths or {}, "conffiles": conffiles or {},
            "running": list(running)}  # fmt: skip


class Plan(unittest.TestCase):
    def plan(self, removed, scripts=None, conffiles=None, reviewed=()):
        scripts = {n: {"postrm": t} for n, t in (scripts or {}).items()}
        return purge.plan(removed, [], INSTALLED, scripts, facts(conffiles=conffiles), reviewed)

    def test_the_incident_is_held_with_its_reasons(self):
        got = self.plan(
            ["mariadb-server-10.6", "acpid"], {"mariadb-server-10.6": MARIADB_POSTRM, "acpid": ACPID_POSTRM}
        )
        self.assertEqual(got["purge"], ["acpid"])
        reasons = got["held"]["mariadb-server-10.6"]
        self.assertTrue(any("mariadb-server replaced it" in r for r in reasons), reasons)
        self.assertTrue(
            any("acts on mariadb.service, which mariadb-server ships" in r for r in reasons), reasons
        )

    def test_the_script_alone_holds_it_without_a_declared_successor(self):
        got = purge.plan(["old-db"], [], {}, {"old-db": {"postrm": MARIADB_POSTRM}}, facts())
        self.assertEqual(list(got["held"]), ["old-db"])

    def test_a_unit_that_only_runs_holds_it_too(self):
        units = {"mysql.service": {"active": True, "owners": []}}
        got = purge.plan(["old-db"], [], {}, {"old-db": {"postrm": MARIADB_POSTRM}}, facts(units))
        self.assertTrue(any("acts on mysql.service, which runs and is not its own" in r
                            for r in got["held"]["old-db"]), got)  # fmt: skip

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
        self.assertEqual(got, {"purge": sorted(removed), "held": {}, "refused": {}, "unjudged": {}})

    def test_a_shared_configuration_file_holds_it(self):
        got = self.plan(["old"], conffiles={"old": {"/etc/default/x": ["new"], "/etc/old.conf": []}})
        self.assertEqual(got["held"], {"old": ["its configuration file /etc/default/x is also new's"]})

    def test_a_configuration_file_a_staying_component_writes_holds_the_purge(self):
        # nvidia-docker2 lists /etc/docker/daemon.json, which roles/docker writes: dpkg's
        # purge would delete it from Docker, which stays.
        found = facts(conffiles={"nvidia-docker2": {"/etc/docker/daemon.json": []}})
        found["kept"] = {"/etc/docker/daemon.json": ["docker"]}
        got = purge.plan(["nvidia-docker2"], [], INSTALLED, {}, found)
        self.assertEqual(
            got["held"],
            {
                "nvidia-docker2": [
                    "its configuration file /etc/docker/daemon.json is written by docker, which stays"
                ]
            },
        )
        self.assertEqual(
            purge.plan(["nvidia-docker2"], [], INSTALLED, {}, facts(conffiles=found["conffiles"]))["purge"],
            ["nvidia-docker2"],
        )

    def test_a_person_clears_a_held_package_by_name(self):
        scripts = {"mariadb-server-10.6": MARIADB_POSTRM}
        got = self.plan(
            ["mariadb-server-10.6", "mariadb-client-10.6"], scripts, reviewed=["mariadb-server-10.6"]
        )
        self.assertEqual(got["purge"], ["mariadb-server-10.6"])
        self.assertEqual(list(got["held"]), ["mariadb-client-10.6"])

    def test_a_removal_is_refused_only_on_what_stays(self):
        """An installed package's own unit is its prerm's to stop; another's is refused,
        and what cannot be read goes on, said."""
        installed = {"web": {}, "portal": {}, "tool": {}}
        units = {
            "web.service": {"active": True, "owners": ["web"]},
            "portal.service": {"active": True, "owners": ["portal"]},
        }
        scripts = {
            "portal": {"prerm": "deb-systemd-invoke stop portal.service\n",
                       "postrm": "systemctl try-restart web.service\n"},
            "tool": {"prerm": "/opt/tool/bin/cleanup --all\n"},
        }  # fmt: skip
        got = purge.plan(["portal", "tool"], ["portal", "tool"], installed, scripts, facts(units))
        self.assertEqual(list(got["refused"]), ["portal"])
        self.assertIn("acts on web.service, which web ships", got["refused"]["portal"][0])
        self.assertEqual(list(got["unjudged"]), ["tool"])
        self.assertEqual(got["purge"], ["tool"])

    def test_the_callers_own_unit_its_scripts_stop_is_no_refusal(self):
        """A driver switch: the old driver's prerm stops the persistence daemon, whose unit
        file is the driver role's, no package's. Refused when nobody owns it; cleared when
        the role that asks names it (it starts it again once the new driver runs)."""
        prerm = "/bin/systemctl stop --no-block nvidia-persistenced || true\n"
        units = {"nvidia-persistenced.service": {"active": True, "owners": []}}
        scripts = {"nvidia-compute-utils-580-server": {"prerm": prerm}}
        names = ["nvidia-compute-utils-580-server"]
        installed = {names[0]: {}}
        got = purge.plan(names, names, installed, scripts, facts(units))
        self.assertIn("runs and is not its own", got["refused"][names[0]][0])
        got = purge.plan(
            names, names, installed, scripts, facts(units), callers=["nvidia-persistenced.service"]
        )
        self.assertEqual((got["refused"], got["purge"]), ({}, names))


class Kept(unittest.TestCase):
    LISTING = "default.target\n● ├─mariadb.service\n  │ ├─system.slice\n  ○ nfs-server.service\n  ssh.socket\n  basic.target\n    fstrim.timer\n  -.mount\n  home.mount\n"
    SHOW = (
        "Id=mariadb.service\nNames=mariadb.service mysql.service\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nJob=\nInvocationID=a1\n\n"
        "Id=nfs-server.service\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nInvocationID=b1\n\n"
        "Id=ssh.socket\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nTriggers=ssh.service\n\n"
        "Id=ssh.service\nLoadState=loaded\nActiveState=active\nUnitFileState=disabled\nTriggeredBy=ssh.socket\nInvocationID=c1\n\n"
        "Id=polkit.service\nLoadState=loaded\nActiveState=active\nUnitFileState=static\nBusName=org.freedesktop.PolicyKit1\n\n"
        "Id=fwupd.service\nLoadState=loaded\nActiveState=active\nUnitFileState=static\n\n"
        "Id=dmesg.service\nLoadState=loaded\nActiveState=inactive\nUnitFileState=enabled\n\n"
        "Id=user@1000.service\nLoadState=loaded\nActiveState=active\nSlice=user-1000.slice\n\n"
        "Id=run-user-1000.mount\nLoadState=loaded\nActiveState=active\nSourcePath=/proc/self/mountinfo\n\n"
        "Id=home.mount\nLoadState=loaded\nActiveState=active\nFragmentPath=/run/systemd/generator/home.mount\nSourcePath=/etc/fstab\n\n"
        "Id=run-r1.scope\nLoadState=loaded\nActiveState=active\nTransient=yes\n"
    )
    BUSES = ["org.freedesktop.PolicyKit1"]

    def before(self, own=()):
        return guard.watched(guard.parse(self.SHOW), guard.wanted(self.LISTING, guard.KINDS), own)

    def after(self, **changed):
        shown = guard.parse(self.SHOW)
        for name, fields in changed.items():
            name = name.replace("__", "@").replace("_", ".")
            shown[name] = {**shown.get(name, {}), **fields}
        return shown

    def judge(self, shown, rebooted=False):
        return guard.judge(self.before(), shown, rebooted, self.BUSES)

    def test_the_units_of_a_dependency_listing(self):
        self.assertEqual(
            guard.wanted(self.LISTING),
            ["fstrim.timer", "mariadb.service", "nfs-server.service", "ssh.socket"],
        )
        self.assertIn("home.mount", guard.wanted(self.LISTING, guard.KINDS))

    def test_every_running_unit_is_watched_but_sessions_transients_and_unowned_mounts(self):
        before = self.before()
        self.assertEqual(sorted(before), ["fwupd.service", "home.mount", "mariadb.service", "nfs-server.service",
                                          "polkit.service", "ssh.service", "ssh.socket"])  # fmt: skip
        self.assertEqual(before["mariadb.service"], {"enabled": "enabled", "invocation": "a1", "boot": True})
        self.assertFalse(before["ssh.service"]["boot"], "started by its socket, not by the boot")

    def test_the_changes_own_units_are_not_watched_by_any_name(self):
        self.assertNotIn("mariadb.service", self.before(own=["mysql.service"]))

    def test_a_unit_that_stops_with_the_changes_own_goes_with_it(self):
        """A driver switch: the power cap is PartOf the persistence daemon the switch
        stops, so systemd stops it too, and the guard counted it as left down (2026-12-21).
        Requires= and BindsTo= stop a unit the same way; through a chain too."""
        show = (
            "Id=nvidia-persistenced.service\nLoadState=loaded\nActiveState=active\n\n"
            "Id=nvidia-power-limit.service\nLoadState=loaded\nActiveState=active\nPartOf=nvidia-persistenced.service\n\n"
            "Id=cap-report.service\nLoadState=loaded\nActiveState=active\nBindsTo=nvidia-power-limit.service\n\n"
            "Id=other.service\nLoadState=loaded\nActiveState=active\nAfter=nvidia-persistenced.service\n"
        )
        got = guard.watched(guard.parse(show), (), ["nvidia-persistenced.service"])
        self.assertEqual(sorted(got), ["other.service"])

    def test_the_incident_a_unit_still_on_the_host_stopped(self):
        got = self.judge(self.after(mariadb_service={"ActiveState": "inactive"}))
        self.assertEqual((got["stopped"], got["disabled"]), ({"mariadb.service": "inactive"}, []))

    def test_a_service_its_socket_started_is_watched_and_starts_again_on_demand(self):
        got = self.judge(self.after(ssh_service={"ActiveState": "inactive"}))
        self.assertEqual((got["stopped"], got["on_demand"]), ({}, ["ssh.service"]))
        got = self.judge(
            self.after(ssh_service={"ActiveState": "inactive"}, ssh_socket={"ActiveState": "inactive"})
        )
        self.assertEqual(got["stopped"], {"ssh.service": "inactive", "ssh.socket": "inactive"})
        got = self.judge(self.after(ssh_service={"ActiveState": "failed"}))
        self.assertEqual(got["stopped"], {"ssh.service": "failed"}, "failed is a fault whatever triggers it")

    def test_a_bus_activated_service_starts_again_on_demand(self):
        got = self.judge(self.after(polkit_service={"ActiveState": "inactive"}))
        self.assertEqual((got["stopped"], got["on_demand"]), ({}, ["polkit.service"]))
        got = guard.judge(self.before(), self.after(polkit_service={"ActiveState": "inactive"}), False, [])
        self.assertEqual(got["stopped"], {"polkit.service": "inactive"}, "no activation file: left down")

    def test_a_unit_restarted_meanwhile_is_said_not_refused(self):
        got = self.judge(self.after(mariadb_service={"InvocationID": "a2"}))
        self.assertEqual((got["stopped"], got["restarted"]), ({}, ["mariadb.service"]))

    def test_after_a_reboot_only_the_boots_units_are_expected_and_none_restarted(self):
        shown = self.after(mariadb_service={"InvocationID": "a2"}, ssh_service={"ActiveState": "inactive"},
                           polkit_service={"ActiveState": "inactive"}, fwupd_service={"ActiveState": "inactive"})  # fmt: skip
        got = self.judge(shown, rebooted=True)
        self.assertEqual(
            got, {"stopped": {}, "disabled": [], "restarted": [], "on_demand": [], "not_due": []}
        )
        # A snapshot written before the boot mark was kept holds only the boot's units.
        old = {"mariadb.service": {"enabled": "enabled"}}
        self.assertEqual(guard.judge(old, self.after(mariadb_service={"ActiveState": "inactive"}), True)["stopped"],
                         {"mariadb.service": "inactive"})  # fmt: skip

    def test_a_unit_gone_with_its_package_is_the_removals_own(self):
        gone = {
            "Id": "fwupd.service",
            "LoadState": "not-found",
            "ActiveState": "inactive",
            "UnitFileState": "",
        }
        self.assertEqual(self.judge(self.after(fwupd_service=gone))["stopped"], {})
        shown = self.after()
        del shown["fwupd.service"]
        self.assertEqual(self.judge(shown)["stopped"], {})

    def test_a_unit_restarting_is_waited_for_not_counted(self):
        shown = self.after(mariadb_service={"ActiveState": "activating"})
        self.assertEqual(guard.moving(self.before(), shown), ["mariadb.service"])
        self.assertEqual(self.judge(shown)["stopped"], {})

    def test_a_unit_with_a_start_job_queued_is_on_its_way(self):
        """On a new boot what is ordered later is inactive with a job queued: not lost."""
        shown = self.after(mariadb_service={"ActiveState": "inactive", "Job": "311"})
        self.assertEqual(guard.moving(self.before(), shown), ["mariadb.service"])
        self.assertEqual(self.judge(shown)["stopped"], {})
        self.assertEqual(self.judge(self.after(mariadb_service={"ActiveState": "inactive", "Job": ""}))["stopped"],
                         {"mariadb.service": "inactive"})  # fmt: skip

    def test_a_unit_no_longer_enabled_or_masked(self):
        got = self.judge(self.after(
            mariadb_service={"UnitFileState": "disabled"},
            ssh_socket={"LoadState": "masked", "ActiveState": "inactive", "UnitFileState": "masked"},
        ))  # fmt: skip
        self.assertEqual((got["stopped"], got["disabled"]), ({"ssh.socket": "masked"}, ["mariadb.service"]))

    def test_a_static_unit_is_never_said_to_be_disabled(self):
        self.assertEqual(self.judge(self.after(fwupd_service={"UnitFileState": "disabled"}))["disabled"], [])

    def test_a_packages_units_from_its_file_list(self):
        listing = "/.\n/usr/lib/systemd/system/x.service\n/lib/systemd/system/x.socket\n/etc/init.d/x-old\n/usr/share/doc/x\n"
        self.assertEqual(guard.package_units(listing), ["x-old.service", "x.service", "x.socket"])


class Failed(Exception):
    pass


class Done(Exception):
    pass


class FakeModule:
    """What the modules use of AnsibleModule."""

    def __init__(self, **params):
        self.params, self.check_mode, self.warnings = params, False, []

    def warn(self, text):
        self.warnings.append(text)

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
case "$1" in --admindir=*) shift ;; esac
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
    mariadb.service|mysql.service) printf 'Id=mariadb.service\nNames=mariadb.service mysql.service\nLoadState=loaded\nActiveState=active\nFragmentPath=/lib/systemd/system/mariadb.service\nSourcePath=\n\n' ;;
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
        m = FakeModule(reviewed=[], admindir=str(self.root), root="/")
        removed, installed = plan_module.packages(m)
        self.assertEqual(removed, ["mariadb-server-10.6", "acpid"])
        self.assertEqual(sorted(installed), ["apache2", "mariadb-server"])
        self.assertEqual(plan_module.script(str(self.root), "acpid", "postrm"), ACPID_POSTRM)
        units = plan_module.units(m, ["acpid.service", "mariadb.service", "mysql.service"])
        # The unit's file is found under either spelling of a merged /usr; an alias
        # answers for the unit it names.
        self.assertEqual(units["mariadb.service"], {"active": True, "owners": ["mariadb-server"]})
        self.assertEqual(units["mysql.service"], units["mariadb.service"])
        self.assertEqual(units["acpid.service"], {"active": False, "owners": ["acpid"]})
        conffiles = plan_module.conffiles(m, removed)
        self.assertEqual(
            conffiles["mariadb-server-10.6"],
            {"/etc/init.d/mariadb": ["mariadb-server"], "/etc/mysql/old.cnf": []},
        )
        got = plan_module.judged(m, removed, [], installed, [])
        self.assertEqual(got["purge"], ["acpid"])
        reasons = got["held"]["mariadb-server-10.6"]
        self.assertTrue(any("replaced it" in r for r in reasons), reasons)
        self.assertTrue(
            any("acts on mariadb.service, which mariadb-server ships" in r for r in reasons), reasons
        )
        self.assertTrue(any("/etc/init.d/mariadb is also mariadb-server's" in r for r in reasons), reasons)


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
    inv=a1; [ -e {self.root}/invocation ] && read -r inv < {self.root}/invocation
    printf 'Id=mariadb.service\nLoadState=loaded\nActiveState=%s\nUnitFileState=enabled\nInvocationID=%s\n\n' "$state" "$inv"
    printf 'Id=fwupd.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n' ;;
  list-units) [ -e {self.root}/failed ] && printf 'web.service not-found failed failed web.service\\nown.service loaded failed failed Own\\n'; : ;;
  start) echo "$@" >> "$log"; : > {self.root}/started ;;
  *) echo "$@" >> "$log" ;;
esac
""",
        )
        path = os.environ["PATH"]
        os.environ["PATH"] = sandbox_path(fakes, ["sh"])
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        self.before = {"mariadb.service": {"enabled": "enabled", "invocation": "a1", "boot": True},
                       "fwupd.service": {"enabled": "enabled", "invocation": "f1", "boot": True}}  # fmt: skip

    def module(self, check=False, boot_id=""):
        m = FakeModule(state="verify", before=self.before, change="removing mariadb-server-10.6, fwupd",
                       boot_id=boot_id, settle=0)  # fmt: skip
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
        self.assertEqual(done.exception.args[0],
                         {"changed": False, "stopped": {}, "disabled": [], "restarted": [], "on_demand": []})  # fmt: skip

    def test_a_failed_unit_gone_with_its_package_leaves_systemds_list(self):
        # 2026-12-13: apache2 and the portal's sign-in stayed listed as failed, not-found.
        (self.root / "started").write_text("")
        (self.root / "failed").write_text("")
        for check in (True, False):
            self.assertFalse((self.root / "calls").exists())
            with self.assertRaises(Done):
                guard_module.verify(self.module(check=check))
        self.assertEqual((self.root / "calls").read_text(), "reset-failed -- web.service\n")

    def test_a_restart_meanwhile_is_a_warning_not_a_failure(self):
        (self.root / "started").write_text("")
        (self.root / "invocation").write_text("a2\n")
        m = self.module()
        with self.assertRaises(Done) as done:
            guard_module.verify(m)
        self.assertEqual(done.exception.args[0]["restarted"], ["mariadb.service"])
        self.assertEqual(
            m.warnings, ["After removing mariadb-server-10.6, fwupd, restarted meanwhile: mariadb.service."]
        )

    def test_a_preview_blames_no_restart_on_a_change_it_did_not_make(self):
        (self.root / "started").write_text("")
        (self.root / "invocation").write_text("a2\n")
        m = self.module(check=True)
        with self.assertRaises(Done):
            guard_module.verify(m)
        self.assertEqual(m.warnings, [])

    def test_after_a_reboot_a_new_invocation_is_no_restart(self):
        (self.root / "started").write_text("")
        (self.root / "invocation").write_text("a2\n")
        m = self.module(boot_id="an-earlier-boot")
        with self.assertRaises(Done) as done:
            guard_module.verify(m)
        self.assertEqual((done.exception.args[0]["restarted"], m.warnings), ([], []))


def includes(task, name):
    """Whether TASK includes roles/host_baseline's task file NAME (units_before,
    units_after), from inside the role or from another one; or roles/maintenance's
    units_judged.yml (NAME units_judged), which verifies now or hands the reading from
    before an upgrade to the reboot that follows, which verifies it."""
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
        # Forced into check mode, a task only works out its transaction (dnf's plan of a
        # removal): it removes nothing.
        if task.get("check_mode") is True:
            return False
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
            # apt's options before the operation (deepops_package_mark: -o NAME ~ =ROLE) say nothing of it.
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

    # Task files whose removals their callers hold: each include of one must sit in a
    # held block itself.
    HELD_BY_CALLER = ("purge",)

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
                        includes(t, "units_after") or includes(t, "units_judged") for t in after
                    )
                    walk(task["block"], guarded or held)
                    walk(task.get("rescue"), guarded)
                    walk(task.get("always"), guarded)
                elif self.removing(task) or (here and any(includes(task, f) for f in self.HELD_BY_CALLER)):
                    seen += 1
                    if not guarded:
                        offenders.append(task.get("name"))

        for path in ansible_files():
            if path.relative_to(ROOT).as_posix() in [
                f"roles/host_baseline/tasks/{f}.yml" for f in self.HELD_BY_CALLER
            ]:
                continue
            here = path.relative_to(ROOT).as_posix().startswith("roles/host_baseline/")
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

    def test_the_purge_runs_under_the_hold_on_services(self):
        """A removed package has no service of its own: no script of its purge may start,
        stop or restart one (roles/quiet_install), and the hold goes whatever happened."""
        doc = yaml.safe_load((ROOT / "roles/host_baseline/tasks/purge.yml").read_text())
        block = next(t for t in doc if "block" in t)
        names = [t["name"] for t in block["block"]]
        self.assertLess(
            names.index("Hold every service where it is for the purge"), names.index("Purge them")
        )
        self.assertEqual(block["block"][names.index("Purge them")]["change_command"]["argv"],
                         "{{ ['dpkg', '--purge'] + host_baseline_purge.purge }}", "only what the plan cleared")  # fmt: skip
        self.assertEqual([t["name"] for t in block["always"]], ["Let services start again"])

    def test_one_way_to_purge_after_one_plan(self):
        """purge.yml is the only purge, and each caller plans first (purge_plan.yml) and
        holds it to the host's units; no task purges by apt (state absent with purge, or
        apt-get purge), which would run a postrm the plan never read."""
        callers = []
        for path in ansible_files():
            flat = list(tasks(path))
            for i, task in enumerate(flat):
                name, args = module(task)
                if name in ("apt", "package") and args.get("purge") not in (None, False, "false"):
                    self.fail(f"{path}: {task.get('name')} purges by apt")
                if name in ("command", "change_command", "shell", "change_shell"):
                    line = str(args.get("argv") or args.get("cmd") or args.get("_raw_params") or "")
                    if ("dpkg" in line and "--purge" in line) or ("apt-get" in line and "purge" in line
                                                                    and " -s" not in line and "'-s'" not in line):  # fmt: skip
                        self.assertEqual(path.relative_to(ROOT).as_posix(), "roles/host_baseline/tasks/purge.yml",
                                         task.get("name"))  # fmt: skip
                if includes(task, "purge") and path.relative_to(ROOT).as_posix().startswith(
                    "roles/host_baseline/"
                ):
                    callers.append(path.relative_to(ROOT).as_posix())
                    self.assertTrue(any(includes(t, "purge_plan") for t in flat[:i]), path)
        self.assertEqual(sorted(callers), ["roles/host_baseline/tasks/absent_remove.yml",
                                           "roles/host_baseline/tasks/purge_removed.yml"])  # fmt: skip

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
        self.assertTrue(any(True for _ in tasks(ROOT / "roles/host_baseline/tasks/absent_remove.yml")))


if __name__ == "__main__":
    unittest.main()
