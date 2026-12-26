"""cluster_tools.bot_serve: the bot's one forced command runs a service only from a file
of root's that nobody else may write, with the rest of the request as that service's
own, and every service splits its request the same way."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "roles/cluster_tools_lib/files"))
from cluster_tools import bot_serve  # noqa: E402

ME = os.getuid()  # root's part in the tests: the files are the test's own


class Dispatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "services")
        os.mkdir(self.dir, 0o755)
        self.offer("bans", ["/usr/local/sbin/cluster-bans", "serve"])

    def offer(self, name, argv, mode=0o644):
        path = os.path.join(self.dir, name + ".json")
        Path(path).write_text(json.dumps({"argv": argv}))
        os.chmod(path, mode)
        return path

    def test_the_first_word_picks_the_service_and_the_rest_is_its_request(self):
        argv, request = bot_serve.resolve(self.dir, "bans unban 203.0.113.7 'two words'", owner=ME)
        self.assertEqual(argv, ["/usr/local/sbin/cluster-bans", "serve"])
        self.assertEqual(request, "unban 203.0.113.7 'two words'", "quoting survives the hop")

    def test_what_is_not_offered_or_not_safe_is_refused(self):
        self.offer("open", ["/bin/sh"], mode=0o666)
        self.offer("relative", ["sh", "-c", "x"])
        os.symlink(os.path.join(self.dir, "bans.json"), os.path.join(self.dir, "linked.json"))
        for request in (
            "quota list",
            "../bans list",
            "",
            "Bans list",
            "open x",
            "relative",
            "linked list",
        ):
            with self.subTest(request=request), self.assertRaises(bot_serve.Error):
                bot_serve.resolve(self.dir, request, owner=ME)
        with self.assertRaises(bot_serve.Error):
            bot_serve.resolve(self.dir, "bans list", owner=ME + 1)  # not the owner's files
        os.chmod(self.dir, 0o777)
        with self.assertRaises(bot_serve.Error):
            bot_serve.resolve(self.dir, "bans list", owner=ME)

    def test_a_service_file_that_names_no_words_is_refused_and_hides_no_other(self):
        """A text for the list of words was taken as its letters, and a file that is no object
        ended `offers` with a traceback, so the deploy saw none of the host's services."""
        for name, text in (
            ("letters", '{"argv": "/bin/sh"}'),
            ("listed", '["/bin/sh"]'),
            ("nothing", "null"),
        ):
            path = os.path.join(self.dir, name + ".json")
            Path(path).write_text(text)
            os.chmod(path, 0o644)
            with self.subTest(name=name), self.assertRaisesRegex(bot_serve.Error, "argv must be a list"):
                bot_serve.resolve(self.dir, name, owner=ME)
        self.assertEqual(bot_serve.offers(self.dir, owner=ME), ["bans"])

    def test_a_quote_left_open_is_a_refusal(self):
        said = "not a request: .*No closing quotation"
        with self.assertRaisesRegex(bot_serve.Error, said):
            bot_serve.request("unban 'x", {"unban": (1,)})
        with self.assertRaisesRegex(bot_serve.Error, said):
            bot_serve.resolve(self.dir, "bans 'x", owner=ME)

    def test_a_service_takes_only_the_operations_and_counts_it_allows(self):
        arity = {"list": (0, 1), "unban": (1,)}
        self.assertEqual(bot_serve.request("unban 192.0.2.1", arity), ["unban", "192.0.2.1"])
        self.assertEqual(bot_serve.request("list", arity), ["list"])
        for bad in ("", "unban", "unban a b", "sweep", "list a b", "rm -rf /"):
            with self.subTest(request=bad), self.assertRaises(bot_serve.Error):
                bot_serve.request(bad, arity)

    def test_the_service_runs_in_a_clean_environment_with_only_its_request(self):
        real = bot_serve.resolve
        env = {"SSH_ORIGINAL_COMMAND": "bans list alice", "LD_PRELOAD": "/tmp/x.so", "PATH": "/tmp"}
        with mock.patch.dict(os.environ, env), mock.patch("cluster_tools.proc.become") as become, \
                mock.patch.object(bot_serve, "resolve", lambda d, o: real(d, o, owner=ME)):  # fmt: skip
            bot_serve.main(["cluster-bot-serve", self.dir])
        argv, environment = become.call_args.args
        self.assertEqual(argv, ["/usr/local/sbin/cluster-bans", "serve"])
        self.assertEqual(
            environment, {"PATH": bot_serve.PATH, "LANG": "C.UTF-8", "SSH_ORIGINAL_COMMAND": "list alice"}
        )

    def test_a_bad_request_is_refused_with_its_reason_and_nothing_runs(self):
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "quota list"}), \
                mock.patch("cluster_tools.proc.become") as become:  # fmt: skip
            self.assertEqual(bot_serve.main(["cluster-bot-serve", self.dir]), 2)
        become.assert_not_called()

    def test_offers_names_the_services_it_would_run_and_runs_none(self):
        self.offer("shared-data", ["/usr/local/sbin/shared-data", "serve"])
        self.offer("open", ["/bin/sh"], mode=0o666)
        self.offer("relative", ["sh", "-c", "x"])
        self.assertEqual(bot_serve.offers(self.dir, owner=ME), ["bans", "shared-data"])
        self.assertEqual(bot_serve.offers(os.path.join(self.dir, "gone"), owner=ME), [])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "offers"}), \
                mock.patch("cluster_tools.proc.become") as become, contextlib.redirect_stdout(out), \
                mock.patch.object(bot_serve, "offers", lambda d: ["bans"]):  # fmt: skip
            self.assertEqual(bot_serve.main(["cluster-bot-serve", self.dir]), 0)
        become.assert_not_called()
        self.assertEqual(json.loads(out.getvalue()), {"offers": ["bans"]})

    def test_a_key_limited_to_its_services_reaches_those_alone(self):
        """Another client of the bot's way in (roles/cluster_bot_access
        cluster_bot_access_clients) is forced to the dispatcher with its services named:
        any other request is refused before a file is read, and offers names only those."""
        self.offer("scratch-cleanup", ["/usr/local/libexec/scratch-space-purge", "/etc/c.json", "serve"])
        real = bot_serve.resolve
        limited = ["cluster-bot-serve", self.dir, "scratch-cleanup"]
        with mock.patch("cluster_tools.proc.become") as become, \
                mock.patch.object(bot_serve, "resolve", lambda d, o: real(d, o, owner=ME)):  # fmt: skip
            for request in ("bans list", "bans unban 192.0.2.1", "", "'scratch-cleanup", "shared-data x"):
                with self.subTest(request=request), mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": request}), \
                        contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
                    self.assertEqual(bot_serve.main(limited), 2)
            become.assert_not_called()
            with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "scratch-cleanup removed"}):
                bot_serve.main(limited)
        argv, environment = become.call_args.args
        self.assertEqual(argv, ["/usr/local/libexec/scratch-space-purge", "/etc/c.json", "serve"])
        self.assertEqual(environment["SSH_ORIGINAL_COMMAND"], "removed")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "offers"}), contextlib.redirect_stdout(out), \
                mock.patch.object(bot_serve, "offers", lambda d: ["bans", "scratch-cleanup"]):  # fmt: skip
            self.assertEqual(bot_serve.main(limited), 0)
        self.assertEqual(json.loads(out.getvalue()), {"offers": ["scratch-cleanup"]})

    def test_the_services_named_are_names(self):
        with mock.patch("cluster_tools.proc.become") as become, contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "bans list"}):  # fmt: skip
            for argv in (["cluster-bot-serve"], ["cluster-bot-serve", self.dir, "../bans"],
                         ["cluster-bot-serve", self.dir, "offers"], ["cluster-bot-serve", self.dir, "Bans"]):  # fmt: skip
                with self.subTest(argv=argv):
                    self.assertEqual(bot_serve.main(argv), 2)
        become.assert_not_called()

    def test_every_client_asks_with_the_same_ssh_command(self):
        argv = bot_serve.client_argv("192.0.2.9", "/k", "cluster-bot", "/kh", "scratch-cleanup removed")
        self.assertEqual(argv[:6], ["ssh", "-F", "none", "-T", "-i", "/k"])
        self.assertEqual(argv[-2:], ["cluster-bot@192.0.2.9", "scratch-cleanup removed"])
        for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/kh",
                       "GlobalKnownHostsFile=none", "IdentitiesOnly=yes"):  # fmt: skip
            self.assertIn(option, argv)


if __name__ == "__main__":
    unittest.main()
