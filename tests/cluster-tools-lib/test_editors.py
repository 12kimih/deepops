"""cluster_tools.editors: every rule that spares or judges an editor's server knows the same ones."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import editors, login_leftovers, login_procs  # noqa: E402

HOME = "/home/user1"
# Where each editor's own sources and pages put its server (editors.SERVERS says which).
SERVERS = [
    ".vscode-server/cli/servers/Stable-abc/server/node", ".vscode-server/bin/abc/node", ".vscode-server-insiders/bin/abc/node",
    ".vscodium-server/bin/abc/node", ".vscodium-server-insiders/bin/abc/node", ".cursor-server/bin/abc/node", ".cursor-server/bin/linux-x64/abc/node",
    ".windsurf-server/bin/abc/node", ".devin-server/bin/abc/node", ".cache/JetBrains/RemoteDev/dist/a17_ideaIU/bin/idea",
    ".cache/JetBrains/RemoteDev/dist/a17_ideaIU/jbr/bin/java", ".zed_server/zed-remote-server-stable-0.217.3+stable.105.80433c",
]  # fmt: skip
# Installed with a server, or a person's own: never the server.
BESIDE = [".vscode-server/bin/abc/node_modules/@vscode/ripgrep/bin/rg", ".cursor-server/extensions/x/bin/gopls",
          ".cache/JetBrains/RemoteDev/dist/a17_ideaIU/plugins/x/bin/tool", ".zed_server/x"]  # fmt: skip
OTHERS = ["bin/node", ".vscode-server-old/bin/node", ".cache/JetBrains/x/bin/idea", "x/.vscode-server/node"]


class Editors(unittest.TestCase):
    def test_each_server_is_spared_and_what_it_starts_is_not(self):
        for path in SERVERS:
            with self.subTest(path=path):
                self.assertTrue(editors.is_server(f"{HOME}/{path}", HOME))
                self.assertTrue(editors.installed(f"{HOME}/{path}", HOME))
                self.assertTrue(editors.is_server(f"/data/user1/{path}", HOME + "/"), "the home a link")
                self.assertFalse(editors.is_server(f"/home/user2/{path}", HOME), "another's")
                self.assertTrue(editors.is_server(f"/home/user2/{path}", None), "whose home is not known")
        for path in BESIDE:
            self.assertFalse(editors.is_server(f"{HOME}/{path}", HOME), path)
            self.assertTrue(editors.installed(f"{HOME}/{path}", HOME), path)
        for path in OTHERS:
            for home in (HOME, "/"):
                self.assertFalse(editors.is_server(f"{HOME}/{path}", home), path)
                self.assertFalse(editors.installed(f"{HOME}/{path}", home), path)

    def test_the_io_rule_and_the_leftovers_rule_know_the_same(self):
        """2026-12-26: the I/O rule knew VS Code's two folders, the leftovers' rule six: a Cursor
        whose server read a large project was ended, and its windows with it."""
        with tempfile.TemporaryDirectory() as d:
            for n, path in enumerate(SERVERS + BESIDE):
                base = Path(d, str(n))
                base.mkdir()
                (base / "exe").symlink_to(f"{HOME}/{path}")
                process = mock.Mock(exe=f"{HOME}/{path}", argv=[])
                with mock.patch.object(login_procs, "home_of", lambda uid: HOME):
                    self.assertEqual(login_procs.editor_server(str(base), 2001), path in SERVERS, path)
                self.assertTrue(login_leftovers.is_ide(process, HOME), path)


if __name__ == "__main__":
    unittest.main()
