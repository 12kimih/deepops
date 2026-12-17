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

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "lib"))
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import local_scratch  # noqa: E402
import unrecorded  # noqa: E402
from repo_files import DEPLOYS  # noqa: E402
from repo_scan import tracked  # noqa: E402
import controller_platform  # noqa: E402

# The roles a job's containers run on.
RUNTIMES = ("enroot", "podman")
PLAY = """
- hosts: localhost
  connection: local
  roles: [ROLE]
"""

# The roster's own roles (they define it or make the accounts, tagged by themselves) and
# the shared defaults that only name a derived setting.
OWNERS = {"people", "people_defaults", "local_accounts", "directory_defaults", "slack_defaults"}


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
        for name, value in (yaml.safe_load(path.read_text()) or {}).items():
            out[(role_of(path), name)] = str(value)
    return out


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
        docs = yaml.safe_load(path.read_text()) or []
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
        )
        self.assertEqual(missing, [], "tag the play (or the role's entry) people")

    def test_the_roster_playbook_runs_what_the_tag_reaches_and_no_more(self):
        """playbooks/roster.yml imports each playbook of the whole deploys with a play the
        people tag reaches, once, in the deploys' order: a tag run of slurm-cluster.yml
        went through every other component too, 40 minutes on 32 hosts (2026-12-17)."""

        def carries(play):
            entries = [e if isinstance(e, dict) else {"role": e} for e in play.get("roles") or []]
            return "people" in tags(play) or any(
                "people" in tags(e) or tags_itself(e.get("role") or e.get("name")) for e in entries
            )

        def reached(rel, tagged=False):
            """The playbooks REL runs at any depth with a play the tag reaches, in order."""
            path, found = ROOT / "playbooks" / rel, []
            if not path.is_file():
                return found  # a submodule's
            for play in yaml.safe_load(path.read_text()) or []:
                tag = tagged or "people" in tags(play)
                if "import_playbook" in play:
                    found += reached((Path(rel).parent / play["import_playbook"]).as_posix(), tag)
                elif tag or carries(play):
                    found.append(rel)
            return list(dict.fromkeys(found))

        listed = reached("roster.yml")
        self.assertIn("generic/authentication.yml", listed)
        for deploy in DEPLOYS:
            order = reached(Path(deploy).name)
            with self.subTest(deploy=deploy):
                self.assertEqual(sorted(set(order) - set(listed)), [], "import it in playbooks/roster.yml")
                self.assertEqual([i for i in listed if i in order], order, "in the deploy's order")
        imports = [p["import_playbook"] for p in yaml.safe_load((ROOT / "playbooks/roster.yml").read_text())]
        self.assertEqual(len(imports), len(set(imports)), "each once")
        self.assertEqual([i for i in imports if not reached(i, "authentication" in i)], [], "reads no roster")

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
        rc, podman, out = self.reached("podman", podman_storage_root=f"{base}/podman")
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
