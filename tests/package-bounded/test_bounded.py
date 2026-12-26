"""plugins/packages/bounded.sh, a package transaction whose download ends in time, with
stand-ins for dnf and apt-get."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
import bounds  # noqa: E402

BOUNDED = ROOT / "plugins" / "packages" / "bounded.sh"
# A stand-in: each call is a line of the log; the Nth download (a file of the directory,
# counted) does what the line N of `downloads` says, the last one for all after it.
TOOL = """#!/bin/sh
echo "${0##*/} $*" >>"$DIR/log"
case " $* " in *" --downloadonly "*|*" --download-only "*) ;; *) echo done; exit "${INSTALL:-0}";; esac
n=$(($(cat "$DIR/n" 2>/dev/null || echo 0) + 1)); echo "$n" >"$DIR/n"
does=$(sed -n "${n}p" "$DIR/downloads"); eval "${does:-$(tail -n 1 "$DIR/downloads")}"
"""
BROKEN = "echo 'Error: Error downloading packages:' >&2; exit 1"


def bounded(args, downloads=("exit 0",), limit=60, **env):
    """(exit status, stdout, stderr, the stand-ins' command lines) of bounded.sh LIMIT ARGS,
    its pauses left out."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in {"dnf": TOOL, "apt-get": TOOL, "sleep": "#!/bin/sh\n"}.items():
            Path(tmp, name).write_text(text)
            Path(tmp, name).chmod(0o755)
        Path(tmp, "downloads").write_text("\n".join(downloads) + "\n")
        done = subprocess.run(
            ["sh", str(BOUNDED), str(limit), *args],
            env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "DIR": tmp, **env},
            capture_output=True,
            text=True,
            check=False,
            timeout=bounds.CHILD,
        )
        log = Path(tmp, "log")
        return done.returncode, done.stdout, done.stderr, log.read_text().splitlines() if log.exists() else []


class Bounded(unittest.TestCase):
    def test_the_download_comes_first_and_the_transaction_from_the_cache(self):
        rc, out, _, ran = bounded(["dnf", "-y", "--refresh", "upgrade"])
        self.assertEqual((rc, out), (0, "done\n"))
        self.assertEqual(ran, ["dnf -y --refresh upgrade --downloadonly", "dnf -y upgrade -C"])
        rc, _, _, ran = bounded(["env", "A=b c", "apt-get", "-y", "install", "x"])
        self.assertEqual((rc, ran), (0, ["apt-get -y install x --download-only", "apt-get -y install x"]))

    def test_fetch_stops_before_the_transaction(self):
        rc, _, _, ran = bounded(["--fetch", "dnf", "install", "x"])
        self.assertEqual((rc, ran), (0, ["dnf install x --downloadonly"]))

    def test_a_broken_download_is_tried_again(self):
        rc, _, err, ran = bounded(["dnf", "install", "x"], [BROKEN, BROKEN, "exit 0"])
        self.assertEqual((rc, err, len(ran)), (0, "", 4))
        apt = "echo 'E: Failed to fetch http://x' >&2; echo 'E: Some files failed to download' >&2; exit 100"
        self.assertEqual(len(bounded(["apt-get", "install", "x"], [apt, "exit 0"])[3]), 3)

    def test_one_that_never_comes_ends_with_nothing_installed(self):
        rc, _, err, ran = bounded(["dnf", "install", "x"], [BROKEN])
        self.assertEqual((rc, len(ran)), (124, 6))
        self.assertIn("nothing installed: dnf install x", err)
        self.assertFalse([line for line in ran if "--downloadonly" not in line])

    def test_the_limit_is_of_all_tries_together(self):
        start = time.monotonic()
        rc, _, err, ran = bounded(["dnf", "install", "x"], [BROKEN, "exec /bin/sleep 60"], limit=12)
        self.assertEqual((rc, len(ran)), (124, 2))
        self.assertIn("not downloaded within 12 seconds", err)
        self.assertLess(time.monotonic() - start, 30)

    def test_any_other_failure_is_the_commands_own_at_once(self):
        other = "echo 'Error: Failed to download metadata for repo x'; echo 'Error: Unable to find a match: y'; exit 1"
        rc, _, err, ran = bounded(["dnf", "install", "y"], [other])
        self.assertEqual((rc, len(ran)), (1, 1))
        self.assertIn("Unable to find a match: y", err)

    def test_the_transactions_failure_is_the_result(self):
        self.assertEqual(bounded(["dnf", "install", "x"], INSTALL="3")[0], 3)

    def test_a_script_that_stops_at_a_failure_stops_at_its_own(self):
        """As deepops-upgrade has it, a function of a script under set -eu."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "dnf").write_text("#!/bin/sh\necho 'Error: no' >&2\nexit 7\n")
            Path(tmp, "dnf").chmod(0o755)
            text = f"set -eu\nbounded() (\n{BOUNDED.read_text()}\n)\nbounded 5 dnf upgrade\necho went on\n"
            done = subprocess.run(["sh", "-c", text], capture_output=True, text=True, check=False,
                                  timeout=bounds.CHILD, env={"PATH": f"{tmp}:{os.environ['PATH']}"})  # fmt: skip
        self.assertEqual((done.returncode, done.stdout), (7, ""))


if __name__ == "__main__":
    unittest.main()
