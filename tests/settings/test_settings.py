"""settings.py: reading variable files, owners, Ansible's precedence, redundancy, diff."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import settings as S  # noqa: E402
import yaml_load  # noqa: E402
from repo_files import tracked  # noqa: E402

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def write(base, files):
    for rel, text in files.items():
        path = Path(base) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def git(base, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(base), *args],
        check=True, capture_output=True, env=ENV,
    )  # fmt: skip


def owned(**values):
    return {k: S.Owner([f"roles/r/defaults/main.yml#{k}"], v) for k, v in values.items()}


class Entries(unittest.TestCase):
    TEXT = """---
# A comment, not a setting.
# prose: with one space is prose
active: 1
listed:
  - a
  - b
#shown: 2
#block:
#  - x
#  # a comment inside the block
#  - y
#sample: 3  # example
# site: why this site sets it
pinned: true
#broken: [unclosed
"""

    def test_active_commented_example_and_pinned(self):
        found = {e.name: e for e in S.entries(self.TEXT)}
        self.assertEqual(sorted(found), ["active", "block", "broken", "listed", "pinned", "sample", "shown"])
        self.assertEqual(
            (found["listed"].active, found["listed"].value, found["listed"].end), (True, ["a", "b"], 7)
        )
        self.assertEqual((found["shown"].active, found["shown"].value), (False, 2))
        self.assertEqual(found["block"].value, ["x", "y"])
        self.assertTrue(found["sample"].example and not found["shown"].example)
        self.assertTrue(found["pinned"].pinned and not found["active"].pinned)
        self.assertIs(found["broken"].value, S.MISSING)

    def test_a_vaulted_value_stays_opaque(self):
        (entry,) = S.entries("secret: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  6162\n")
        self.assertIsInstance(entry.value, S.Vault)
        self.assertNotEqual(entry.value, "6162")


class Resolution(unittest.TestCase):
    """Ansible's order for inventory variables: the owner's default, the inventory
    file's group vars, group_vars/all, group_vars of each group by depth, the inventory
    file's host vars, host_vars."""

    def config(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write(tmp.name, files)
        return S.Config(S.Tree(tmp.name, tracked_only=False))

    INVENTORY = "[parent:children]\nchild\n[child]\nh1 x_inv_host=1\nh2\n[all:vars]\nx_inv_all=1\n"

    def test_precedence(self):
        c = self.config({
            "inventory": self.INVENTORY,
            "group_vars/all.yml": "a: all\nb: all\nc: all\nx_inv_all: file\n",
            "group_vars/parent.yml": "b: parent\nc: parent\n",
            "group_vars/child.yml": "c: child\n",
            "host_vars/h1": "d: host\n",
        })  # fmt: skip
        got = {k: v for k, (v, _) in c.resolve("h1", owned(a="default", d="default", e="default")).items()}
        self.assertEqual(
            {k: got[k] for k in "abcde"},
            {"a": "all", "b": "parent", "c": "child", "d": "host", "e": "default"},
        )
        self.assertEqual(got["x_inv_all"], "file", "group_vars/all beats the inventory file's [all:vars]")
        self.assertEqual(got["x_inv_host"], 1)
        self.assertNotIn("inventory_dir", got)

    def test_only_the_files_ansible_reads_are_vars(self):
        """A backup, a note or a hidden file beside the vars was read as the group's own,
        and every file of NAME, NAME.yml and NAME.yaml, where Ansible reads the first."""
        files = {
            "group_vars/all/main.yml": "a: 1\n",
            "group_vars/all/more": "b: 1\n",
            "group_vars/all/sub/deep.json": "c: 1\n",  # YAML, as Ansible reads a .json
            "group_vars/all/main.yml~": "a: backup\n",
            "group_vars/all/README.md": "a: note\n",
            "group_vars/all/.hidden.yml": "a: hidden\n",
            "group_vars/all/old.d/x.yml": "a: in a directory with an extension\n",
            "group_vars/all.yml": "a: shadowed by the directory all/\n",
            "group_vars/child.yml~": "a: backup\n",
            "group_vars/child.yaml": "d: 1\n",
            "group_vars/child.json": '{"d": 2}\n',
            "host_vars/gpu1.example.org": "e: 1\n",
            "host_vars/notes.md": "f: 1\n",
        }  # fmt: skip
        self.assertEqual(S.var_files(sorted(files)), {
            "group_vars/all/main.yml": ("group", "all"),
            "group_vars/all/more": ("group", "all"),
            "group_vars/all/sub/deep.json": ("group", "all"),
            "group_vars/child.yaml": ("group", "child"),
            "host_vars/gpu1.example.org": ("host", "gpu1.example.org"),
            "host_vars/notes.md": ("host", "notes.md"),  # a host of that name would read it
        })  # fmt: skip
        c = self.config({"inventory": "[child]\nh1\n", **files})
        got = {k: v for k, (v, _) in c.resolve("h1", owned()).items()}
        self.assertEqual({k: got.get(k) for k in "abcd"}, {"a": 1, "b": 1, "c": 1, "d": 1})

    def test_dashed_group_names_keep_their_children(self):
        c = self.config({"inventory": "[slurm-node]\nh1\n[slurm-cluster:children]\nslurm-node\n"})
        self.assertEqual(c.hosts["h1"], ["all", "slurm-cluster", "slurm-node"])

    def test_each_group_keeps_its_own_order_as_ansibles_groups(self):
        # The failover group lists the hosts in the order they take over, not the
        # inventory's: its first is the primary.
        c = self.config({"inventory": "[all]\na\nb\nc\n[failover]\nb\na\n[pair:children]\nfailover\n"})
        self.assertEqual(c.group_hosts["failover"], ["b", "a"])
        self.assertEqual(c.group_hosts["pair"], ["b", "a"])
        self.assertEqual(c.group_hosts["all"], ["a", "b", "c"])

    def test_an_inventory_that_does_not_parse_is_an_error(self):
        with self.assertRaises(Exception):
            self.config({"inventory": "[a:children]\nmissing\n[b\n"})

    def test_redundant_and_unused(self):
        c = self.config({
            "inventory": "[child]\nh1\nh2\n[other]\nh3\n",
            # same: equals the default; kept: all.yml changes it, child restores it there
            "group_vars/all.yml": "same: 1\nkept: 2\n",
            "group_vars/child.yml": "kept: 1\n",
            # other.yml's line loses to h3's own on its only host
            "group_vars/other.yml": "shadowed: 3\n",
            "host_vars/h3": "shadowed: 4\n",
            "group_vars/lonely.yml": "alone: 5\n",
        })  # fmt: skip
        same, unused = S.redundant(c, owned(same=1, kept=1, shadowed=0, alone=5))
        self.assertEqual(sorted((s.rel, e.name) for s, e in same),
                         [("group_vars/all.yml", "same"), ("group_vars/lonely.yml", "alone")])  # fmt: skip
        self.assertEqual([(s.rel, e.name) for s, e in unused], [("group_vars/other.yml", "shadowed")])


class Show(unittest.TestCase):
    def test_named_settings_print_their_values_alone(self):
        """A script reads one setting as its host resolves it (scripts/slurm/debug.sh:
        the DCGM port), never a copy of the default."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write(
            tmp.name,
            {"inventory": "[slurm-node]\nh1\n", "group_vars/slurm-node.yml": "dcgm_exporter_port: 9500\n"},
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = S.main(["--config", tmp.name, "show", "h1", "dcgm_exporter_port", "node_exporter_port"])
        self.assertEqual((code, out.getvalue()), (0, "9500\n9100\n"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(S.main(["--config", tmp.name, "show", "h1", "no_such_setting"]), 1)


class Compare(unittest.TestCase):
    def test_a_setting_two_clusters_hold_otherwise_is_named_with_its_hosts(self):
        a = {
            "port": {"22": ["a1", "a2"]},
            "mode": {"enforce": ["a1"], "report": ["a2"]},
            "same": {"1": ["a1"]},
        }
        b = {
            "port": {"22": ["b1"]},
            "mode": {"enforce": ["b1"]},
            "same": {"1": ["b1"]},
            "extra": {"x": ["b1"]},
        }
        self.assertEqual(
            S.differing([a, b]),
            [("extra", [{"<unset>": []}, {"x": ["b1"]}]), ("mode", [a["mode"], b["mode"]])],
        )


class AConfigInNoRepositoryOfItsOwn(unittest.TestCase):
    """setup.sh makes config/ and deepops' git ignores it: until the site makes it a
    repository, git lists none of its files and calls that success. Every setting read as
    unset: the linter found nothing, and deploy.py judged each host by the defaults."""

    def test_its_files_are_read(self):
        with tempfile.TemporaryDirectory() as d:
            clone, config = Path(d, "clone"), Path(d, "clone", "config")
            subprocess.run(["git", "init", "-q", str(clone)], check=True)
            (clone / ".gitignore").write_text("/config*/\n")
            (config / "group_vars").mkdir(parents=True)
            (config / "inventory").write_text("[slurm-master]\nh1\n")
            (config / "group_vars" / "all.yml").write_text("x: 1\n")
            own = Path(d, "own")
            for path in (config, own):
                with self.subTest(path=path.name):
                    if path == own:  # in no repository at all
                        shutil.copytree(config, own)
                    tree = S.site_tree(path)
                    self.assertTrue(tree.unversioned)
                    self.assertEqual(tree.files(), ["group_vars/all.yml", "inventory"])
                    self.assertEqual(tree.ignored(), [], "read, so none is left out")
                    self.assertEqual(S.Config(tree).resolve("h1", {})["x"], (1, "group_vars/all.yml"))
            subprocess.run(["git", "init", "-q", str(config)], check=True)
            (config / ".gitignore").write_text("secret\n")
            (config / "secret").write_text("s\n")
            tree = S.site_tree(config)
            self.assertFalse(tree.unversioned)
            self.assertEqual(tree.files(), [".gitignore", "group_vars/all.yml", "inventory"])
            self.assertEqual(tree.ignored(), ["secret"])


class Revisions(unittest.TestCase):
    def test_a_tree_reads_a_revision_and_the_working_tree(self):
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            write(d, {"roles/a/defaults/main.yml": "x: 1\n", "roles/b/defaults/main.yml": "x: 2\ny: 1\n"})
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c")
            write(d, {"roles/b/defaults/main.yml": "x: 1\ny: 1\n"})
            old, new = S.owners(S.Tree(d, rev="HEAD")), S.owners(S.Tree(d))
            self.assertIs(old["x"].value, S.AMBIGUOUS)
            self.assertEqual((new["x"].value, new["x"].roles), (1, {"a", "b"}))

    def test_a_revision_reads_as_the_working_tree_it_was(self):
        """Its files are listed and read in one git process each: every text, id and
        prefix as the working tree gives them."""
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            write(d, {"a/x.yml": "1\n", "a/y.txt": "", "ab": "two\r\nlines\n", "a/s/z": "caf\u00e9\n"})
            os.symlink("ab", os.path.join(d, "link"))
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c")
            old, new = S.Tree(d, rev="HEAD"), S.Tree(d)
            for prefix in ("", "a", "a/", "a/x.yml", "ab", "none"):
                self.assertEqual(old.files(prefix), new.files(prefix), prefix)
                self.assertEqual(old.blob_ids(prefix), new.blob_ids(prefix), prefix)
            for rel in ("a/x.yml", "a/y.txt", "ab", "a/s/z", "a", "none"):
                self.assertEqual(old.text(rel), new.text(rel), rel)
            write(d, {"a/x.yml": "2\n"})
            self.assertEqual((old.text("a/x.yml"), new.text("a/x.yml")), ("1\n", "2\n"))

    def test_changes_between_two_states(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, {"inventory": "h1\n", "group_vars/all.yml": "a: 1\n"})
            config = S.Config(S.Tree(d, tracked_only=False))
            found = S.changes(config, owned(a=0, b=1, c=1), config, owned(a=0, b=2, c=1))
            self.assertEqual(found, {"h1": [("b", 1, 2, "roles/r/defaults/main.yml#b")]})

    def test_a_config_file_a_value_reads_is_said_when_it_changes(self):
        """The roster's value is the same lookup whatever people.yml holds: the preview
        said "no setting changes" while the roster and the accounting file moved."""
        with tempfile.TemporaryDirectory() as d:
            write(d, {
                "inventory": "[g]\nh1\n[rest]\nh2\n",
                "group_vars/all.yml": "roster: \"{{ lookup('file', inventory_dir ~ '/people.yml') | from_yaml }}\"\n",
                "group_vars/g.yml": 'acc: {file: "{{ inventory_dir }}/files/acc.yml"}\n',
                "people.yml": "people: {a: {}}\n",
                "files/acc.yml": "qos: {}\n",
            })  # fmt: skip
            git(d, "init", "-q")
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c")
            old, owners = S.Config(S.site_tree(d, "HEAD")), owned(roster={}, acc={})
            write(d, {"people.yml": "# who\npeople: {a: {}}\n"})  # a comment changes nothing
            self.assertEqual(S.file_changes(old, S.Config(S.site_tree(d)), owners), {})
            write(d, {"people.yml": "people: {a: {}, b: {}}\n", "files/acc.yml": "qos: {x: {}}\n"})
            self.assertEqual(
                S.file_changes(old, S.Config(S.site_tree(d)), owners),
                {
                    "h1": [("files/acc.yml", ["acc"]), ("people.yml", ["roster"])],
                    "h2": [("people.yml", ["roster"])],
                },
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                S.main(["--config", d, "diff", "--from", "HEAD", "--config-from", "HEAD"])
            self.assertIn("people.yml changed, which roster reads", out.getvalue())


class DeployRecords(unittest.TestCase):
    """Each host carries what was deployed to it (roles/deploy_record); the preview reads
    it back from the controller's fact cache through an ad-hoc debug task."""

    def run_with(self, hosts_json):
        out = json.dumps({"plays": [{"tasks": [{"hosts": hosts_json}]}]})
        done = subprocess.CompletedProcess([], 0, stdout=out, stderr="")
        with mock.patch.object(S.subprocess, "run", return_value=done) as run:
            found = S.deployed("cfg", ["h1", "h2", "h3"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[-4:], ["-m", "ansible.builtin.debug", "-a", "var=ansible_local.deepops_deploy"])
        return found

    def test_the_latest_record_of_each_host(self):
        old = {"deepops": "a", "config": "x", "time": "2026-01-01T00:00:00Z"}
        new = {"deepops": "b", "config": "y", "time": "2026-02-01T00:00:00Z"}
        found = self.run_with({
            "h1": {"ansible_local.deepops_deploy": {"slurm-cluster": old, "k8s-cluster": new}},
            "h2": {"ansible_local.deepops_deploy": "VARIABLE IS NOT DEFINED!"},
        })  # fmt: skip
        self.assertEqual(found, {"h1": new})

    def test_a_full_run_is_the_start_whatever_ran_after_it(self):
        full = {"deepops": "a", "config": "x", "time": "2026-01-01T00:00:00Z", "tags": ["all"]}
        partial = {"deepops": "b", "config": "y", "time": "2026-02-01T00:00:00Z", "tags": ["accounting"]}
        found = self.run_with({
            "h1": {"ansible_local.deepops_deploy": {"slurm-cluster": {"full": full, "partial": partial}}},
            "h2": {"ansible_local.deepops_deploy": {"slurm-cluster": {"partial": partial}}},
            "h3": {"ansible_local.deepops_deploy": {"slurm-cluster": full}},  # the earlier layout
        })  # fmt: skip
        self.assertEqual(found, {"h1": full, "h2": partial, "h3": full})

    def test_unreadable_output_stops_and_says_why(self):
        # Read as "no host has a record", every host was reported never deployed.
        done = subprocess.CompletedProcess([], 2, stdout="", stderr="ERROR! inventory\nboom")
        with mock.patch.object(S.subprocess, "run", return_value=done):
            with self.assertRaisesRegex(SystemExit, r"could not read the deploy records.*exit 2.*boom"):
                S.deployed("cfg", ["h1"])

    def diff_from(self, base, record):
        out = io.StringIO()
        with mock.patch.object(S, "deployed", lambda config, hosts: {"h1": record}):
            with contextlib.redirect_stdout(out):
                S.main(["--config", str(base), "diff"])
        return out.getvalue()

    def test_a_commit_this_clone_lacks_is_said(self):
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True,
                              text=True, env=ENV).stdout.strip()  # fmt: skip
        record = {"deepops": head, "config": "f" * 40, "time": "2026-01-01T00:00:00Z", "tags": ["all"]}
        with tempfile.TemporaryDirectory() as d:
            write(d, {"inventory": "[slurm-master]\nh1\n"})
            git(d, "init", "-q")
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c")
            said = self.diff_from(d, record)
            self.assertIn("h1: last deployed 2026-01-01T00:00:00Z", said)
            self.assertIn("a change of the config since is not shown", said)
            said = self.diff_from(d, {**record, "deepops": "e" * 40})
            self.assertIn("from deepops eeeeeeee, a commit this clone does not have", said)
            self.assertNotIn("no setting changes", said)

    def test_the_config_s_commit_is_its_own_repository_s(self):
        """A config/ that is no repository yet lies in deepops', and the record named
        deepops' commit as the config's, unchanged since."""
        sys.path.insert(0, str(ROOT / "tests" / "lib"))
        import role_tasks

        with tempfile.TemporaryDirectory() as d:
            write(d, {"playbooks/p.yml": "", "config/inventory": "h1\n", ".gitignore": "/config/\n"})
            git(d, "init", "-q")
            git(d, "add", "-A")
            git(d, "commit", "-qm", "c")
            heads = {}
            for case in ("ignored", "own"):
                if case == "own":
                    git(f"{d}/config", "init", "-q")
                    git(f"{d}/config", "add", "-A")
                    git(f"{d}/config", "commit", "-qm", "c")
                code, out = role_tasks.run(
                    "roles/deploy_record/tasks/main.yml",
                    ["Read the commits this deploy ran from"],
                    {"playbooks": f"{d}/playbooks", "config_dir": f"{d}/config"},
                    replace={"playbook_dir": "playbooks", "inventory_dir": "config_dir"},
                    more=[{"name": "Say", "ansible.builtin.debug": {
                        "msg": "heads=[{{ deploy_record_head.results | map(attribute='stdout') | join(',') }}]"}}],
                )  # fmt: skip
                self.assertEqual(code, 0, out)
                heads[case] = re.search(r"heads=\[(.*?)\]", out).group(1).split(",")
            self.assertTrue(heads["ignored"][0])
            self.assertEqual(heads["ignored"][1], "", "deepops' commit is not the config's")
            self.assertEqual(heads["own"][0], heads["ignored"][0])
            self.assertEqual(len(heads["own"][1]), 40)
            self.assertNotEqual(heads["own"][0], heads["own"][1])

    def test_every_deploy_ends_by_recording(self):
        for name in ("slurm-cluster", "k8s-cluster"):
            last = S.load((ROOT / "playbooks" / f"{name}.yml").read_text())[-1]
            self.assertEqual(last.get("roles"), [{"role": "deploy_record", "deploy_record_name": name}], name)
            self.assertIn("always", last.get("tags", []), f"{name}: a run with --tags records too")


class CleanEnv(unittest.TestCase):
    def test_a_child_repository_sees_the_caller_s_config_never_this_index(self):
        env = {"GIT_DIR": "/r/.git", "GIT_INDEX_FILE": "/r/.git/index", "GIT_CONFIG_COUNT": "1",
               "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*", "PATH": "/bin"}  # fmt: skip
        kept = {k for k in env if not k.startswith("GIT_") or S.CALLER_CONFIG.fullmatch(k)}
        self.assertEqual(kept, {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "PATH"})


class Owners(unittest.TestCase):
    def test_this_repository(self):
        found = S.owners()
        self.assertEqual(found["slurm_install_nhc"].roles, {"deploy_defaults"})
        self.assertEqual(found["container_manager"].roles, {"kubespray_defaults"})
        self.assertNotIn("artifacts_dir", found, "NOT_OURS has no default for our code")
        self.assertGreater(len(found), 1500)


class NamesRead(unittest.TestCase):
    def test_what_a_template_reads(self):
        # Ansible's filters and tests are unknown to plain Jinja: the template still parses,
        # and neither they nor an attribute count as a read.
        self.assertEqual(S.names_read("{{ a.b | regex_search('\\S+') | default(c) is truthy }}"), {"a", "c"})
        # A setting read by its quoted name counts.
        self.assertEqual(S.names_read("{{ hostvars[h]['x_y'] + lookup('vars', 'z') }}"),
                         {"hostvars", "h", "x_y", "lookup", "vars", "z"})  # fmt: skip
        # A dict literal's key and a word compared against are no name.
        self.assertEqual(S.names_read("{{ {'nameservers': ns, 'k': kind == 'people'} }}"), {"ns", "kind"})
        # A mapping's and a list's values are read, a plain string is no template.
        self.assertEqual(S.names_read({"k": ["{{ p }}", "q"]}), {"p"})
        # Unparsable: every identifier of its expressions.
        self.assertEqual(S.names_read("{{ m ( }}"), {"m"})


class DuplicateKeys(unittest.TestCase):
    """A key set twice in one mapping: Ansible keeps the last and only warns, so a
    duplicate added at the top of a host's file silently loses the first value."""

    def test_top_level_and_nested(self):
        text = "---\na: 1\nb:\n  x: 1\n  x: 2\nlist:\n  - {k: 1, k: 2}\na: 3\n"
        self.assertEqual(S.duplicate_keys(text), [(5, "x"), (7, "k"), (8, "a")])

    def test_clean_merge_vault_and_broken(self):
        self.assertEqual(S.duplicate_keys("a: 1\nb: {a: 1}\n"), [])
        self.assertEqual(S.duplicate_keys("base: &b {x: 1}\nc:\n  <<: *b\n  y: 2\n"), [])
        self.assertEqual(S.duplicate_keys("$ANSIBLE_VAULT;1.1;AES256\n6162\n"), [])
        self.assertEqual(S.duplicate_keys("a: [\n"), [])
        self.assertEqual(S.duplicate_keys("s: !vault |\n  x\ns: 2\n"), [(3, "s")])


class SettingsAVarHides(unittest.TestCase):
    def test_no_roles_vars_hold_a_setting(self):
        """A role's vars win over the inventory, so a default of the same name is a setting
        the site gives and nothing reads (warewulf_ssh_key_types, 2026-12-26)."""
        names = {"defaults": {}, "vars": {}}
        for kind, found in names.items():
            for path in tracked(f"roles/*/{kind}/*.yml"):
                for name in yaml_load.load(path.read_text(encoding="utf-8")) or {}:
                    found.setdefault(name, []).append(str(path.relative_to(ROOT)))
        self.assertGreater(len(names["vars"]), 500, "the vars were read")
        both = {n: names["defaults"][n] + names["vars"][n] for n in names["defaults"].keys() & names["vars"]}
        self.assertEqual(both, {})


if __name__ == "__main__":
    unittest.main()
