"""plugins/packages/fetched.sh, a fetch that ends in time and is tried again, and that every
task which brings an image or a repository from another server is run by it. `wwctl image
import` stood for 57 minutes on a stalled connection until its guest was ended (2026-12-28)."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / "tests" / "lib")]
import bounds  # noqa: E402
from test_every_download import texts  # noqa: E402

FETCHED = ROOT / "plugins" / "packages" / "fetched.sh"
# What brings something from another server, by the words of its command line.
FETCHES = re.compile(
    r"(?<![\w./-])(?:"
    r"(?:docker|podman)(?: --?\S+(?: \S+)?)*? (?:pull|build|run)"
    r"|(?:enroot|wwctl image|wwctl container) import|apptainer (?:pull|build)|skopeo copy"
    r"|git(?: -C \S+)? (?:clone|fetch|pull|submodule update)"
    r"|(?:helm|helm_bin) (?:pull|install|upgrade|repo (?:add|update))"
    r")(?![\w.-])"
)
# Of those, the ones that bring nothing, or that a limit must not end.
ELSEWISE = {
    "roles/helm_release/tasks/main.yml": "an upgrade ended halfway leaves its release pending: helm's own --timeout",
}


def fetched(tries, limit=60):
    """(exit status, stderr, how often it ran) of fetched.sh LIMIT with a command that does what
    TRIES says, a line each time."""
    with tempfile.TemporaryDirectory() as tmp:
        tool = 'n=$(($(cat "$DIR/n" 2>/dev/null || echo 0) + 1)); echo "$n" >"$DIR/n"; eval "$(sed -n "${n}p" "$DIR/tries")"\n'
        for name, text in {"tool": "#!/bin/sh\n" + tool, "sleep": "#!/bin/sh\n"}.items():
            Path(tmp, name).write_text(text)
            Path(tmp, name).chmod(0o755)
        Path(tmp, "tries").write_text("\n".join(tries) + "\n")
        done = subprocess.run(
            ["sh", str(FETCHED), str(limit), "tool", "a b"],
            env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "DIR": tmp},
            capture_output=True, text=True, check=False, timeout=bounds.CHILD,
        )  # fmt: skip
        return done.returncode, done.stderr, int(Path(tmp, "n").read_text())


class Fetched(unittest.TestCase):
    def test_it_is_tried_again_and_ends_in_time(self):
        self.assertEqual(fetched(["exit 0"]), (0, "", 1))
        self.assertEqual(fetched(["exit 7", "exit 0"])[::2], (0, 2))
        rc, said, ran = fetched(["echo no >&2; exit 7"] * 4)
        self.assertEqual((rc, said, ran), (7, "no\n" * 3, 3), "its own word and status")
        rc, said, ran = fetched(["/bin/sleep 30"] * 4, limit=1)
        self.assertEqual((rc, ran), (124, 3))
        self.assertIn("not through within 1 seconds, 0 tries left: tool", said)


def unbounded(text):
    """The commands of TEXT that fetch by themselves. A `docker run` that pulls nothing (--pull
    never: its image was fetched before) is none."""
    text = re.sub(r"[',\[\]\"{}+\s]+", " ", text)
    found = []
    for match in FETCHES.finditer(text):
        before, after = (
            re.split(r"[;|&]", text[: match.start()])[-1],
            re.split(r"[;|&]", text[match.start() :])[0],
        )
        if re.search(r"deepops_fetched|fetched\.sh", before) or re.search(r" --pull[ =]never\b", after):
            continue
        found.append(match.group())
    return found


class EveryFetch(unittest.TestCase):
    def test_every_task_that_fetches_so_is_bounded(self):
        offenders, seen, excused = [], 0, set()
        for path, text in texts():
            name = path.relative_to(ROOT).as_posix()
            if path.parent.name == "templates":
                continue  # a unit's or a person's own command: no task waits for it
            seen += len(FETCHES.findall(re.sub(r"[',\[\]\"{}+\s]+", " ", text)))
            for command in unbounded(text):
                if name in ELSEWISE:
                    excused.add(name)
                else:
                    offenders.append(f"{name}: {command}")
        self.assertGreater(seen, 4, "the scan finds the roles' fetches")
        self.assertEqual(offenders, [], "run it by deepops_fetched (roles/deepops_paths)")
        self.assertEqual(excused, set(ELSEWISE), "a file of ELSEWISE has no such command any more")

    def test_the_scan_reads_each_form(self):
        for text, want in {
            "docker pull a": 1,
            "deepops_fetched + ['docker', 'pull', image]": 0,
            "['docker', 'run', '--detach', '--name', x, '--pull', 'never', y]": 0,
            "docker run --rm x": 1,
            "docker inspect pull": 0,
            "['wwctl', 'image', 'import', '--force', x]": 1,
            "wwctl image build x": 0,
            "[git, submodule, update, --init]": 1,
            "[sh, x/fetched.sh, 3600, git, submodule, update]": 0,
            "git -C x rev-parse HEAD": 0,
            "enroot import -o x docker://y": 1,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(len(unbounded(text)), want)


if __name__ == "__main__":
    unittest.main()
