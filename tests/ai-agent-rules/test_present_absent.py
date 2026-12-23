"""roles/ai_agent_rules: present installs the approved rules for both agents and claims
the files; absent removes exactly those (a directory once empty), and again changes
nothing. A host whose files predate the claim gives them up only in the role's shape. The
role itself, run by Ansible on a scratch directory, root's ownership mapped to the user."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "deepops"))
import unrecorded  # noqa: E402

RULES = "<!-- cluster-agent-rules -->\n# Rules\n\n- one rule\n"


class PresentAbsent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        roles = self.base / "roles"
        shutil.copytree(ROOT / "roles/ai_agent_rules", roles / "ai_agent_rules")
        for path in (roles / "ai_agent_rules/tasks").glob("*.yml"):
            text = path.read_text().replace("owner: root", f'owner: "{os.getuid()}"')
            path.write_text(text.replace("group: root", f'group: "{os.getgid()}"'))
        (self.base / "rules.md").write_text(RULES)
        self.etc = self.base / "etc"
        self.claude = self.etc / "claude-code/CLAUDE.md"
        self.codex = self.etc / "codex/requirements.toml"
        self.gemini = self.etc / "gemini-cli/settings.json"
        self.opencode = self.etc / "opencode/opencode.json"
        self.rules_dir = self.etc / "ai-agent-rules"
        self.record = self.base / "record.fact"
        self.playbook = self.base / "play.yml"
        self.playbook.write_text(yaml.safe_dump([{
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": {
                "ansible_python_interpreter": sys.executable,
                "ai_agent_rules_url": (self.base / "rules.md").as_uri(),
                "ai_agent_rules_sha256": hashlib.sha256(RULES.encode()).hexdigest(),
                "ai_agent_rules_claude_file": str(self.claude),
                "ai_agent_rules_codex_file": str(self.codex),
                "ai_agent_rules_gemini_file": str(self.gemini),
                "ai_agent_rules_opencode_file": str(self.opencode),
                "ai_agent_rules_dir": str(self.rules_dir),
                "component_record_path": str(self.record),
                "component_record_become": False,
                "maintenance_reboot_requests_dir": str(self.base / "reboot-requests"),
                "ai_agent_rules_watch_hosts": [],  # no watch here (roles/pin_watch installs units)
            },
            "roles": ["ai_agent_rules"],
        }]))  # fmt: skip

    def play(self, state, ok=True):
        env = unrecorded.env(ANSIBLE_ROLES_PATH=f"{self.base / 'roles'}:{ROOT / 'roles'}", TMPDIR=str(self.base),
                             ANSIBLE_LOCALHOST_WARNING="false", ANSIBLE_INVENTORY_UNPARSED_WARNING="false")  # fmt: skip
        done = subprocess.run([str(Path(sys.executable).parent / "ansible-playbook"), "-i", "localhost,", str(self.playbook), "-e",
                               json.dumps({"ai_agent_rules_state": state})], cwd=ROOT, capture_output=True,
                              text=True, env=env, timeout=unrecorded.TIMEOUT)  # fmt: skip
        out = done.stdout + done.stderr
        self.assertEqual(done.returncode == 0, ok, out[-4000:])
        return int(re.search(r"changed=(\d+)", out).group(1))

    def test_present_absent_and_absent_again(self):
        self.assertGreater(self.play("present"), 0)
        self.assertEqual(self.claude.read_text(), RULES)
        self.assertIn("additional_developer_instructions", self.codex.read_text())
        # Every other agent reads the same rules: the files as published, and each
        # agent's system settings pointing at them.
        self.assertEqual((self.rules_dir / "AGENTS.md").read_text(), RULES)
        self.assertEqual((self.rules_dir / "gemini/GEMINI.md").read_text(), RULES)
        gemini = json.loads(self.gemini.read_text())
        self.assertEqual(gemini, {"context": {"includeDirectories": [str(self.rules_dir / "gemini")]}})
        opencode = json.loads(self.opencode.read_text())
        self.assertEqual(opencode["instructions"], [str(self.rules_dir / "AGENTS.md")])
        self.assertEqual(self.play("present"), 0, "a converged rerun changes nothing")
        self.assertGreater(self.play("absent"), 0)
        files = (self.claude, self.codex, self.gemini, self.opencode, self.rules_dir / "AGENTS.md")
        self.assertFalse(any(f.exists() for f in files))
        self.assertFalse(any(f.parent.exists() for f in files), "the emptied directories go")
        self.assertEqual(json.loads(self.record.read_text())["items"], {})
        self.assertEqual(self.play("absent"), 0, "absent again is a no-op")

    def test_absent_keeps_what_else_is_in_the_directories(self):
        self.play("present")
        other = self.claude.parent / "managed-settings.json"
        other.write_text("{}\n")
        self.play("absent")
        self.assertFalse(self.claude.exists())
        self.assertTrue(other.exists(), "a file the role did not write stays, and its directory")

    def test_files_from_before_the_claim_go_only_in_the_roles_shape(self):
        self.play("present")
        self.record.unlink()  # a host deployed before the role claimed its files
        self.play("absent")
        self.assertFalse(self.claude.exists() or self.codex.exists(), "adopted by their shape")
        for path, text in ((self.claude, "# a site's own rules\n"), (self.codex, 'model = "x"\n')):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.assertEqual(self.play("absent"), 0)
        self.assertTrue(self.claude.exists() and self.codex.exists(), "a site's own files stay")

    def test_a_bad_state_is_refused(self):
        self.play("off", ok=False)
        self.assertFalse(self.claude.exists())


if __name__ == "__main__":
    unittest.main()
