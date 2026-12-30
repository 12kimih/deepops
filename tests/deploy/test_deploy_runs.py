"""A playbook whose run did not end well is run again by the next deploy, although its hosts
recorded what its first play deployed (scripts/deepops/deploy_runs.py)."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import deploy  # noqa: E402
import deploy_lock  # noqa: E402

BOT, REGISTRY = "playbooks/generic/cluster-bot.yml", "playbooks/container/standalone-container-registry.yml"


def behind(host, component="cluster_bot", playbook=BOT):
    return {"host": host, "component": component, "playbook": playbook}


class Deploys(unittest.TestCase):
    """deploy.py run after run, the monitoring's answer given and the playbooks stood in."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.own, self.shared = Path(base.name, "own"), Path(base.name, "shared")
        self.shared.mkdir()
        self.shared.chmod(0o770)
        for name, value in (("LOCKS", str(self.own)), ("SHARED", str(self.shared))):
            patch = mock.patch.object(deploy_lock, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.playbooks = {h: {"cluster_bot": BOT} for h in ("n1", "n2")}
        self.holds, self.unported, self.cluster, self.ran = {}, {}, "a-cluster", []

    def go(self, *argv, found=(), codes=None, images=(), build=0):
        """(exit code, what was run, what was said) of one deploy.py ARGV: FOUND is behind;
        a playbook ends with its code in CODES, or raises it."""
        self.ran = []

        def run(playbook, hosts, password, check=False, out=None):
            self.ran.append((playbook, list(hosts)))
            code = (codes or {}).get(playbook, 0)
            if isinstance(code, type):
                raise code()
            return code, set(hosts)

        def built(password):
            self.ran.append("images")
            return build

        state = types.SimpleNamespace(playbooks=self.playbooks, holds=self.holds, sources={})
        asked = types.SimpleNamespace(
            cluster=self.cluster, state=state, hosts=list(self.playbooks), unported=self.unported
        )
        said = io.TextIOWrapper(io.BytesIO(), write_through=True)
        with (
            mock.patch.object(deploy, "monitoring", lambda: [list(found), [], list(images), asked]),
            mock.patch.object(deploy, "become_password", lambda prompt: ""),
            mock.patch.object(deploy, "unsynced", list),
            mock.patch.object(deploy, "limited", lambda text: deploy.names(text)),
            mock.patch.object(deploy, "run", run),
            mock.patch.object(deploy, "build_images", built),
            contextlib.redirect_stdout(said),
            contextlib.redirect_stderr(said),
        ):
            code = deploy.main(list(argv))
        return code, self.ran, said.buffer.getvalue().decode()

    def test_a_failure_after_the_record_is_run_again_until_one_ends_well(self):
        both = [(BOT, ["n1", "n2"])]
        self.assertEqual(self.go(found=[behind("n1"), behind("n2")], codes={BOT: 2})[:2], (1, both))
        # The hosts recorded the first play: the monitoring says nothing is behind.
        code, ran, said = self.go("--only", "cluster-bot", codes={BOT: 2})
        self.assertEqual((code, ran), (1, both))
        self.assertIn(f"{BOT}: its last run on n1, n2 did not end well (exit 2; ", said)
        self.assertNotIn("nothing is behind", said)
        self.assertEqual(self.go()[:2], (0, both))
        code, ran, said = self.go()
        self.assertEqual((code, ran), (0, []))
        self.assertIn("nothing is behind", said)
        self.assertEqual(list(self.own.rglob("*.json")), [], "no note is left")

    def test_a_choice_that_is_not_behind_says_what_is(self):
        """--only slurm said "nothing is behind" while the commands' own playbook was (2026-12-30)."""
        code, ran, said = self.go("--only", "roster", found=[behind("n1")])
        self.assertEqual((code, ran), (0, []))
        self.assertIn(f"none of these is behind; behind are {BOT}", said)
        self.assertNotIn("nothing is behind", said)

    def test_an_interrupted_or_killed_run_is_run_again(self):
        with self.assertRaises(KeyboardInterrupt):
            self.go(found=[behind("n1")], codes={BOT: KeyboardInterrupt})
        self.assertEqual(self.go()[1], [], "its process is still there: under way")
        self.gone()
        code, ran, said = self.go()
        self.assertEqual((code, ran), (0, [(BOT, ["n1"])]))
        self.assertIn("killed or interrupted", said)
        self.assertEqual(self.go()[1], [])

    def gone(self):
        """Every note's process ended: its number is another's now."""
        for path in (self.own / "unfinished").glob("*.json"):
            note = json.loads(path.read_text())
            note["process"][2] += 1
            path.write_text(json.dumps(note))

    def test_a_run_killed_outright_leaves_its_note(self):
        code = (
            "import os, signal, sys; sys.path.insert(0, 'scripts/deepops'); import deploy_runs\n"
            "kill = lambda *_: os.kill(os.getpid(), signal.SIGKILL)\n"
            f"deploy_runs.noted(kill, 'a-cluster', {{{BOT!r}: ['cluster_bot']}})({BOT!r}, ['n1'], '')\n"
        )
        env = {**os.environ, "DEEPOPS_RUN_LOCKS": str(self.own), "DEEPOPS_SHARED_LOCKS": str(self.shared)}
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, env=env)
        self.assertEqual(done.returncode, -9)
        self.assertEqual(self.go()[1], [(BOT, ["n1"])])

    def test_a_run_on_some_hosts_finishes_those_alone(self):
        self.go(found=[behind("n1"), behind("n2")], codes={BOT: 2})
        self.assertEqual(self.go("-l", "n1")[:2], (0, [(BOT, ["n1"])]))
        self.assertEqual(self.go()[:2], (0, [(BOT, ["n2"])]))
        self.assertEqual(self.go()[1], [])

    def test_the_plan_a_running_deploy_asks_for_says_all_it_needs(self):
        """What planned_again() reads: a run of the newer checkout's program, in a file."""
        self.go(found=[behind("n1")], codes={BOT: 2})
        out = self.own / "plan.json"
        code, ran, _ = self.go("--plan-to", str(out), "--only", "cluster-bot", found=[behind("n2")])
        made = json.loads(out.read_text())
        self.assertEqual((code, ran, made["only"], made["limit"]), (0, [], ["cluster-bot"], []))
        self.assertEqual(
            made["behind"],
            [{"host": h, "component": "cluster_bot", "playbook": BOT, "source": ""} for h in ("n2", "n1")],
        )
        self.assertIn(deploy.sync.git(ROOT, "rev-parse", "HEAD").stdout.strip(), made["at"].values())

    def test_looking_and_previewing_change_no_note(self):
        self.go("--check", found=[behind("n1")], codes={BOT: 2})
        self.assertEqual(self.go()[1], [], "a preview that failed left nothing half done")
        self.go(found=[behind("n1")], codes={BOT: 2})
        code, ran, said = self.go("--list")
        self.assertEqual((code, ran), (0, []))
        self.assertIn(f"{BOT}: cluster_bot (n1)", said)
        self.assertEqual(self.go("--check")[1], [(BOT, ["n1"])])
        self.assertEqual(self.go()[1], [(BOT, ["n1"])])

    def test_a_host_the_playbook_is_no_longer_for_drops_out(self):
        self.go(found=[behind("n1"), behind("n2")], codes={BOT: 2})
        del self.playbooks["n2"]
        self.assertEqual(self.go("--list")[2].count("n2"), 0)
        self.playbooks["n1"] = {}
        self.assertEqual(self.go()[:2], (0, []))

    def test_what_the_site_holds_back_is_said_and_not_run(self):
        self.go(found=[behind("n1")], codes={BOT: 2})
        self.holds = {"n1": {"cluster_bot": "later"}}
        code, ran, said = self.go()
        self.assertEqual((code, ran), (0, []))
        self.assertIn("held back by the site (cluster_bot)", said)
        self.assertIn("held back by the site: cluster_bot: later on n1\n", said)

    def test_a_platform_its_role_is_not_ported_to_is_said_and_left_out(self):
        self.go(found=[behind("n1"), behind("n2")], codes={BOT: 2})
        self.unported = {"cluster_bot": ["n2"], "fs_usage": ["n2"]}
        code, ran, said = self.go(found=[behind("n1")])
        self.assertEqual((code, ran), (0, [(BOT, ["n1"])]))
        self.assertIn("left out on n2: cluster_bot, fs_usage (docs/deepops/platforms.md)", said)

    def test_another_cluster_deployed_from_here_is_not_asked(self):
        self.go(found=[behind("n1")], codes={BOT: 2})
        self.cluster = "b-cluster"
        self.assertEqual(self.go()[1], [])

    def test_another_administrators_run_loses_no_note(self):
        """Each has files of its own: one's good end takes away what had ended before, never
        the other's run under way, nor another playbook's note."""
        import deploy_runs

        self.playbooks["n1"]["registry"] = REGISTRY
        self.go(found=[behind("n1"), behind("n1", "registry", REGISTRY)], codes={BOT: 2, REGISTRY: 2})
        theirs = deploy_runs.note("a-cluster", BOT, ["n1"], ["cluster_bot"])
        self.assertEqual(self.go("--only", "cluster-bot")[1], [(BOT, ["n1"])])
        theirs.failed("exit 2")
        left = deploy_runs.unfinished("a-cluster")
        self.assertEqual(sorted(n["playbook"] for n in left), sorted([BOT, REGISTRY]))

    def test_the_administrators_place_is_used_where_there_is_one(self):
        shared = self.shared / "unfinished"
        said = self.go(found=[behind("n1")], codes={BOT: 2})[2]
        self.assertIn("by this account's next deploy alone", said)
        shared.mkdir()
        shared.chmod(0o2770)
        said = self.go(codes={BOT: 2})[2]
        self.assertNotIn("next deploy alone", said)
        (note,) = shared.glob("*.json")
        self.assertEqual(oct(note.stat().st_mode & 0o777), "0o660")
        # A good end finishes the notes of both places.
        self.assertEqual(self.go()[1], [(BOT, ["n1"])])
        self.assertEqual([*shared.iterdir(), *(self.own / "unfinished").iterdir()], [])

    def test_a_note_nobody_can_read_is_said(self):
        place = self.own / "unfinished"
        place.mkdir(parents=True)
        for text in ("{", "[]", '{"cluster": 1}'):
            (place / "x.json").write_text(text)
            code, _, said = self.go()
            self.assertIn("a note of an unfinished run cannot be read", said, text)
            self.assertEqual(code, 0)

    def test_a_note_that_cannot_be_written_stops_no_deploy(self):
        self.own.write_text("a file where the directory would be")
        code, ran, said = self.go(found=[behind("n1")])
        self.assertEqual((code, ran), (0, [(BOT, ["n1"])]))
        self.assertIn("this run is not noted", said)

    def test_the_build_of_the_node_images_is_noted_too(self):
        one = [{"image": "nodes", "component": "slurm"}]
        self.assertEqual(self.go("--images", images=one, build=2)[:2], (2, ["images"]))
        code, ran, said = self.go("--images", build=0)
        self.assertEqual((code, ran), (0, ["images"]))
        self.assertIn("the last build of the node images did not end well (exit 2", said)
        self.assertEqual(self.go("--images")[1], [])


if __name__ == "__main__":
    unittest.main()
