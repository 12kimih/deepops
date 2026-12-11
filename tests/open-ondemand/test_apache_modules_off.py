"""roles/open_ondemand tasks/apache_modules_off.yml, run by Ansible against stand-ins for
a2dismod, a2enmod and apache2ctl on PATH (the real ones need root). The stand-in a2dismod
refuses a module named "essential" without -f, as Debian's does for its
essential_module_list ("To continue type in the phrase 'Yes, do as I say!' or retry by
passing '-f'"). Checked: what the block turns off it turns back on and nothing more, and
its message names what failed: the module tool's refusal or configtest's error, never
one for the other."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import unrecorded  # noqa: E402
import controller_platform  # noqa: E402

A2ENMOD = r"""#!/bin/sh
# a2enmod / a2dismod stand-in: a module is on while $MODS/<name>.load exists.
echo "$(basename "$0") $*" >> "$STUB_LOG"
force=; [ "$1" = -f ] && { force=1; shift; }
case "$(basename "$0")" in
a2enmod) touch "$MODS/$1.load"; echo "Enabling module $1." ;;
a2dismod)
    if [ "$1" = essential ] && [ -z "$force" ]; then
        echo "WARNING: The following essential module will be disabled."
        echo "To continue type in the phrase 'Yes, do as I say!' or retry by passing '-f': Aborting"
        exit 1
    fi
    rm -f "$MODS/$1.load"; echo "Module $1 disabled." ;;
esac
"""

APACHE2CTL = r"""#!/bin/sh
echo "apache2ctl $*" >> "$STUB_LOG"
case "$1" in
-M) echo "Loaded Modules:"; for f in "$MODS"/*.load; do [ -e "$f" ] && echo " $(basename "$f" .load)_module (shared)"; done; exit 0 ;;
configtest)
    if [ -e "$STUB_STATE/configtest-fails" ]; then
        echo "AH00526: Syntax error on line 3 of /etc/apache2/sites-enabled/old-login.conf:" >&2
        echo "Invalid command 'AuthPAMService'" >&2
        exit 1
    fi
    echo "Syntax OK" >&2 ;;
esac
"""

# Anything that would restart Apache fails loudly instead.
SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$STUB_LOG"
exit 1
"""

PLAY = """
- hosts: localhost
  gather_facts: false
  environment:
    PATH: "{{ lookup('env', 'STUB_BIN') }}:{{ lookup('env', 'PATH') }}"
  tasks:
    - ansible.builtin.include_role:
        name: open_ondemand
        tasks_from: apache_modules_off
    # The handlers (configtest, then a real restart) are the deploy's, not this test's.
    - ansible.builtin.meta: end_play
"""


@controller_platform.ported("open_ondemand")
class ModulesOff(unittest.TestCase):
    def run_block(self, on, off_list, configtest_fails=False):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            stub_bin, mods, state = d / "bin", d / "mods-enabled", d / "state"
            for p in (stub_bin, mods, state):
                p.mkdir()
            for name, text in (("a2enmod", A2ENMOD), ("a2dismod", A2ENMOD), ("apache2ctl", APACHE2CTL),
                               ("systemctl", SYSTEMCTL)):  # fmt: skip
                (stub_bin / name).write_text(text)
                (stub_bin / name).chmod(0o755)
            for name in ["ssl", *on]:
                (mods / f"{name}.load").touch()
            if configtest_fails:
                (state / "configtest-fails").touch()
            (d / "play.yml").write_text(PLAY)
            (d / "vars.json").write_text(json.dumps({
                "open_ondemand_apache_mods_enabled": str(mods), "open_ondemand_apache_modules_off": off_list,
            }))  # fmt: skip
            log = d / "log"
            log.touch()
            env = unrecorded.env(
                ANSIBLE_STDOUT_CALLBACK="default", ANSIBLE_LOCALHOST_WARNING="false",
                ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_CONFIG=str(ROOT / "ansible.cfg"),
                STUB_BIN=str(stub_bin), STUB_LOG=str(log), STUB_STATE=str(state), MODS=str(mods),
            )  # fmt: skip
            done = subprocess.run(
                [str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", "-c", "local",
                 "-e", f"@{d / 'vars.json'}", str(d / "play.yml")],
                env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT, cwd=ROOT,
            )  # fmt: skip
            left = sorted(p.stem for p in mods.glob("*.load"))
            return done, left, log.read_text()

    def assert_untouched_apache(self, calls):
        self.assertNotIn("systemctl", calls)
        self.assertNotIn(" -f ", calls)

    def test_modules_go_off_when_the_configuration_loads_without_them(self):
        done, left, calls = self.run_block(["authnz_pam", "old_b"], ["authnz_pam", "old_b", "never_on"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(left, ["ssl"])
        self.assertIn("apache2ctl configtest", calls)
        self.assertNotIn("a2dismod never_on", calls)
        self.assertNotIn("a2enmod", calls)
        self.assert_untouched_apache(calls)

    def test_nothing_on_runs_nothing(self):
        done, left, calls = self.run_block([], ["authnz_pam"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(left, ["ssl"])
        self.assertEqual(calls, "")

    def test_a_refused_module_is_reported_as_the_tool_refusing(self):
        done, left, calls = self.run_block(["authnz_pam", "essential"], ["authnz_pam", "essential"])
        out = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, out)
        self.assertIn("The module tool did not turn essential off", out)
        self.assertIn("Yes, do as I say!", out)
        self.assertNotIn("does not load", out)
        self.assertIn("Turned back on: authnz_pam.", out)
        # Only what the block turned off comes back; configtest never ran.
        self.assertEqual(left, ["authnz_pam", "essential", "ssl"])
        self.assertIn("a2enmod authnz_pam", calls)
        self.assertNotIn("a2enmod essential", calls)
        self.assertNotIn("configtest", calls)
        self.assert_untouched_apache(calls)

    def test_a_configuration_that_needs_them_is_reported_with_configtest_s_words(self):
        done, left, calls = self.run_block(["authnz_pam"], ["authnz_pam"], configtest_fails=True)
        out = done.stdout + done.stderr
        self.assertNotEqual(done.returncode, 0, out)
        self.assertIn("does not load without authnz_pam", out)
        self.assertIn("sites-enabled/old-login.conf", out)
        self.assertNotIn("did not turn", out)
        self.assertIn("Turned back on: authnz_pam.", out)
        self.assertEqual(left, ["authnz_pam", "ssl"])
        self.assert_untouched_apache(calls)


if __name__ == "__main__":
    unittest.main()
