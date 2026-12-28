"""`--tags people` applies a roster change everywhere it reaches.

A person added to people.yml must get, from one `roster.yml --tags people` run,
everything derived from the roster: not only the account and the Slurm association but
the disk quota, the podman ID range, the chat ID the reports and the bot use. A play
that runs a role whose settings come from the roster without the people tag left those
for the next full deploy (2026-11-22: quotas, podman ranges, the Slack map). Here the
roster's consumers are found from what reads `people`, directly or through a setting
derived from it (slack_members): a role's own defaults or vars, or a setting
config.example derives from it (`#name: "{{ people | ... }}"`); every play
that runs one must carry the tag, on the play or on the role's entry, unless the role
tags its roster tasks itself.

A role that reads only the holders of a role (sshd: the last-resort accounts) carries no
tag: who holds one is its own digest's (scripts/deepops/component_source.py), so a grant
puts that one component behind, and a person who joins changes nothing of it. Where a
role tags its own tasks, every task its roster share needs carries the tag
(tests/lib/tag_reach.py): one that read a lookup an untagged task made failed the run.

A roster change is routine and reaches nodes with running jobs, so it changes no job's
container runtime: the play of a role that does more than its roster tasks (enroot's
pinned release, podman) does not carry the tag, the role's per-person tasks do, and a
`--tags people` run of the role is run here to show what it reaches.
"""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import local_scratch  # noqa: E402
import yaml_load  # noqa: E402
import unrecorded  # noqa: E402
import repo_files  # noqa: E402
from repo_files import DEPLOYS  # noqa: E402
from repo_scan import tracked  # noqa: E402
import controller_platform  # noqa: E402
import component_source as cs  # noqa: E402
import settings as deepops_settings  # noqa: E402
import tag_reach  # noqa: E402

# The roles a job's containers run on.
RUNTIMES = ("enroot", "podman")
PLAY = """
- hosts: localhost
  connection: local
  fact_path: /nonexistent
  roles: [ROLE]
"""

# The roster's own roles (they define it or make the accounts, tagged by themselves) and
# the shared defaults that only name a derived setting; home_leftovers is run on request
# (a preview first) and reads the roster as it is then.
OWNERS = {
    "people",
    "people_defaults",
    "local_accounts",
    "directory_defaults",
    "slack_defaults",
    "node_access_defaults",
    "home_leftovers",
}


def role_of(path):
    return Path(path).relative_to(ROOT).parts[1]


def defined_by(var):
    """The role whose defaults define VAR, or None."""
    for path in tracked("roles/*/defaults/main.yml"):
        if re.search(rf"(?m)^{re.escape(var)}:", path.read_text()):
            return role_of(path)
    return None


def settings():
    """{(role, name): value text} of every role default and var (top-level keys)."""
    out = {}
    for path in tracked("roles/*/defaults/main.yml") + tracked("roles/*/vars/main.yml"):
        for name, value in (yaml_load.load(path.read_text()) or {}).items():
            out[(role_of(path), name)] = "\n".join(strings(value))
    return out


def strings(value):
    """Every string in VALUE, at any depth: a mapping printed as one text quotes each, and
    what is quoted is read as a literal (energy_ledger's members, 2026-12-17)."""
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return [value] if isinstance(value, str) else []


def reads(text, names):
    # A name in a string literal is no read ('playbooks/generic/people.yml', a path).
    text = re.sub(r"'[^']*'|\"[^\"]*\"", "''", text)
    return any(re.search(rf"\{{\{{[^}}]*\b{re.escape(n)}\b", text) for n in names)


def consumers():
    """The roles reading the roster: directly, or through a setting derived from it
    (slack_members, from people), followed until nothing new is derived."""
    values = settings()
    derived, grown = {"people"}, True
    while grown:
        new = {name for (_, name), text in values.items() if name not in derived and reads(text, derived)}
        grown, derived = bool(new), derived | new
    found = {role for (role, name), text in values.items() if reads(text, derived - {name})}
    for path in tracked("config.example/group_vars/*.yml"):
        for m in re.finditer(r"(?m)^#?(\w+):.*", path.read_text()):
            if reads(m.group(0), derived):
                role = defined_by(m.group(1))
                if role:
                    found.add(role)
    return found - OWNERS


def plays():
    """(playbook, play, role entry) for every role a play lists."""
    for path in tracked("playbooks/**/*.yml"):
        docs = yaml_load.load(path.read_text()) or []
        for play in docs if isinstance(docs, list) else []:
            for entry in play.get("roles") or []:
                entry = entry if isinstance(entry, dict) else {"role": entry}
                yield path, play, entry


def tags_itself(role):
    """A large role tags the tasks that read the roster itself (roles/slurm: accounting,
    the users allowed onto nodes) instead of being tagged whole."""
    return any(
        re.search(r"(?m)^\s*-\s*people\s*$|^\s*tags: \[[^\]]*\bpeople\b", path.read_text())
        for path in tracked(f"roles/{role}/tasks/*.yml")
    )


_CLOSURE = []


def holders_only(role):
    """Whether ROLE's component reads no more of the roster than who holds a role."""
    if not _CLOSURE:
        _CLOSURE.append(cs.Closure(deepops_settings.Tree(ROOT)))
    closure = _CLOSURE[0]
    names = [n for n, r in cs.recorded(closure.tree).items() if r == role]
    return bool(names) and all(cs.roles_read(closure.code(n, role)[4]) is not None for n in names)


# Files of a role a roster run never reaches: a removal, a run on request
# (playbooks/utilities/people-purge.yml), the server's own setup.
NOT_A_ROSTER_RUN = ("absent.yml", "window.yml", "purge_traces.yml", "dirsrv.yml", "openldap.yml")


def derived_names():
    """`people` and every setting derived from it, or from the roster's file beside it."""
    values = settings()
    derived, grown = {"people", "people_roster", "people_attributes", "shared_projects"}, True
    while grown:
        new = {name for (_, name), text in values.items() if name not in derived and reads(text, derived)}
        grown, derived = bool(new), derived | new
    return derived


def shares():
    """{role: the playbook that runs its tasks/people.yml} for the roles whose share of the
    roster has task files of its own: playbooks/roster.yml imports that playbook, not the
    ones that run the whole role on every host to reach it."""
    out = {}
    for path in tracked("playbooks/**/*.yml"):
        docs = yaml_load.load(path.read_text()) or []
        for play in docs if isinstance(docs, list) else []:
            for task in play.get("tasks") or []:
                args = task.get("ansible.builtin.include_role") or {}
                if args.get("tasks_from") == "people":
                    out[args["name"]] = path.relative_to(ROOT / "playbooks").as_posix()
    return out


def tags(node):
    value = node.get("tags") or []
    return [value] if isinstance(value, str) else value


class PeopleTag(unittest.TestCase):
    def test_the_roster_has_consumers(self):
        self.assertTrue({"disk_quota", "podman", "slurm_usage_report", "cluster_bot"} <= consumers())

    def test_every_play_running_a_roster_consumer_carries_the_people_tag(self):
        wanted = consumers()
        missing = sorted(
            f"{path.relative_to(ROOT)}: {entry.get('role') or entry.get('name')}"
            for path, play, entry in plays()
            if (entry.get("role") or entry.get("name")) in wanted
            and "people" not in tags(play) + tags(entry)
            and not tags_itself(entry.get("role") or entry.get("name"))
            and not holders_only(entry.get("role") or entry.get("name"))
        )
        self.assertEqual(missing, [], "tag the play (or the role's entry) people")

    def test_the_roster_playbook_runs_what_the_tag_reaches_and_no_more(self):
        """playbooks/roster.yml imports each playbook of the whole deploys with a play the
        people tag reaches, once, in the deploys' order: a tag run of slurm-cluster.yml
        went through every other component too, 40 minutes on 32 hosts (2026-12-17)."""

        share = shares()

        def carries(play, rel):
            """The playbooks that stand for what the tag reaches of PLAY, which REL holds."""
            if "people" in tags(play):
                return {rel}
            entries = [e if isinstance(e, dict) else {"role": e} for e in play.get("roles") or []]
            roles = [(e.get("role") or e.get("name"), "people" in tags(e)) for e in entries]
            return {rel if tag else share.get(role, rel) for role, tag in roles if tag or tags_itself(role)}

        def reached(rel, tagged=False):
            """The playbooks REL runs at any depth with a play the tag reaches, in order."""
            path, found = ROOT / "playbooks" / rel, []
            if not path.is_file():
                return found  # a submodule's
            for play in yaml_load.load(path.read_text()) or []:
                tag = tagged or "people" in tags(play)
                if "import_playbook" in play:
                    found += reached((Path(rel).parent / play["import_playbook"]).as_posix(), tag)
                else:
                    found += [rel] if tag else sorted(carries(play, rel))
            return list(dict.fromkeys(found))

        listed = reached("roster.yml")
        self.assertIn("generic/authentication.yml", listed)
        for deploy in DEPLOYS:
            order = reached(Path(deploy).name)
            with self.subTest(deploy=deploy):
                self.assertEqual(sorted(set(order) - set(listed)), [], "import it in playbooks/roster.yml")
                self.assertEqual([i for i in listed if i in order], order, "in the deploy's order")
        plays = yaml_load.load((ROOT / "playbooks/roster.yml").read_text())
        imports = [p["import_playbook"] for p in plays if "import_playbook" in p]
        self.assertEqual(len(imports), len(set(imports)), "each once")
        self.assertEqual([i for i in imports if not reached(i, "authentication" in i)], [], "reads no roster")

    def test_an_older_package_is_refused_before_the_roster_writes(self):
        """2026-12-24: the refusal came at the fourth play or so, and left half an account."""
        text = lambda rel: (ROOT / rel).read_text() if (ROOT / rel).is_file() else None  # noqa: E731
        first = yaml_load.load(text("playbooks/roster.yml"))[0]
        self.assertIn("people", first["tags"])
        [entry] = first["roles"]
        self.assertEqual(entry["role"], "cluster_tools_lib")
        roles = set()
        for rel in repo_files.imports(text, "playbooks/roster.yml"):
            for play in yaml_load.load(text(rel) or "") or []:
                roles |= {e if isinstance(e, str) else e.get("role") for e in play.get("roles") or []}
                # A share with files of its own too (tasks_from people): its role comes with it.
                roles |= {t["ansible.builtin.include_role"]["name"] for t in play.get("tasks") or []
                          if (t.get("ansible.builtin.include_role") or {}).get("tasks_from") == "people"}  # fmt: skip
        used = subprocess.run(
            [sys.executable, str(ROOT / "scripts/deepops/tool_modules.py"), "roles", *sorted(roles - {"cluster_tools_lib"})],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
        self.assertEqual(entry["cluster_tools_lib_ahead"], sorted(json.loads(used.stdout)["roles"]))

    def test_the_holders_of_a_role_are_no_roster_run(self):
        self.assertTrue({"sshd", "ssh_rate", "break_glass"} <= {r for r in consumers() if holders_only(r)})
        self.assertFalse(holders_only("disk_quota"))

    def test_a_role_tagging_itself_tags_all_its_roster_share_needs(self):
        """2026-12-18: cluster_sudoers' tagged tasks read the groups an untagged task looked up."""
        names, missing = derived_names(), []
        for role in sorted(r for r in consumers() | {"people"} if tags_itself(r)):
            reach = tag_reach.Role(role, skip=NOT_A_ROSTER_RUN)
            for i, why in sorted(reach.wanted(names).items()):
                if not reach.tagged(i, "people") and not reach.tagged(i, "always"):
                    file, task, _ = reach.tasks[i]
                    missing.append(f"roles/{role}/tasks/{file}: {task.get('name')} ({why})")
            missing += [
                f"roles/{role}/tasks/{f}: {n} reads {v}, made by {m} alone"
                for f, n, v, m in reach.unmade("people")
            ]
        self.assertEqual(missing, [], "tag them people")

    def test_a_share_with_files_of_its_own_is_the_roles_whole_share(self):
        """roles/slurm tasks/people.yml: every task of the role that reads the roster is in a
        file it includes, the role's own run includes the same files, and none of them needs
        what the rest of the role leaves behind, which a roster run no longer runs."""
        found = {p.parent.parent.name for p in tracked("roles/*/tasks/people.yml")}
        self.assertEqual(found, set(shares()), "one playbook runs it, for playbooks/roster.yml")
        self.assertIn("slurm", found)
        for role in sorted(found):
            reach, names = tag_reach.Role(role, skip=NOT_A_ROSTER_RUN), derived_names()
            own, other = reach.included("people.yml"), reach.included("main.yml")
            with self.subTest(role=role):
                self.assertEqual(
                    [
                        f"{reach.tasks[i][0]}: {reach.tasks[i][1].get('name')} ({why})"
                        for i, why in sorted(reach.wanted(names).items())
                        if reach.tasks[i][0] not in own and not why.startswith("includes ")
                    ],
                    [],
                    "have tasks/people.yml include its file",
                )
                self.assertEqual(sorted(own - other - {"people.yml"}), [], "the role's own run has them too")
                made = {n: f for f, t, _ in reach.tasks if f not in own for n in reach.makes(t)}
                needs = {(f, n, made[n]) for i, (f, t, _) in enumerate(reach.tasks) if f in own
                         for n in reach.reads(i) & made.keys()}  # fmt: skip
                self.assertEqual(sorted(needs), [], "made by a file a roster run does not run")

    def test_no_play_tags_a_container_runtime_whole(self):
        self.assertTrue(set(RUNTIMES) <= consumers())
        whole = [
            f"{path.relative_to(ROOT)}: {entry['role']}"
            for path, play, entry in plays()
            if entry.get("role") in RUNTIMES and "people" in tags(play) + tags(entry)
        ]
        self.assertEqual(whole, [])

    def reached(self, role, *args, **settings):
        """The tasks a `--tags people` preview of ROLE runs on this host."""
        base = local_scratch.directory("people-tag")
        self.addCleanup(local_scratch.remove, base)
        (base / "play.yml").write_text(PLAY.replace("ROLE", role))
        settings = {"people": {"a": {"uid": 64001, "status": "active"}}, **settings}
        done = subprocess.run(
            [str(Path(sys.executable).with_name("ansible-playbook")), "-i", "localhost,", "--check",
             "--tags", "people", str(base / "play.yml"), "-e", json.dumps(settings)],
            cwd=ROOT, capture_output=True, text=True, env=unrecorded.env(), timeout=unrecorded.TIMEOUT,
        )  # fmt: skip
        return done.returncode, re.findall(r"(?m)^TASK \[(?:\w+ : )?(.*?)\] \*", done.stdout), done.stdout

    @controller_platform.ported(*RUNTIMES)
    def test_a_roster_change_reaches_the_per_person_tasks_alone(self):
        base = local_scratch.directory("people-tag-dirs")
        self.addCleanup(local_scratch.remove, base)
        enroot = {f"enroot_{k}_path": f"{base}/{k}/user-$(id -u)" for k in ("runtime", "cache", "data")}
        rc, ran, out = self.reached("enroot", **enroot)
        self.assertEqual(rc, 0, out[-3000:])
        self.assertIn("Close the parents of the per-user directories", ran)
        self.assertEqual(ran[-1], "Keep the per-user directories (tmpfiles.d)")
        # Not this host's SELinux: localhost runs by the environment's Python, which has no bindings.
        rc, podman, out = self.reached("podman", podman_storage_root=f"{base}/podman", deepops_selinux=False)
        self.assertEqual(rc, 0, out[-3000:])
        self.assertIn("Write the subordinate UID and GID ranges", podman)
        self.assertEqual(podman[-1], "Keep each user's storage directory (tmpfiles.d)")
        for name in ran + podman:
            self.assertNotRegex(name, r"(?i)install|package|record|release")

    @controller_platform.ported(*RUNTIMES)
    def test_a_shared_parent_is_refused_before_any_change(self):
        for role, settings in (
            ("enroot", {"enroot_data_path": "/tmp/enroot-$(id -u)"}),
            ("podman", {"podman_storage_root": "/var/tmp"}),
        ):
            rc, ran, out = self.reached(role, **settings)
            self.assertNotEqual(rc, 0, role)
            self.assertEqual(ran[-1], "Refuse a parent other programs use")
            self.assertIn("Nothing was changed", re.sub(r"\s+", " ", out))
            self.assertNotRegex(out, r"(?m)^changed:")


if __name__ == "__main__":
    unittest.main()
