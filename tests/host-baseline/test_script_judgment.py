"""plugins/module_utils/package_purge.py reads a maintainer script as the shell would run it
with one argument, and judges each command by an allow-list: what it does not know is not
proven, what touches what a staying package has is refused.

The scripts below are shaped after real ones on an Ubuntu 24.04 host (debhelper's
generated sections, a database server's purge, a kernel's)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import in_tree  # noqa: E402

in_tree.register_module_utils()
purge = sys.modules["ansible.module_utils.package_purge"]


def kinds(text, argument="purge", package="pkg", kind="postrm"):
    return [(a["kind"], a["targets"]) for a in purge.actions(text, argument, package, kind)]


class Reading(unittest.TestCase):
    def test_a_branch_on_the_argument_that_cannot_run_is_skipped(self):
        text = (
            'if [ "$1" = "remove" ] && [ -x "/etc/init.d/x" ]; then\n  chmod -x "/etc/init.d/x"\nfi\n'
            'if [ -z "${DPKG_ROOT:-}" ] && [ "$1" = "purge" ] ; then\n  update-rc.d x remove >/dev/null\nfi\n'
        )
        self.assertEqual(kinds(text), [("unit", ["x.service"])])
        self.assertEqual(kinds(text, "remove"), [("path", ["/etc/init.d/x"])])

    def test_a_case_takes_its_first_matching_arm_only(self):
        text = 'case "$1" in\n  purge)\n    rm -rf /var/lib/x\n  ;;\n  *)\n    pkill x\n  ;;\nesac\n'
        self.assertEqual(kinds(text), [("path", ["/var/lib/x"])])
        self.assertEqual(kinds(text, "remove"), [("unknown", [])])

    def test_a_function_is_read_where_it_is_called_with_its_arguments(self):
        text = 'clean() {\n  rm -f "/var/cache/$1"\n}\nnever() {\n  pkill -9 x\n}\nclean x-cache\n'
        self.assertEqual(kinds(text), [("path", ["/var/cache/x-cache"])])

    def test_variables_loops_and_word_splitting(self):
        text = (
            "version=6.8.0-1-generic\nFILES='a b'\nfor f in $FILES; do\n  rm -f /lib/modules/$version/$f\ndone\n"
            "for c in $UNSET; do\n  pkill $c\ndone\n"
        )
        self.assertEqual(kinds(text), [("path", ["/lib/modules/6.8.0-1-generic/a"]),
                                       ("path", ["/lib/modules/6.8.0-1-generic/b"])])  # fmt: skip

    def test_a_relative_path_is_from_the_root_dpkg_runs_scripts_in(self):
        self.assertEqual(kinds("for d in var/log/x; do rm -rf $d; done\n"), [("path", ["/var/log/x"])])

    def test_what_cannot_be_read_is_unknown(self):
        for text in (
            'rm -rf "$(ls)"\n',
            "$CMD stop\n",
            'X=$(cat f)\neval "$X"\n',
            "xargs rm -f\n",
            'while read h; do rm -f "$h"; done < list\n',
        ):
            with self.subTest(text=text):
                self.assertIn("unknown", [k for k, _t in kinds(text)])

    def test_a_command_substitution_is_read_too(self):
        self.assertEqual(kinds('if [ -n "$(pkill -0 x)" ]; then :; fi\n'), [("unknown", [])])

    def test_debhelpers_own_generated_sections(self):
        text = (
            "# Automatically added by dh_python3\nif command -v py3clean >/dev/null 2>&1; then\n"
            "\tpy3clean -p pkg\nelse\n\tdpkg -L pkg | sed -En -e '/^(.*)\\/(.+)\\.py$/s,,rm \"\\1/__pycache__/\\2\".*,e'\n"
            "fi\n# End automatically added section\n"
            '# Automatically added by dh_installsystemd/13\nif [ "$1" = "purge" ]; then\n'
            '\tif [ -x "/usr/bin/deb-systemd-helper" ]; then\n'
            "\t\tdeb-systemd-helper purge 'pkg.service' >/dev/null || true\n\tfi\nfi\n"
            "# End automatically added section\n"
            '# Automatically added by dh_installdebconf/13\nif [ "$1" = purge ] && [ -e /usr/share/debconf/confmodule ]; then\n'
            "\t. /usr/share/debconf/confmodule\n\tdb_purge\nfi\n# End automatically added section\n"
        )
        self.assertEqual(kinds(text, "remove", kind="prerm"), [])
        self.assertEqual(kinds(text), [("unit", ["pkg.service"])])

    def test_known_harmless_commands_and_the_kernels_hooks(self):
        text = (
            "set -e\necho x\nldconfig\ndepmod -a 6.8.0-1-generic\nucf --purge /etc/x.conf\nucfr --purge pkg /etc/x.conf\n"
            'dpkg-maintscript-helper rm_conffile /etc/x 1.0 -- "$@"\nrmdir /etc/x 2>/dev/null || true\n'
            "run-parts --report --arg=6.8.0-1-generic /etc/kernel/postrm.d\nsystemctl --system daemon-reload\n"
            "dpkg-divert --quiet --remove --no-rename --divert /x.usr-is-merged /x\n"
        )
        self.assertEqual(kinds(text), [])

    def test_never_known(self):
        for text, why in (
            ("pkill -u slurm slurmctld\n", "acts on a process"),
            ("killall x\n", "acts on a process"),
            ("start-stop-daemon --stop --name x\n", "stops a process by name"),
            (". /usr/share/apache2/apache2-maintscript-helper\n", "sources another file"),
            ("update-alternatives --remove-all editor\n", "other packages' alternatives"),
            ("run-parts /etc/cron.daily\n", "runs other scripts"),
            ("/usr/lib/pkg/helper cleanup\n", "runs helper"),
            ("dpkg-divert --package other --remove /x\n", ""),
            ("sed -i s/a/b/ /etc/nsswitch.conf\n", ""),
        ):
            with self.subTest(text=text):
                found = purge.actions(text, "purge", "pkg")
                self.assertEqual([a["kind"] for a in found], ["unknown"])
                self.assertIn(why, found[0]["why"])


CUPS = {"dir": "/etc/cups", "owners": ["cups", "cups-daemon"]}
FACTS = {
    "units": {
        "mariadb.service": {"active": True, "owners": ["mariadb-server"]},
        "mysql.service": {"active": True, "owners": ["mariadb-server"]},  # an alias of it
        "old.service": {"active": False, "owners": ["old-db"]},
    },
    "paths": {
        "/var/lib/mysql": {"exists": True, "owners": []},
        "/var/lib/old-db": {"exists": True, "owners": []},
        "/var/log/gone": {"exists": False, "owners": []},
        "/etc/shared/x.conf": {"exists": True, "owners": ["other"]},
        "/var/lib/mariadb-thing": {"exists": True, "owners": []},
        "/home/old-db": {"exists": True, "owners": []},
        "/usr/bin/old-db": {"exists": True, "owners": ["old-db"]},
        "/etc/cups/cupsd.conf": {"exists": True, "owners": [], "above": [CUPS]},
        "/etc/cups/ssl/server.key": {
            "exists": True,
            "owners": [],
            "above": [{"dir": "/etc/cups/ssl", "owners": ["cups-daemon"]}, CUPS],
        },
        "/etc/cups-both/x.conf": {
            "exists": True,
            "owners": [],
            "above": [{"dir": "/etc/cups-both", "owners": ["cups-daemon", "other"]}],
        },
        "/var/lib/printers": {
            "exists": True,
            "owners": [],
            "above": [
                {"dir": "/var/lib", "owners": ["cups-daemon"]},
                {"dir": "/var", "owners": ["cups-daemon"]},
            ],
        },
    },
    "running": ["old-db"],
}
STAYING = {"mariadb-server", "other"}


def verdict(text, name="old-db"):
    found = purge.actions(text, "purge", name)
    self_ = [purge.verdict(name, a, {name}, STAYING, FACTS) for a in found]
    return [v for v in self_ if v]


class Judging(unittest.TestCase):
    def test_a_unit_a_staying_package_ships_by_any_of_its_names(self):
        self.assertIn("which mariadb-server ships", verdict("invoke-rc.d mysql stop\n")[0][0])
        self.assertTrue(verdict("invoke-rc.d mysql stop\n")[0][1], "acts on what stays")
        self.assertEqual(verdict("deb-systemd-helper purge old.service\n"), [])

    def test_a_path_absent_its_own_or_named_after_it(self):
        self.assertEqual(verdict("rm -rf /var/log/gone /var/lib/old-db /usr/bin/old-db\n"), [])
        self.assertIn("not named after it", verdict("rm -rf /var/lib/mysql\n")[0][0])
        self.assertIn("which other lists", verdict("rm -f /etc/shared/x.conf\n")[0][0])
        self.assertIn("people keep their data", verdict("rm -rf /home/old-db\n")[0][0])

    def test_a_path_in_a_directory_only_the_packages_going_list_is_theirs(self):
        # cups-daemon's postrm removes /etc/cups/cupsd.conf, which no package lists and
        # whose stem libcups2 (staying) carries: /etc/cups is named after it, and dpkg
        # lists it for cups and cups-daemon alone, both going.
        rm = purge.actions("rm -f /etc/cups/cupsd.conf\n", "purge", "cups-daemon")
        own, staying = {"cups", "cups-daemon"}, {"libcups2", "other"}
        self.assertIsNone(
            purge.verdict("cups-daemon", rm[0] | {"targets": ["/etc/cups/cupsd.conf"]}, own, staying, FACTS)
        )
        self.assertIn(
            "not named after it",
            purge.verdict("cups-daemon", rm[0] | {"targets": ["/etc/cups-both/x.conf"]}, own, staying, FACTS)[
                0
            ],
        )
        # A directory dpkg lists for it alone, not named after it (/var/lib of a bare root).
        self.assertIn(
            "not named after it",
            purge.verdict("cups-daemon", rm[0] | {"targets": ["/var/lib/printers"]}, own, staying, FACTS)[0],
        )
        self.assertIn(
            "not named after it",
            purge.verdict(
                "cups-daemon", rm[0] | {"targets": ["/etc/cups/cupsd.conf"]}, {"cups-daemon"}, staying, FACTS
            )[0],
        )

    def test_a_name_a_staying_package_carries_too_proves_nothing(self):
        # mariadb-server-10.6 is named after mariadb-server, which stays and keeps data there.
        self.assertIn(
            "not named after it", verdict("rm -rf /var/lib/mariadb-thing\n", "mariadb-server-10.6")[0][0]
        )

    def test_a_user_named_after_it_that_runs_nothing(self):
        self.assertIn("runs processes", verdict("deluser --system old-db\n")[0][0])
        self.assertIn("not named after it", verdict("deluser --system mysql\n")[0][0])

    def test_stems(self):
        self.assertEqual(purge.stems("linux-image-6.8.0-147-generic"), ["6.8.0-147-generic", "linux", "linux-image",
                                                                         "linux-image-6.8.0-147-generic"])  # fmt: skip
        self.assertEqual(
            purge.stems("mariadb-server-10.6"), ["mariadb", "mariadb-server", "mariadb-server-10.6"]
        )
        self.assertEqual(purge.stems("libc6:i386"), ["libc6"])


class Wrappers(unittest.TestCase):
    def test_env_and_command_are_read_through(self):
        self.assertEqual(kinds("env LC_ALL=C pkill x\n"), [("unknown", [])])
        self.assertEqual(kinds("command rm -rf /var/lib/x\n"), [("path", ["/var/lib/x"])])
        self.assertEqual(kinds("command -v deluser >/dev/null\n"), [])


if __name__ == "__main__":
    unittest.main()
