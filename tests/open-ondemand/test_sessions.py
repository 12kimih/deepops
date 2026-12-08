"""How long a portal login lasts (open_ondemand_session_*): the generator gets the site's
limits in seconds, the logins are kept in files (Apache's shared memory forgot every one
at a restart, 2026-12-08), and closing the browser ends one unless the site says not."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "open-ondemand"))
import test_access_log as portal  # noqa: E402

WEEK = {"open_ondemand_session_idle_hours": 168, "open_ondemand_session_max_hours": 720,
        "open_ondemand_session_persistent": True}  # fmt: skip


class Sessions(unittest.TestCase):
    def test_the_default_is_the_portals_own_eight_hours(self):
        config = portal.portal_yml()
        self.assertEqual(
            (config["oidc_session_inactivity_timeout"], config["oidc_session_max_duration"]), (28800, 28800)
        )
        self.assertEqual(config["oidc_settings"]["OIDCSessionType"], "server-cache")

    def test_a_site_keeps_logins_longer(self):
        config = portal.portal_yml(**WEEK)
        self.assertEqual(
            (config["oidc_session_inactivity_timeout"], config["oidc_session_max_duration"]),
            (604800, 2592000),
        )
        self.assertEqual(config["oidc_settings"]["OIDCSessionType"], "server-cache:persistent")

    @unittest.skipUnless(portal.GENERATE.is_file(), "OOD's portal generator is not installed here")
    def test_apache_gets_each_setting_once(self):
        lines = [
            line.strip() for line in portal.Generated.generate(self, portal.portal_yml(**WEEK)).splitlines()
        ]
        for line in ("OIDCSessionInactivityTimeout 604800", "OIDCSessionMaxDuration 2592000",
                     "OIDCSessionType server-cache:persistent", "OIDCCacheType file",
                     "OIDCCacheDir /var/cache/apache2/mod_auth_openidc/sessions"):  # fmt: skip
            self.assertEqual(lines.count(line), 1, line)


if __name__ == "__main__":
    unittest.main()
