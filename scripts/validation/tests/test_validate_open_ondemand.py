"""Unit tests for validate_open_ondemand.py (no network, no packages): it asks as a
browser does, and refuses to run unprivileged (2026-11-23: both read as portal faults)."""

import importlib.util
import io
import os
import unittest
import urllib.error
from contextlib import redirect_stderr
from email.message import Message
from unittest import mock

SCRIPTS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("vood", os.path.join(SCRIPTS_DIR, "validate_open_ondemand.py"))
vood = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vood)


class Login(unittest.TestCase):
    def run_login(self, status, location):
        headers = Message()
        headers["Location"] = location
        seen = {}

        def open_(request, timeout):
            seen["accept"] = request.get_header("Accept")
            raise urllib.error.HTTPError(request.full_url, status, "", headers, io.BytesIO())

        result = {"errors": []}
        cert = {"notAfter": "Dec 31 23:59:59 2099 GMT"}
        with (
            mock.patch.object(vood.socket, "create_connection"),
            mock.patch.object(vood.ssl, "create_default_context") as ctx,
            mock.patch.object(vood.urllib.request, "build_opener") as opener,
        ):
            ctx.return_value.wrap_socket.return_value.__enter__.return_value.getpeercert.return_value = cert
            opener.return_value.open.side_effect = open_
            vood.check_tls_and_login(result, "https://portal.example:8443", "portal.example", 8443, 30)
        return result, seen

    def test_it_asks_as_a_browser_and_expects_the_login_redirect(self):
        result, seen = self.run_login(302, "https://portal.example:8443/dex/auth?client_id=x")
        self.assertIn("text/html", seen["accept"], "mod_auth_openidc answers a non-browser with 401")
        self.assertEqual(result["errors"], [])

    def test_a_401_is_a_failure(self):
        result, _ = self.run_login(401, "")
        self.assertTrue(result["errors"])


class Packages(unittest.TestCase):
    def test_only_installed_packages_count(self):
        # dpkg-query output as it is: three status characters, then the fields.
        listing = (
            "ii  ondemand 4.2.5\nii  ondemand-dex 2.45.1.2\nrc  ondemand-nginx 1.28.0\nii  nodejs 22.23.5-1\n"
        )

        def run(argv):
            return (0, listing, "") if argv[0] == "dpkg-query" else (0, "", "")

        result = {"errors": []}
        with mock.patch.object(vood, "run", side_effect=run):
            vood.check_packages(result, "4.2.5")
        self.assertEqual(
            result["packages"], {"ondemand": "4.2.5", "ondemand-dex": "2.45.1.2", "nodejs": "22.23.5-1"}
        )
        self.assertEqual(
            result["errors"], ["ondemand-nginx is not installed", "ondemand-passenger is not installed"]
        )


class Ports(unittest.TestCase):
    def check(self, listing):
        result = {"errors": []}
        with mock.patch.object(vood, "run", return_value=(0, listing, "")):
            vood.check_ports(result, 8443)
        return result["errors"]

    def test_dex_on_loopback_passes_and_on_every_address_fails(self):
        # ss -Hlnt as it prints them.
        good = ("LISTEN 0 511 *:8443 *:*\nLISTEN 0 4096 127.0.0.1:5556 0.0.0.0:*\n"
                "LISTEN 0 4096 127.0.0.1:5558 0.0.0.0:*\nLISTEN 0 4096 [::1]:5558 [::]:*\n")  # fmt: skip
        self.assertEqual(self.check(good), [])
        bad = "LISTEN 0 511 *:8443 *:*\nLISTEN 0 4096 127.0.0.1:5556 0.0.0.0:*\nLISTEN 0 4096 *:5558 *:*\n"
        self.assertEqual(self.check(bad), ["Dex listens on *:5558; it serves on loopback only"])
        self.assertTrue(self.check("LISTEN 0 4096 [::]:5558 [::]:*\nLISTEN 0 511 *:8443 *:*\n"))
        self.assertEqual(
            self.check("LISTEN 0 4096 127.0.0.1:5558 0.0.0.0:*\n"), ["nothing listens on port 8443"]
        )


class Privilege(unittest.TestCase):
    def test_unprivileged_it_refuses_instead_of_reporting_differences(self):
        err = io.StringIO()
        with mock.patch.object(vood.os, "geteuid", return_value=1000), redirect_stderr(err):
            self.assertEqual(vood.main(["--url", "https://portal.example:8443"]), 2)
        self.assertIn("sudo", err.getvalue())


if __name__ == "__main__":
    unittest.main()
