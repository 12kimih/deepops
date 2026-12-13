"""scripts/docs/site/agent_rules.py and urls.py: the agent rules as one file, every
link absolute."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitekit  # noqa: E402
import agent_rules  # noqa: E402
import blocks  # noqa: E402
import urls  # noqa: E402

BASE = "https://x.example/docs/"


class SiteUrlTests(unittest.TestCase):
    def test_page_url(self):
        cases = {
            ("policy/ai-agents.md", "index.md#디버깅"): BASE + "policy/#디버깅",
            ("policy/ai-agents.md", "../reference/slurm.md#qos"): BASE + "reference/slurm/#qos",
            ("news/posts/x.md", "../../start/connect.md"): BASE + "start/connect/",
            ("news/posts/x.md", "../../start/connect.md#a-b"): BASE + "start/connect/#a-b",
            ("index.md", "help.md"): BASE + "help/",
            ("help.md", "index.md"): BASE,
            ("help.md", "https://slurm.schedmd.com/"): "https://slurm.schedmd.com/",
            ("help.md", "#here"): "#here",
        }
        for (page, target), expected in cases.items():
            self.assertEqual(urls.page_url(BASE, page, target), expected, (page, target))


class ExportTests(unittest.TestCase):
    def test_a_site_page_is_self_contained(self):
        with sitekit.site() as root:
            text = agent_rules.export(root)
        self.assertTrue(text.startswith(agent_rules.MARKER))
        self.assertNotIn("--8<--", text)
        self.assertNotIn("!!! ", text)
        self.assertNotIn("GENERATED", text)
        self.assertIsNone(re.search(r"\]\((?!https?://)[^)]*\)", text), "relative link left")
        self.assertIn("`sbatch`", text, "the snippet it includes")
        self.assertIn("https://docs.example.org/policy/rules/#gpu-idle", text)

    def test_the_rules_in_a_file_of_their_own_are_exported_and_shown_on_the_page(self):
        with sitekit.site() as root:
            (root / "snippets/agent-prompt.md").write_text(
                '# Rules\n\n--8<-- "job-rules.md"\n\nsee [x](rules.md)\n\n```bash\nsq\n```\n'
            )
            page = root / "docs" / agent_rules.PAGE
            marks = ("<!-- BEGIN GENERATED: agents:prompt -->\n", "<!-- END GENERATED: agents:prompt -->\n")
            page.write_text("# 사람을 위한 안내\n\n" + "".join(marks))
            blocks.stale_pages(sitekit.data(), root, write=True)
            shown, text = page.read_text(), agent_rules.export(root)
        self.assertNotIn("사람을 위한", text)
        self.assertIn("Edit snippets/agent-prompt.md, not this file", text)
        self.assertIn("(https://docs.example.org/policy/rules/)", text)
        self.assertIn("\n````markdown\n# Rules\n", shown, "a fence longer than the one inside")
        self.assertIn("[x](rules.md)", shown, "the site's address is not written into the page")
        self.assertEqual(blocks.in_code(shown.split("\n")).count(False), 5)

    def test_the_marker_is_the_roles(self):
        """The role finds the file by its first line: one value, the role's default."""
        self.assertIn(f'ai_agent_rules_marker: "{agent_rules.MARKER}"', agent_rules.ROLE_DEFAULTS.read_text())

    def test_includes_and_admonitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs/policy").mkdir(parents=True)
            (root / "snippets").mkdir()
            (root / "zensical.toml").write_text(f'[project]\nsite_url = "{BASE}"\n')
            (root / "snippets/a.md").write_text("- rule [ref](../reference/slurm.md#q)\n")
            (root / "docs/policy/ai-agents.md").write_text(
                '# T\n\nbefore\n\n--8<-- "a.md"\n\nafter\n\n!!! note "Title"\n    body line\n\nend\n'
            )
            out = agent_rules.export(root, "abc123")
            self.assertIn("(abc123)", out)
            self.assertIn("before\n\n- rule [ref](https://x.example/docs/reference/slurm/#q)\n\nafter", out)
            self.assertIn("> **Title**\n> body line\n\nend", out)
            (root / "docs/policy/ai-agents.md").write_text('--8<-- "missing.md"\n')
            with self.assertRaises(FileNotFoundError):
                agent_rules.export(root)


class RevisionTests(unittest.TestCase):
    def test_the_stamp_is_the_last_commit_of_the_sources_not_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs/policy").mkdir(parents=True)
            (root / "snippets").mkdir()
            (root / "snippets/a.md").write_text("- rule\n")
            (root / "docs/policy/ai-agents.md").write_text('# T\n\n--8<-- "a.md"\n')
            (root / "zensical.toml").write_text(f'[project]\nsite_url = "{BASE}"\n')
            git = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-qm", "rules"], check=True)
            rules = subprocess.run(
                [*git, "rev-parse", "--short", "HEAD"], capture_output=True, text=True
            ).stdout.strip()
            self.assertEqual([p.name for p in agent_rules.sources(root)], ["ai-agents.md", "a.md"])
            (root / "other.md").write_text("x\n")
            subprocess.run([*git, "add", "-A"], check=True)
            subprocess.run([*git, "commit", "-qm", "other page"], check=True)
            self.assertEqual(agent_rules.revision(root), rules, "another page's commit leaves the stamp")
            (root / "snippets/a.md").write_text("- rule 2\n")
            subprocess.run([*git, "commit", "-qam", "snippet"], check=True)
            self.assertNotEqual(agent_rules.revision(root), rules, "a snippet's commit moves it")


if __name__ == "__main__":
    unittest.main()
