"""Every role a play applies whole that changes a host has a registry entry, and every
play that applies one records what it deployed at its true end (docs/deepops/
component-state.md, What a deploy records). 2026-11-27: the epilog fix in roles/slurm was
never listed, because only components recorded a digest."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / "deepops"), str(ROOT / "tests" / "lib")]
import component_source as cs  # noqa: E402
import repo_files  # noqa: E402
import repo_scan  # noqa: E402
import settings  # noqa: E402
import unrecorded  # noqa: E402

KINDS = ("policy", "oneshot", "permanent", "shared", "operation")
# Roles that are the record itself: component_record has its own digest, deploy_record is
# the deploys' own bookkeeping.
BOOKKEEPING = ("component_record", "deploy_record")


def whole(play):
    """(the roles PLAY applies in roles:, the roles its tasks include whole, in order)."""
    roles = set()
    for entry in play.get("roles") or []:
        if isinstance(entry, dict):
            entry = entry.get("role") or entry.get("name")
        if cs._static(entry):
            roles.add(entry)
    tasks = []
    for key in ("pre_tasks", "tasks", "post_tasks"):
        for task in cs._tasks(play.get(key)):
            for inc in cs.INCLUDES:
                args = task.get(inc)
                if isinstance(args, dict) and cs._static(args.get("name")) and not args.get("tasks_from"):
                    if args["name"] not in tasks:
                        tasks.append(args["name"])
    return roles, tasks


def records(play):
    """Whether PLAY ends with the record of what a play deployed."""
    args = (play.get("post_tasks") or [{}])[-1].get("ansible.builtin.include_role") or {}
    return (args.get("name"), args.get("tasks_from")) == ("component_record", "sources")


class Sources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = settings.Tree(ROOT)
        cls.closure = cs.Closure(cls.tree)
        cls.managed = cs._load(cls.tree.text(cs.MANAGED_FILE))[cs.MANAGED]
        cls.recorded = set(cs.recorded(cls.tree).values())
        cls.plays = []
        for rel in sorted(cls.tree.files("playbooks")):
            if not rel.endswith((".yml", ".yaml")) or rel in repo_files.DEPLOYS or "molecule" in rel:
                continue
            data = cls.closure.parsed(rel)
            for play in data if isinstance(data, list) else []:
                if isinstance(play, dict) and "hosts" in play:
                    cls.plays.append((rel, play))

    def changes_a_host(self, role):
        return not (role.endswith(("_defaults", "_paths")) or role in BOOKKEEPING or self.closure.inert(role))

    def test_every_role_a_play_applies_whole_has_an_entry(self):
        components = set(cs.component_roles(self.tree).values())
        missing = set()
        for rel, play in self.plays:
            roles, tasks = whole(play)
            for role in roles | set(tasks):
                if self.closure.role_files(role) and self.changes_a_host(role):
                    if role not in components and role not in self.managed:
                        missing.add(f"{role} ({rel})")
        self.assertEqual(sorted(missing), [], "add each to deepops_managed_roles with its kind")

    def test_each_managed_entry_names_a_kind_and_its_playbook(self):
        components = set(cs._load(self.tree.text(cs.MANAGED_FILE))[cs.REGISTRY])
        applied = {}
        for rel, play in self.plays:
            roles, tasks = whole(play)
            for role in roles | set(tasks):
                applied.setdefault(role, set()).add(rel)
        for name, entry in self.managed.items():
            with self.subTest(role=name):
                self.assertTrue(self.closure.role_files(name), "no such role")
                self.assertNotIn(name, components, "a component of the registry is not managed too")
                self.assertIn(entry.get("kind"), KINDS)
                if entry["kind"] == "operation":
                    self.assertNotIn("playbook", entry, "an operation records nothing")
                elif entry["kind"] == "shared":
                    pulling = [p for p, _ in self.closure.shared_playbooks(name)]
                    self.assertIn(entry.get("playbook"), pulling, "its playbook pulls it in whole")
                    self.assertGreater(len(pulling), 1, "pulled in by one role only, it is that role's own")
                else:
                    import component_playbooks

                    for playbook in component_playbooks.candidates(entry.get("playbook") or ""):
                        if name == cs.ROSTER:  # the playbook imports the readers' plays, then its own
                            playbook = repo_files.imports(self.tree.text, playbook)[-1]
                        # A part of a role goes with the whole too (part_of).
                        whole_too = applied.get(entry.get("part_of"), set())
                        self.assertIn(
                            playbook,
                            applied.get(name, set()) | whole_too,
                            "every playbook it names applies it whole",
                        )

    def test_a_play_records_the_shared_roles_its_roles_pull_in(self):
        """A play's own roles name no dependency: a shared role's digest is added
        by what the play's roles pull in whole, so any tool's play records the package."""
        shared = cs.shared_roles(self.tree)
        self.assertIn("cluster_tools_lib", shared)
        digests = {"h": {n: "d" for n in cs.recorded(self.tree)} | {cs.RECORD: "r"}}
        got = cs.applied(digests, {"scratch_space"})
        self.assertIn("cluster_tools_lib", got["hosts"]["h"])
        self.assertIn("cluster_tools_lib", got["managed"])
        self.assertNotIn("cluster_tools_lib", cs.applied(digests, {"lmod"})["hosts"]["h"])

    def test_a_part_of_a_role_is_recorded_with_it_and_alone(self):
        """slurm.yml runs the job scripts within roles/slurm; where Slurm is held back
        slurm-jobs.yml runs them alone, and Slurm's own record must stay behind."""
        records = cs.role_records(self.tree)
        for part, of in cs.parts(self.tree).items():
            with self.subTest(part=part):
                self.assertIn(of, self.managed)
                self.assertLessEqual({part, of}, cs.applied_names({of}, records))
                self.assertNotIn(of, cs.applied_names({part}, records))
                mine, whole_role = self.closure.reached(part)[of], self.closure.reached(of)[of]
                self.assertLessEqual(mine, whole_role, "the whole's own tasks files")
        self.assertEqual(cs.parts(self.tree), {"slurm_jobs": "slurm"})

    def test_a_template_a_default_names_counts(self):
        """The submit policy is named by slurm_job_submit_template alone: a fix of it would
        have put slurm_jobs behind nowhere."""
        files = {line.split()[0] for line in self.closure.code("slurm_jobs", "slurm_jobs")[1]}
        slurm = "roles/slurm/templates/etc/slurm"
        for name in ("job_submit.lua.j2", "shared/lib/epilog-job-scope.sh", "epilog.d/42-lastuserjob-cleanup",
                     "prolog.sh", "task-prolog.d/40-rank-cpus"):  # fmt: skip
            self.assertIn(f"{slurm}/{name}", files)
        for name in ("tasks/packages.yml", "tasks/controller.yml", "templates/etc/slurm/slurmdbd.conf"):
            self.assertNotIn(f"roles/slurm/{name}", files)

    def test_a_command_a_message_tells_a_person_is_no_code_of_the_component(self):
        """The package's refusal says to run deploy.py, and the bot shows the requests' command:
        each fix of those and of all they import deployed both again on every host."""
        for name in ("cluster_tools_lib", "cluster_bot"):
            files = {line.split()[0] for line in self.closure.code(name, name)[1]}
            tools = {f for f in files if f.startswith(cs.CONTROLLERS)}
            self.assertEqual(tools, set(), name)
        # Prometheus' play writes what each host should have, which such a tool works out.
        files = {line.split()[0] for line in self.closure.code("prometheus", "prometheus")[1]}
        self.assertIn("scripts/deepops/component_expected.py", files)

    def test_what_a_play_hands_a_role_counts(self):
        """Grafana's key was one more secret in prometheus_paths' list, which the play hands
        site_secrets: the deploy that wanted the key had nothing behind that makes it."""
        lines = {line.split()[0] for line in self.closure.code("site_secrets", "site_secrets")[1]}
        for role, name in (
            ("prometheus_paths", "monitoring_site_secrets"),
            ("prometheus_paths", "grafana_secret_key_file"),
            ("slurm_paths", "slurm_site_secrets"),
        ):
            self.assertIn(f"roles/{role}/defaults/main.yml:{name}", lines)
        self.assertNotIn("deploy_defaults", {n.split("/")[1] for n in lines if n.endswith(":deepops_phase")})
        # What another role of the same playbook reads of them is that role's alone.
        self.assertNotIn("monitoring_site_secrets", {n.split(":")[-1] for n in self.closure.handed("docker")})

    def test_a_node_image_records_what_its_nodes_would(self):
        """The image is no host of the inventory: it recorded no digest at all, and a node
        that rebooted said it was never deployed (2026-12-23)."""
        data = {
            "n1": {"slurm": "a", "bmc": "1", "gpu": "g"},
            "n2": {"slurm": "a", "bmc": "2"},
            "n3": {"slurm": "z"},
        }
        self.assertEqual(
            cs.image_digests(data, ["n1", "n2"]),
            {"slurm": "a", "bmc": {"n1": "1", "n2": "2"}, "gpu": "g"},
        )
        records = {
            "recorded": {n: n for n in ("slurm", "bmc", "gpu")},
            "managed": [],
            "pulls": {},
            "parts": {},
            "hardware": {},
        }
        with mock.patch.object(cs, "cached", lambda config, names: (data, records)):
            got = cs.of_play("c", ["image", "n3", "unknown"], {"image": ["n1", "n2"]}, ["slurm", "bmc"])
        same = {k: v for k, v in cs.image_digests(data, ["n1", "n2"]).items() if k != "gpu"}
        self.assertEqual(got["hosts"], {"image": same, "n3": data["n3"], "unknown": {}})

    def test_what_a_play_records_is_kept_with_the_digests(self):
        """Read once for a state of the trees: every play's end read again how the roles
        depend on one another, a second for each of a deploy's two hundred plays."""
        records = cs.role_records(self.tree)
        self.assertEqual(json.loads(json.dumps(records)), records, "the cache holds it as it is")
        self.assertEqual(records["recorded"], cs.recorded(self.tree))
        self.assertEqual(
            records["pulls"]["scratch_space"], sorted(cs.Closure(self.tree).pulls("scratch_space"))
        )

    def test_no_role_counts_a_shared_roles_whole_run(self):
        """The package's files count for the package alone; a tool's own config part stays its."""
        for shared_role in cs.shared_roles(self.tree):
            for name, role in cs.recorded(self.tree).items():
                if role == shared_role:
                    continue
                with self.subTest(component=name):
                    self.assertNotIn(
                        f"roles/{shared_role}/tasks/main.yml",
                        self.closure.reached(role).get(shared_role, set()),
                    )
                    # Nor through a part that runs some of it, or a glob in its variables;
                    # only a file a part it includes names (cpus.py).
                    files = {line.split()[0] for line in self.closure.code(name, role)[1]}
                    package = {f for f in files if f.startswith(f"roles/{shared_role}/files/")}
                    parts = "".join(map(self.closure.text, self.closure.reached(role).get(shared_role, ())))
                    self.assertEqual(sorted(f for f in package if f.rpartition("/")[2] not in parts), [])

    def test_files_a_role_installs_from_outside_itself_count(self):
        """2026-12-22: a changed dashboard put no component behind, so no deploy brought it."""
        installs = {
            rel: set(cs.REPO_DIRECTORY.findall(self.tree.text(rel)))
            for rel in self.tree.files("roles")
            if "/tasks/" in rel and "molecule" not in rel
        }
        self.assertIn({"src/dashboards"}, installs.values())
        for rel, directories in installs.items():
            for directory in directories:
                with self.subTest(file=rel, directory=directory):
                    inside = {p for p in self.closure.blobs if p.startswith(f"{directory}/")}
                    self.assertTrue(inside)
                    self.assertLessEqual(inside, set(self.closure.named([rel])))

    def test_everything_recorded_has_its_playbook(self):
        """A digest the alert and sync.py compare names the playbook that brings its hosts
        level: a role that records present (bmc did) with no entry had none."""
        import component_playbooks

        playbooks = component_playbooks.playbooks(ROOT)
        self.assertEqual(sorted(n for n in cs.recorded(self.tree) if n not in playbooks), [])

    def test_its_playbook_leaves_no_host_out(self):
        """2026-12-24: stale_files named its report, whose play for the Slurm hosts applied
        another role and recorded nothing, so after every deploy they stood behind."""
        import component_playbooks

        named = {
            p for v in component_playbooks.playbooks(ROOT).values() for p in component_playbooks.candidates(v)
        }
        left = [
            f"{rel}: {play['hosts']}"
            for rel, play in self.plays
            if rel in named and "!" in str(play["hosts"])
        ]
        self.assertEqual(left, [])

    def test_what_a_playbook_applies_is_recorded_once_it_is_finished(self):
        """The record is a play's last post_task, so it runs after its roles, tasks and
        (flushed first) handlers. It names the roles the play's tasks include whole, which
        its own roles are not, and those an earlier play applied and left to it."""
        for rel, plays in self.files().items():
            left = set()
            for play in plays:
                roles, tasks = whole(play)
                also = {r for r in tasks if r in self.recorded}
                with self.subTest(playbook=rel, play=play.get("name") or play.get("hosts")):
                    if not records(play):
                        left |= also | roles & self.recorded
                        continue
                    said = play["post_tasks"][-1].get("vars", {}).get("component_record_sources_also", [])
                    self.assertEqual(len(said), len(set(said)))
                    self.assertGreaterEqual(set(said), also | left, "component_record_sources_also")
                    left = set()
            self.assertEqual(left, set(), f"{rel}: applied and recorded by no play")
            said = {r for play in filter(records, plays)
                    for r in play["post_tasks"][-1].get("vars", {}).get("component_record_sources_also", [])}  # fmt: skip
            named = {
                r
                for r in self.recorded
                if re.search(rf"\b(name|role): {re.escape(r)}\b", self.tree.text(rel))
            }
            self.assertLessEqual(said, named, f"{rel}: records a role it never names")

    def files(self):
        out = {}
        for rel, play in self.plays:
            out.setdefault(rel, []).append(play)
        return out

    # The playbooks with a play after their first record that neither records what it did nor
    # stops every host where it fails, before one that records: why its failure is not unseen.
    AFTER = {
        "playbooks/provisioning/warewulf-image.yml": "its first play records the nodes' facts, which it "
        "ran whole; an image whose close failed stays mounted, and warewulf-image-metrics then keeps the "
        "series it had, so NodeImageBehind goes on",
        "playbooks/slurm-cluster/slurm-cluster-rename.yml": "the last play only restarts slurmd and sackd: "
        "one that does not come back is a unit that failed and a node Slurm has down, each alerted",
        "playbooks/slurm-cluster/slurm-upgrade.yml": "each play records the hosts it upgraded; the job test "
        "after them asks the cluster and installs nothing, and is asked again by validate_slurm.py",
        "playbooks/utilities/nvidia-driver-switch.yml": "it records roles/facts alone; the driver is judged "
        "by its version (ComponentVersionNotPinned), and the last play compares the hosts and changes none",
    }

    def test_no_play_after_the_record_fails_unseen(self):
        """2026-12-26: cluster-bot.yml recorded the bot, then its last play proved that it
        reached no host; the next deploy found nothing behind."""
        unseen = set()
        for rel, plays in self.files().items():
            first = next((i for i, play in enumerate(plays) if records(play)), len(plays))
            for i, play in enumerate(plays[first + 1 :], first + 1):
                stops = play.get("any_errors_fatal") and any(map(records, plays[i + 1 :]))
                if not records(play) and not stops:
                    unseen.add(rel)
        self.assertEqual(unseen, set(self.AFTER), "record at the playbook's end, or say here why not")


class PlayRoles(unittest.TestCase):
    """2026-12-23: slurm.yml, whose role uses a part of host_baseline, recorded all of it as
    deployed, and the fix waiting for host_baseline.yml was never brought."""

    def test_a_role_included_in_part_is_not_the_plays(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            files = {
                "roles/a/tasks/main.yml": "- include_role: {name: b, tasks_from: part}\n",
                "roles/a/meta/main.yml": "dependencies: [{role: d}]\n",
                "roles/b/tasks/part.yml": "- debug: {msg: part}\n",
                "roles/d/tasks/main.yml": "- debug: {msg: dependency}\n",
                "play.yml": "- hosts: h1,h2\n  gather_facts: false\n  roles: [a, a]\n  tasks:\n"
                "    - import_role: {name: b, tasks_from: part}\n"
                "    - include_role: {name: d}\n      when: inventory_hostname == 'h2'\n"
                "  post_tasks:\n    - play_roles:\n      register: own\n"
                "    - copy: {dest: '%s/{{ inventory_hostname }}', content: '{{ own.names | to_json }}'}\n"
                "      delegate_to: localhost\n" % tmp,
            }
            for rel, text in files.items():
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                (tmp / rel).write_text(text)
            done = subprocess.run(
                ["ansible-playbook", "-i", "h1,h2,", "-c", "local", str(tmp / "play.yml")],
                cwd=ROOT, capture_output=True, text=True, timeout=unrecorded.TIMEOUT,
                env={**unrecorded.env(), "ANSIBLE_ROLES_PATH": str(tmp / "roles")},
            )  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])
            for host in ("h1", "h2"):
                self.assertEqual(json.loads((tmp / host).read_text()), ["a"], host)

    def test_nothing_takes_ansibles_list_for_the_plays_own(self):
        """live.yml asks what the play uses of the package, a part included with it."""
        found = {
            str(p.relative_to(ROOT))
            for top in ("roles", "playbooks", "plugins")
            for p in repo_scan.tracked(top)
            if p.suffix in (".yml", ".py", ".j2")
            and re.search(
                r"^(?!\s*#).*\b(?:ansible_play_role_names|role_names)\b", p.read_text(errors="replace"), re.M
            )
        }
        self.assertEqual(
            found - {"plugins/action/play_roles.py", "plugins/module_utils/deepops_play.py"},
            {"roles/cluster_tools_lib/tasks/live.yml"},
        )


class Cache(unittest.TestCase):
    """A host the inventory has not (a node image's, added by its run) is answered from
    the cache of the trees' state, not by working every host out again."""

    def test_a_host_outside_the_inventory_is_answered_from_the_cache(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cs, "CACHE", Path(d)), \
                mock.patch.object(cs, "_state_key", return_value="k"), \
                mock.patch.object(cs, "sources", return_value={"node": {"a": "1"}}) as work:  # fmt: skip
            roles = {"recorded": {"a": "a"}, "managed": [], "pulls": {}, "parts": {}, "hardware": {}}
            with mock.patch.object(cs, "role_records", return_value=roles) as read:
                self.assertEqual(cs.cached("config"), ({"node": {"a": "1"}}, roles))
                got = cs.of_play("config", ["node", "image"], {}, ["a"])
                self.assertEqual(got["hosts"], {"node": {"a": "1"}, "image": {}})
                self.assertEqual((work.call_count, read.call_count), (1, 1))
                (Path(d) / "k.json").write_text('{"node": {"a": "1"}}')  # another version's
                self.assertEqual(cs.cached("config"), ({"node": {"a": "1"}}, roles))


if __name__ == "__main__":
    unittest.main()
