"""A wide deploy and a sync beside it, each a process of its own: the sync takes its turn
between two playbooks, the deploy plans again on what it brought, and --stop ends it."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import deploy  # noqa: E402

# A deploy of the plan given to it, whose playbooks each end when a line (their exit code)
# comes in, and whose next plan is the file beside it.
DEPLOY = """
import json, sys
sys.path.insert(0, "scripts/deepops")
import deploy, deploy_stop
from pathlib import Path

clone, first, second = Path(sys.argv[1]), json.loads(sys.argv[2]), json.loads(sys.argv[3])

def say(*a, **k):
    print(*(str(x).strip() for x in a), flush=True)

def plan(rows):
    return {"at": trees.at(), "limit": [], "only": [], "skip": [], "ranks": [], "first": [],
            "hosts": [], "behind": [dict(zip(("host", "component", "playbook", "source"), r)) for r in rows]}

def run(playbook, hosts, password):
    at = trees.at()
    say("in", playbook, *hosts)
    code = int(sys.stdin.readline())
    say("moved under it" if trees.at() != at else "stood still")
    return code, set(hosts)

trees = deploy.Checkouts(clone, clone, say)
made = plan(first)
runs, _ = deploy.plan(made["behind"], [])
with deploy_stop.Listed(say) as listed:
    turns = deploy.Turns(trees, made, lambda: plan(second), listed, {}, say)
    done = deploy.deploy(runs, "", run=run, say=say, turn=turns)
say("done", json.dumps([done.failed, [p for p, _ in done.took]]))
"""
SYNC = """
import sys
sys.path.insert(0, "scripts/deepops")
import sync
from pathlib import Path

sync.ROOT = Path(sys.argv[1])
sync.expected_report = lambda *a: []
sys.exit(sync.main(["sync.py", *sys.argv[2:]]))
"""


def git(repo, *args):
    who = ("-c", "user.email=t@example.org", "-c", "user.name=t")
    return subprocess.run(
        ["git", "-C", str(repo), *who, *args], capture_output=True, text=True, check=True
    ).stdout.strip()


class Beside(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.origin, self.clone = Path(base.name, "origin"), Path(base.name, "clone")
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", "one")
        git(base.name, "clone", "-q", str(self.origin), str(self.clone))
        shared = Path(base.name, "shared")
        shared.mkdir(mode=0o770)
        self.env = {
            **os.environ,
            "DEEPOPS_RUN_LOCKS": str(Path(base.name, "own")),
            "DEEPOPS_SHARED_LOCKS": str(shared),
        }

    def start(self, code, *args):
        p = subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(self.clone), *args], cwd=ROOT, env=self.env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )  # fmt: skip
        self.addCleanup(p.wait, 30)
        self.addCleanup(p.kill)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        return p

    def deploy(self, first, second=()):
        """The deploy of FIRST ([host, component, playbook, source] rows), SECOND behind once
        the clone moved."""
        return self.start(DEPLOY, json.dumps(first), json.dumps(list(second)))

    def until(self, p, *starts):
        """P's lines up to the first that begins with one of STARTS, it included."""
        lines = []
        for line in p.stdout:
            lines.append(line.rstrip("\n"))
            if line.startswith(starts):
                return lines
        self.fail(f"ended before {starts}: {lines}")

    def ends(self, p, code=0):
        p.stdin.write(f"{code}\n")
        p.stdin.flush()

    def test_a_waiting_sync_has_its_turn_and_the_rest_is_planned_again(self):
        first = [["n1", c, f"{c}.yml", "1"] for c in ("a", "b", "gone")]
        # What the monitoring says after: a is there still, as its record was not read yet; b's
        # source is another; c is new.
        second = [["n1", "a", "a.yml", "1"], ["n1", "b", "b.yml", "2"], ["n1", "c", "c.yml", "1"]]
        p = self.deploy(first, second)
        self.assertEqual(self.until(p, "in ")[-1], "in a.yml n1")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", "two")
        s = self.start(SYNC, "--wait", "60")
        waits = self.until(s, "sync: waiting up to ")[-1]
        self.assertIn(f"pid {p.pid}", waits, "for whom it waits")
        self.assertIsNone(s.poll())
        self.ends(p)
        self.assertEqual(self.until(p, "stood", "moved")[-1], "stood still")
        said = self.until(p, "in ")
        self.assertEqual(s.wait(30), 0, s.stdout.read())
        two = git(self.origin, "rev-parse", "HEAD")
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), two)
        (again,) = [line for line in said if "planned again" in line]
        self.assertIn(f"-> {two[:8]}): planned again, 2 playbooks left, 1 of them new, 1 no longer", again)
        self.assertEqual(said[-1], "in b.yml n1")
        self.ends(p)
        self.assertEqual(self.until(p, "in ")[-1], "in c.yml n1")
        self.ends(p)
        self.assertEqual(self.until(p, "done")[-1], 'done [[], ["a.yml", "b.yml", "c.yml"]]')

    def test_what_failed_is_run_again_only_where_the_move_changed_it(self):
        first = [["n1", c, f"{c}.yml", "1"] for c in ("a", "b", "c", "d")]
        second = [["n1", "a", "a.yml", "2"], ["n1", "b", "b.yml", "1"], ["n1", "c", "c.yml", "1"]]
        p = self.deploy(first, second)
        for _ in ("a", "b"):
            self.until(p, "in ")
            self.ends(p, 2)
        self.until(p, "in c.yml")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", "two")
        s = self.start(SYNC, "--wait")
        self.until(s, "sync: waiting up to ")
        self.ends(p)
        self.assertEqual(self.until(p, "in ")[-1], "in a.yml n1", "mended by the move")
        self.ends(p)
        self.assertEqual(
            self.until(p, "done")[-1], 'done [[["b.yml", "exit 2"]], ["a.yml", "b.yml", "c.yml", "a.yml"]]'
        )

    def test_the_wait_ends_and_holds_nothing_meanwhile(self):
        p = self.deploy([["n1", "a", "a.yml", "1"]])
        self.until(p, "in ")
        began = self.start(SYNC, "--wait", "2")
        self.until(began, "sync: waiting up to ")  # what is left, counted down
        second = self.deploy([["n2", "a", "a.yml", "1"]])  # another run starts beside the waiting sync
        self.until(second, "in ")
        self.assertEqual(began.wait(30), deploy.sync.BUSY)
        now = self.start(SYNC)
        self.assertEqual(now.wait(30), deploy.sync.BUSY)
        self.assertIn("--wait takes a turn", now.stdout.read())
        for d in (p, second):
            self.ends(d)
            self.until(d, "done")

    def test_stop_ends_it_after_its_playbook_and_names_the_rest(self):
        def stop():
            return subprocess.run(
                [sys.executable, "-B", "scripts/deepops/deploy.py", "--stop"],
                cwd=ROOT, env=self.env, capture_output=True, text=True,
            )  # fmt: skip

        none = stop()
        self.assertEqual((none.returncode, none.stdout), (1, "no deploy of this account runs\n"))
        p = self.deploy([["n1", c, f"{c}.yml", "1"] for c in ("a", "b", "c")])
        self.until(p, "in ")
        asked = stop()
        self.assertEqual(asked.returncode, 0, asked.stderr)
        self.assertRegex(asked.stdout, rf"\(pid {p.pid}\) ends after a.yml; the rest is named as not run\n")
        self.ends(p)
        said = self.until(p, "done")
        self.assertTrue([line for line in said if line.startswith("ended here, as asked (deploy.py --stop")])
        self.assertEqual(said[-1], 'done [[["b.yml", "not run"], ["c.yml", "not run"]], ["a.yml"]]')
        self.assertEqual(p.wait(30), 0)
        self.assertEqual(stop().returncode, 1, "it is off the list")
        killed = self.deploy([["n1", "a", "a.yml", "1"]])
        self.until(killed, "in ")
        killed.kill()
        killed.wait(30)
        self.assertEqual(stop().returncode, 1, "a process that is gone is none that runs")


class Again(unittest.TestCase):
    def test_a_plan_that_cannot_be_made_again_leaves_the_old_one(self):
        """And one made later leaves out what ran meanwhile at the same commit."""
        said, now, at = [], [0], [{"/c": "1" * 40}]
        rows = [{"host": "n1", "component": c, "playbook": f"{c}.yml", "source": "1"} for c in "abc"]
        made = {
            "at": at[0],
            "limit": [],
            "only": [],
            "skip": [],
            "ranks": [],
            "first": [],
            "hosts": [],
            "behind": rows,
        }
        plans = [deploy.Unplanned("exit 1: no Prometheus"), {**made, "at": {"/c": "2" * 40}}]

        def replan():
            plan = plans.pop(0)
            if isinstance(plan, Exception):
                raise plan
            return plan

        class Trees:
            turn = staticmethod(lambda: None)
            at = staticmethod(lambda: at[0])

        class Listed:
            asked = staticmethod(str)
            enters = staticmethod(lambda playbook: None)

        turns = deploy.Turns(
            Trees, made, replan, Listed, {}, lambda line, **k: said.append(line), lambda: now[0]
        )
        left = deploy.plan(rows, [])[0]
        turns(left, [])
        left, at[0] = left[1:], {"/c": "2" * 40}
        self.assertEqual([p for p, _, _ in turns(left, [])[0]], ["b.yml", "c.yml"])
        self.assertIn("could not be asked (exit 1: no Prometheus): going on with the plan there is", said[0])
        now[0] = 1
        left = turns(left[1:], [])[0]
        self.assertEqual(len(plans), 1, "not asked again at every playbook")
        now[0] = turns.AGAIN + 1
        # a ran for source 1, b and c at this very commit.
        self.assertEqual(turns(left, [])[0], [])
        self.assertIn("planned again, 0 playbooks left", said[-1])

    def test_the_moved_checkouts_own_program_makes_it(self):
        made = {k: [] for k in ("at", "limit", "only", "skip", "behind", "ranks", "first", "hosts")}
        given = {}

        def call(argv, **kw):
            given["argv"] = argv
            if given["code"] == 0:
                Path(argv[-1]).write_text(json.dumps(given["plan"]))
            return subprocess.CompletedProcess(argv, given["code"], "", "why\n" if given["code"] else "")

        args = deploy.argparse.Namespace(limit="n1", only=None, skip="a,b")
        given.update(code=0, plan=made)
        self.assertEqual(deploy.planned_again(args, call), made)
        self.assertEqual(given["argv"][2:-1], ["--limit=n1", "--skip=a,b", "--plan-to"])
        given.update(code=0, plan={"at": {}})
        with self.assertRaisesRegex(deploy.Unplanned, "gives no behind, first"):
            deploy.planned_again(args, call)
        given.update(code=1)
        with self.assertRaisesRegex(deploy.Unplanned, "exit 1: why"):
            deploy.planned_again(args, call)


if __name__ == "__main__":
    unittest.main()
