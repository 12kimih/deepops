"""deploy_previews.py: a playbook is spared only where its preview shows that nothing is to do on any host,
and what a preview cannot see is never taken for nothing."""

import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / "deepops"), str(ROOT / "tests" / "lib")]
import bounds  # noqa: E402
import deploy  # noqa: E402
import deploy_lock  # noqa: E402
import deploy_previews  # noqa: E402
import in_tree  # noqa: E402
import unrecorded  # noqa: E402
import yaml_load  # noqa: E402
from deploy_previews import Said, judged  # noqa: E402

component_record = in_tree.load("roles/component_record/library/component_record.py")
A, B, C, D, E = (f"playbooks/{n}.yml" for n in "abcde")
WELL = {"ok": 3, "failures": 0, "unreachable": 0, "changed": 0, "skipped": 1, "rescued": 0, "ignored": 0}


def words(**more):
    return {"path": "/r", "action": "play", "sources": {"c": "1"}, "managed": {}, **more}


def said(recap=(), unseen=(), records=(words(),), hosts=("n1",)):
    return Said({h: list(unseen) for h in hosts}, {h: list(records) for h in hosts},
                {h: {**WELL, **dict(recap)} for h in hosts})  # fmt: skip


class Judged(unittest.TestCase):
    def why(self, what, code=0, had=(), asked=None):
        return judged(["n1"], code, what, {"n1": asked or {"c": "1"}}, {"n1": dict.fromkeys(had, "")})["n1"]

    def test_only_a_preview_that_ended_changed_nothing_and_saw_all_is_nothing_to_do(self):
        self.assertEqual(self.why(said()), "")
        for word, why in (("changed", "would change (1)"), ("failures", "its preview stopped"), ("unreachable", "could not be reached"),
                          ("rescued", "a failure was rescued"), ("ignored", "a failure was ignored")):  # fmt: skip
            self.assertEqual(self.why(said({word: 1})), why)
        self.assertIn(
            "exit 2", self.why(said(), code=2), "another host's failure may have ended the play here"
        )
        self.assertIn("did not end", self.why(said()._replace(end=None)))
        two = said(hosts=("n1", "n2"))
        two.end["n2"]["unreachable"] = 1
        asked = {h: {"c": "1"} for h in ("n1", "n2")}
        self.assertEqual(judged(["n1", "n2"], 4, two, asked, {}), {"n1": "", "n2": "could not be reached"})
        ended_for_all = two._replace(records={})
        self.assertIn("no digest", judged(["n1", "n2"], 2, ended_for_all, asked, {})["n1"])
        self.assertIn("no play", self.why(said(hosts=("n2",))))

    def test_what_a_preview_cannot_see_is_run_once(self):
        command, left_out = (
            ("command", "digest", "Clear it: a preview does not run it"),
            ("task", None, "Sign it: left out"),
        )
        self.assertIn("Clear it", self.why(said(unseen=[command])))
        self.assertEqual(self.why(said(unseen=[command]), had=["digest"]), "")
        self.assertIn("Clear it", self.why(said(unseen=[command]), had=["the digest of another text"]))
        noted = deploy_previews.key(*left_out, {"c": "1"})
        self.assertEqual(self.why(said(unseen=[left_out]), had=[noted]), "")
        moved = said(unseen=[left_out], records=[words(sources={"c": "2"})])
        self.assertIn(
            "Sign it", self.why(moved, had=[noted], asked={"c": "2"}), "other sources, another task"
        )

    def test_units_systemd_has_not_read_are_never_taken_for_done(self):
        """--check calls it no change, so a host whose systemd holds the old units looked finished."""
        reload = ("reload", None, "Enable the timer: systemd has units to read again")
        self.assertIsNone(deploy_previews.key(*reload, {}))
        self.assertIn("Enable the timer", self.why(said(unseen=[reload]), had=[None, "None"]))

    def test_a_record_that_would_not_say_what_the_plan_asks_is_no_record(self):
        self.assertIn("no digest of c", self.why(said(records=())))
        self.assertIn("no digest of c", self.why(said(), asked={"c": "2"}))
        self.assertIn("no digest of c", self.why(said(), asked={"c": ""}), "a digest nobody knows")
        self.assertIn("no digest of d", self.why(said(), asked={"c": "1", "d": "5"}))
        both = said(records=[words(), words(sources={}, managed={"m": "3"}, record_source="9")])
        self.assertEqual(self.why(both, asked={"c": "1", "m": "3", "component_record": "9"}), "")
        self.assertIn("not handed on (new)", self.why(said(records=[words(new=1)])))


class Together(unittest.TestCase):
    """One call to the record leaves what the calls of the plays, one after another, would."""

    def test_the_words_of_many_plays_leave_what_each_in_turn_would(self):
        plays = [
            {"path": "/r", "sources": {"a": "1", "b": ""}, "managed": {"m": "2"}, "named": {"a": ["x"], "c": ["p"]},
             "whole": ["a"], "record_source": "s", "readers": [], "textfile_dir": "/t",
             "without": {"a": {"kind": "gpus", "fact": 0}, "d": {"kind": "bmc", "fact": 0}}},
            {"path": "/r", "sources": {"b": "3", "d": "5"}, "managed": {}, "named": {"a": ["y"], "c": ["q"]},
             "whole": ["c"], "record_source": "", "readers": [{"n": 1}], "textfile_dir": "/t",
             "without": {"d": {"kind": "bmc", "fact": 1}}},
            {"path": "/r", "sources": {"a": "4"}, "managed": {}, "named": {"a": ["z"]}, "whole": [],
             "record_source": "", "readers": [], "textfile_dir": "/t"},
        ]  # fmt: skip
        entry = {"state": "present", "version": "1"}
        before = {"components": {"a": entry, "b": entry}, "items": {}, "named": {"a": ["old"], "c": ["old"]}}

        def ends(record, calls):
            for call in calls:
                record, _, _ = component_record.apply(
                    record, "", "play", [], "", source=call["sources"], managed=call["managed"], named=call["named"],
                    whole=call["whole"], record_source=call["record_source"], without=call.get("without"),
                )  # fmt: skip
            return record

        found = deploy_previews.together(plays)
        self.assertEqual(ends(before, found), ends(before, plays))
        self.assertEqual(ends(before, found)["looked"], {"d": {"source": "5", "kind": "bmc", "fact": 1}})
        self.assertEqual(found[0]["readers"], [{"n": 1}])

    def test_every_word_a_play_records_is_handed_on(self):
        def given(name):
            tasks = yaml_load.load((ROOT / "roles/component_record/tasks" / name).read_text())
            (task,) = [
                t["component_record"]
                for t in tasks
                if (t.get("component_record") or {}).get("action") == "play"
            ]
            return set(task)

        self.assertEqual(given("sources.yml"), deploy_previews.RECORDED)
        self.assertEqual(given("found.yml"), deploy_previews.RECORDED)
        self.assertEqual(
            set(deploy_previews.together([{"path": "/r"}])[0]),
            deploy_previews.RECORDED - {"action", "host", "wrote"},
        )


class Site:
    """Hosts on which each playbook does as told: CHANGES {playbook: [the hosts a preview would change, for each
    preview in turn, the last kept]}, RUNS {playbook: whether its run changes something}."""

    def __init__(self, changes=(), runs=(), unseen=(), codes=()):
        self.changes, self.runs, self.unseen = dict(changes), dict(runs), dict(unseen)
        self.codes, self.log, self.locked = dict(codes), [], 0

    def run(self, playbook, hosts, password, check=False, out=None, told=None):
        self.log.append(("preview" if check else "run", playbook))
        code = self.codes.get(playbook, 0)
        if told:
            looks = self.changes.get(playbook, [()])
            would = looks.pop(0) if check and len(looks) > 1 else looks[0]
            lines = [{"host": h, "record": words(sources={playbook: "1"})} for h in hosts]
            lines += [
                {"host": h, "unseen": "not run", "kind": k, "text": t, "task": "T"}
                for h in hosts
                for k, t in self.unseen.get(playbook, ())
                if check
            ]
            changed = {h: h in would if check else self.runs.get(playbook, False) for h in hosts}
            lines.append({"end": {h: {**WELL, "changed": int(changed[h])} for h in hosts}})
            Path(told).write_text("".join(json.dumps(line) + "\n" for line in lines))
        return code, set(hosts)

    def record(self, hosts, directory):
        for path in sorted(Path(directory).glob("*.json")):
            (one,) = json.loads(path.read_text())
            self.log.append(("record", path.stem, list(one["sources"])))
        return self.codes.get("record", 0)

    def hold(self):
        self.locked += 1
        self.log.append(("lock",))


class Spares(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name)

    def deploy(self, site, playbooks=(A, B, C, D, E), mode="on", first=(), unended=(), hosts=("n1", "n2")):
        """(the failed, what was said) of deploy.py's way through PLAYBOOKS on two hosts."""
        shown, runs = io.StringIO(), [(p, list(hosts), []) for p in playbooks]
        behind = [
            {"playbook": p, "host": h, "component": p, "source": "1", "unended": p in unended}
            for p in playbooks
            for h in hosts
        ]
        plan = {"at": "1", "behind": behind}

        def say(*text, **_):
            print(*text, file=shown)

        notes = deploy_previews.Notes("cluster", self.base / "notes")
        with deploy_previews.Spared(mode, site.run, site.record, site.hold, notes, "", say) as spared:
            turn = lambda left, first: (spared(left, first, plan), first)  # noqa: E731
            done = deploy.deploy(runs, "", first, spared.ran, say, turn)
            say(*spared.closing(), sep="\n")
        return done.failed, shown.getvalue()

    def did(self, site, what):
        return [x[1] for x in site.log if x[0] == what]

    def previewed(self, site):
        """The playbooks of the first previews, and of the second."""
        seen = self.did(site, "preview")
        return sorted(seen[:5]), sorted(seen[5:])

    def test_where_no_playbook_has_anything_to_do_all_are_recorded(self):
        site = Site()
        failed, shown = self.deploy(site)
        self.assertEqual((failed, self.did(site, "run")), ([], []))
        self.assertEqual(
            [x for x in site.log if x[0] == "record"], [("record", h, [A, B, C, D, E]) for h in ("n1", "n2")]
        )
        self.assertIn("5 playbooks had nothing to do and were recorded without a run", shown)

    def test_what_has_nothing_to_do_is_recorded_and_the_rest_runs(self):
        site = Site({B: [("n2",)]})
        failed, shown = self.deploy(site)
        self.assertEqual((failed, self.did(site, "run")), ([], [B]), "on both its hosts, as it would have")
        self.assertEqual(
            [x for x in site.log if x[0] == "record"], [("record", h, [A, C, D, E]) for h in ("n1", "n2")]
        )
        self.assertIn("b: would change (1) [1 of 2 hosts: n2]", shown)
        self.assertEqual(site.log[0], ("lock",), "before the first preview")
        self.assertEqual(site.locked, 1)
        self.assertEqual(
            self.previewed(site), ([A, B, C, D, E], []), "the run changed nothing: they still hold"
        )

    def test_after_a_change_what_is_spared_is_looked_at_again(self):
        """A host may be rendered from another's facts: C had nothing to do before B changed something."""
        site = Site({B: [("n1",)], C: [(), ("n2",), ()]}, runs={B: True})
        self.deploy(site)
        self.assertEqual(self.did(site, "run"), [B, C])
        self.assertEqual(self.previewed(site)[1], [A, C, D, E])
        self.assertEqual([x[2] for x in site.log if x[0] == "record"], [[A, D, E]] * 2)

    def test_few_playbooks_are_run_as_they_are(self):
        site = Site()
        self.deploy(site, [A, B, C])
        self.assertEqual(site.log, [("run", A), ("run", B), ("run", C)])
        # Three left to look at again after a change: run, too.
        site = Site({B: [("n1",)]}, runs={B: True})
        self.deploy(site, [A, B, C, D])
        self.assertEqual(self.did(site, "run"), [B, A, C, D])

    def test_the_package_the_others_need_and_one_that_did_not_end_well_are_run(self):
        site = Site()
        _, shown = self.deploy(site, first=(A,), unended=(C,))
        self.assertEqual(site.log[0], ("run", A))
        self.assertEqual(self.did(site, "run"), [A, B, C, D, E], "without C three are left, which are few")
        site = Site()
        _, shown = self.deploy(site, unended=(C,))
        self.assertEqual((self.did(site, "run"), C in self.did(site, "preview")), ([C], False))
        self.assertIn("c: its last run did not end well", shown)

    def test_what_no_preview_sees_is_run_once_and_a_due_reload_each_time(self):
        for unseen, second in ({A: [("command", "digest")]}, []), ({A: [("reload", None)]}, [A]):
            with self.subTest(unseen=unseen):
                site = Site(unseen=unseen)
                self.deploy(site)
                self.assertEqual(self.did(site, "run"), [A])
                site = Site(unseen=unseen)
                self.deploy(site)
                self.assertEqual(self.did(site, "run"), second)

    def test_a_run_that_failed_leaves_no_note_and_is_a_change(self):
        site = Site(unseen={A: [("command", "digest")]}, codes={A: 2})
        self.deploy(site)
        self.assertEqual(self.previewed(site)[1], [B, C, D, E], "looked at again")
        site = Site(unseen={A: [("command", "digest")]})
        self.deploy(site)
        self.assertEqual(self.did(site, "run"), [A])

    def test_where_recording_fails_they_are_run(self):
        site = Site(codes={"record": 2})
        failed, _ = self.deploy(site)
        self.assertEqual((failed, self.did(site, "run")), ([], [A, B, C, D, E]))

    def test_told_all_are_run_and_the_end_says_what_would_have_been_spared(self):
        site = Site({B: [("n1",)]}, runs={B: True, C: True})
        _, shown = self.deploy(site, mode="tell")
        self.assertEqual(
            (self.did(site, "run"), site.locked, self.did(site, "record")), ([A, B, C, D, E], 0, [])
        )
        self.assertIn("would have spared 4 of 5 playbooks", shown)
        self.assertIn(f"{C} did change something, after a run that changed something", shown)
        site = Site(runs={A: True})
        self.assertIn(
            f"{A} did change something, WITH NOTHING CHANGED BEFORE IT", self.deploy(site, mode="tell")[1]
        )

    def test_off_nothing_is_previewed_nor_written(self):
        site = Site()
        _, shown = self.deploy(site, mode="off")
        self.assertEqual(site.log, [("run", p) for p in (A, B, C, D, E)])
        self.assertNotIn("previews", shown)
        self.assertFalse((self.base / "notes").exists())

    def test_a_deploy_of_chosen_playbooks_or_hosts_does_not_try_them(self):
        """people.py --apply deploys by --only: an account is not made to wait for a trial."""
        self.assertEqual(deploy_previews.MODE, "tell")
        source = (ROOT / "scripts/deepops/deploy.py").read_text()
        self.assertIn('mode = args.previews or ("off" if chosen else deploy_previews.MODE)', source)


class Told(unittest.TestCase):
    """plugins/callback/play_told.py under ansible-playbook itself."""

    PLAY = """\
        - hosts: localhost
          gather_facts: false
          tasks:
            - {name: Look, ansible.builtin.command: "true", changed_when: false, check_mode: false}
            - {name: Clear it, ansible.builtin.command: {argv: ["true", "SECRET"]}, changed_when: false}
            - {name: Clear each, ansible.builtin.command: {argv: ["true", "{{ item }}"]}, changed_when: false, loop: [a, b]}
            - {name: Sign it, ansible.builtin.file: {path: /, state: directory}, when: [true, not ansible_check_mode]}
            - {name: Not for this host, ansible.builtin.file: {path: /, state: directory}, when: [false, not ansible_check_mode]}
            - {name: Hide it, ansible.builtin.command: {argv: ["true", "SECRET"]}, changed_when: false, no_log: true}
            - {name: Hide each, ansible.builtin.command: {argv: ["true", "SECRET", "{{ item }}"]}, changed_when: false, no_log: true, loop: [a]}
            - {name: Hidden and not for this host, ansible.builtin.command: "true", changed_when: false, no_log: true, when: false}
            - {name: Say it, ansible.builtin.debug: {msg: x}, when: not ansible_check_mode}
            - {name: Show it, ansible.builtin.file: {path: /, state: directory}, when: ansible_check_mode and false}
        """

    def told(self, *more):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "play.yml").write_text(textwrap.dedent(self.PLAY))
            Path(d, "callbacks").mkdir()
            Path(d, "callbacks/play_told.py").symlink_to(ROOT / "plugins/callback/play_told.py")
            env = {**unrecorded.env(DEEPOPS_TOLD=f"{d}/told"), "ANSIBLE_CALLBACK_PLUGINS": f"{d}/callbacks"}
            tool = str(Path(sys.executable).with_name("ansible-playbook"))
            argv = [tool, "-i", "localhost,", "-c", "local", f"{d}/play.yml", *more]
            done = subprocess.run(
                argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=unrecorded.TIMEOUT
            )
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return Said.read(f"{d}/told"), Path(d, "told").read_text()

    def test_what_ansible_and_a_role_leave_out_of_a_preview_is_written_down(self):
        found, text = self.told("--check")
        kinds = [
            (kind, bool(digest), task.partition(" (")[0]) for kind, digest, task in found.unseen["localhost"]
        ]
        self.assertEqual(kinds, [("command", True, "Clear it"), ("command", True, "Clear each"),
                                 ("command", True, "Clear each"), ("task", False, "Sign it"),
                                 ("task", False, "Hide it"), ("task", False, "Hide each")])  # fmt: skip
        self.assertEqual(len({digest for _, digest, _ in found.unseen["localhost"]}), 4)
        self.assertEqual(found.end["localhost"]["failures"], 0)
        self.assertNotIn("SECRET", text)

    def test_the_record_tells_a_preview_what_the_play_says_to_it(self):
        with tempfile.TemporaryDirectory() as d:
            given = {**words(path=f"{d}/record", sources={"c": "1"}), "wrote": False, "whole": []}
            for check in (True, False):
                Path(d, "args.json").write_text(
                    json.dumps({"ANSIBLE_MODULE_ARGS": {**given, "_ansible_check_mode": check}})
                )
                module = str(ROOT / "roles/component_record/library/component_record.py")
                argv = [sys.executable, str(ROOT / "tests/lib/in_tree.py"), module, f"{d}/args.json"]
                ran = subprocess.run(argv, capture_output=True, text=True, timeout=bounds.CHILD)
                self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
                done = json.loads(ran.stdout)
                self.assertEqual(
                    done.get("play"),
                    {"path": f"{d}/record", "action": "play", "sources": {"c": "1"}} if check else None,
                )

    def test_a_run_leaves_nothing_out(self):
        self.assertEqual(self.told()[0].unseen, {})

    def test_a_reload_is_told_by_the_actions_own_word(self):
        """In a preview "would reload systemd", in a run "reloaded": a change either way, for --check none."""
        with mock.patch.dict(os.environ, {"DEEPOPS_TOLD": "/nonexistent"}):
            sys.path.insert(0, str(ROOT / "plugins/callback"))
            import play_told
        text = (ROOT / "plugins/action/systemd_unit.py").read_text()
        self.assertIn("""{'would reload' if self._task.check_mode else 'reloaded'} systemd: """, text)
        for word in ("would reload systemd: /etc changed", "reloaded systemd: /etc changed"):
            self.assertEqual(
                [k for k, _, _ in play_told.unseen("systemd_unit", {"daemon_reload": word})], ["reload"]
            )
        self.assertTrue(said(unseen=[("reload", None, "T")]).moved())
        self.assertFalse(said().moved())


class Lock(unittest.TestCase):
    def test_a_deploys_own_runs_pass_its_lock_and_no_other_does(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(deploy_lock, "LOCKS", d), mock.patch.object(deploy_lock, "SHARED", d):
                held, by = deploy_lock.hold_run(["inventory"], "cluster", "a deploy")
                self.assertEqual((len(held), by), (2, None))
                paths = [deploy_lock.lock_path(["inventory"]), deploy_lock.cluster_path("cluster", d)]
                for path in paths:
                    self.assertEqual(deploy_lock.await_lock(path, "a run"), (None, "a deploy"))
                    with mock.patch.dict(os.environ, {deploy_lock.HOLDER: "a deploy"}):
                        self.assertEqual(deploy_lock.await_lock(path, "a run"), (None, None))
                self.assertEqual(
                    deploy_lock.hold_run(["inventory"], "cluster", "another"), (None, "a deploy")
                )
                for fd in held:
                    os.close(fd)
                fd, by = deploy_lock.await_lock(paths[0], "a run")
                self.assertIsNone(by)
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
