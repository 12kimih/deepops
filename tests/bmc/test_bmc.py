"""bmc_lan and bmc_cipher_privs (plugins/filter/bmc.py) on real `ipmitool lan print` output.

The privilege list is one level per entry of the BMC's cipher suite list, in order: a
BMC listing eleven suites prints eleven levels and four unused, so closing suites by
their IDs as positions would have opened suite 0 (no authentication) and left 17 open.
"""

import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("bmc", ROOT / "plugins" / "filter" / "bmc.py")
bmc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bmc)

LAN_PRINT = """\
Set in Progress         : Set Complete
Auth Type Support       : NONE MD2 MD5 PASSWORD
Auth Type Enable        : Callback : MD2 MD5 PASSWORD
                        : User     : MD2 MD5 PASSWORD
                        : Operator : MD2 MD5 PASSWORD
                        : Admin    : MD2 MD5 PASSWORD
                        : OEM      : MD2 MD5 PASSWORD
IP Address Source       : Static Address
IP Address              : 192.0.2.10
Subnet Mask             : 255.255.255.0
MAC Address             : 00:00:5e:00:53:01
SNMP Community String   : public
Default Gateway IP      : 192.0.2.1
Default Gateway MAC     : 00:00:00:00:00:00
802.1q VLAN ID          : Disabled
RMCP+ Cipher Suites     : 1,2,3,6,7,8,11,12,15,16,17
Cipher Suite Priv Max   : aaaaaaaaaaaXXXX
                        :     X=Cipher Suite Unused
                        :     a=ADMIN
Bad Password Threshold  : 3
"""


class Lan(unittest.TestCase):
    def test_fields(self):
        lan = bmc.bmc_lan(LAN_PRINT)
        self.assertEqual(lan["ipsrc"], "Static")
        self.assertEqual(lan["ipaddr"], "192.0.2.10")
        self.assertEqual(lan["netmask"], "255.255.255.0")
        self.assertEqual(lan["gateway"], "192.0.2.1")
        self.assertEqual(lan["snmp"], "public")
        self.assertEqual(lan["cipher_suites"], [1, 2, 3, 6, 7, 8, 11, 12, 15, 16, 17])
        self.assertEqual(lan["cipher_privs"], "aaaaaaaaaaaXXXX")

    def test_auth_per_level(self):
        auth = bmc.bmc_lan(LAN_PRINT)["auth"]
        self.assertEqual(set(auth), {"callback", "user", "operator", "admin", "oem"})
        self.assertEqual(auth["admin"], ["md2", "md5", "password"])

    def test_a_level_with_no_type(self):
        text = LAN_PRINT.replace(": User     : MD2 MD5 PASSWORD", ": User     : ")
        self.assertEqual(bmc.bmc_lan(text)["auth"]["user"], [])

    def test_missing_fields_are_empty(self):
        lan = bmc.bmc_lan("")
        self.assertEqual((lan["ipaddr"], lan["cipher_suites"]), ("", []))
        self.assertEqual(lan["auth"], dict.fromkeys(("callback", "user", "operator", "admin", "oem"), []))


class AuthEnables(unittest.TestCase):
    """LAN parameter 2 written whole: `lan set auth callback,user,operator,admin md5` sets
    admin alone (ipmitool compares each level with strcasecmp against the rest of the list)."""

    def test_support_and_current_bytes(self):
        lan = bmc.bmc_lan(LAN_PRINT)
        self.assertEqual(lan["auth_support"], ["none", "md2", "md5", "password"])
        # MD2, MD5 and PASSWORD: bits 1, 2 and 4
        self.assertEqual(lan["auth_enables"], ["0x16"] * 5)

    def test_md5_at_every_level_oem_included(self):
        lan = bmc.bmc_lan(LAN_PRINT)
        self.assertEqual(bmc.bmc_auth_enables(lan, ["MD5"]), ["0x04"] * 5)

    def test_empty_turns_ipmi15_off(self):
        self.assertEqual(bmc.bmc_auth_enables(bmc.bmc_lan(LAN_PRINT), []), ["0x00"] * 5)

    def test_a_bmc_without_ipmi15_is_converged_on_empty(self):
        """X14 boards ship with Auth Type Support empty and every level enabling none."""
        text = re.sub(r"(?m)^(Auth Type Support\s*:|(?:Auth Type Enable)?\s*: \w+ *:).*$", r"\1", LAN_PRINT)
        lan = bmc.bmc_lan(text)
        self.assertEqual(lan["auth_support"], [])
        self.assertEqual(bmc.bmc_auth_enables(lan, []), lan["auth_enables"])
        with self.assertRaisesRegex(ValueError, "does not support"):
            bmc.bmc_auth_enables(lan, ["md5"])

    def test_converged_reads_back_equal(self):
        text = LAN_PRINT
        for level in ("Callback", "User    ", "Operator", "Admin   ", "OEM     "):
            text = text.replace(f": {level} : MD2 MD5 PASSWORD", f": {level} : MD5")
        lan = bmc.bmc_lan(text)
        self.assertEqual(bmc.bmc_auth_enables(lan, ["md5"]), lan["auth_enables"])

    def test_an_unsupported_type_is_refused(self):
        lan = bmc.bmc_lan(LAN_PRINT.replace("NONE MD2 MD5 PASSWORD\n", "NONE PASSWORD\n", 1))
        with self.assertRaisesRegex(ValueError, "does not support .*'md5'"):
            bmc.bmc_auth_enables(lan, ["md5"])

    def test_an_unknown_type_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown"):
            bmc.bmc_auth_enables(bmc.bmc_lan(LAN_PRINT), ["sha1"])


class CipherPrivs(unittest.TestCase):
    def test_by_entry_not_by_id(self):
        lan = bmc.bmc_lan(LAN_PRINT)
        # entries 1,2,3,6,7,8,11,12,15,16,17: suite 3 is the third, 17 the eleventh
        self.assertEqual(bmc.bmc_cipher_privs(lan, [3, 17]), "XXaXXXXXXXaXXXX")

    def test_already_closed_is_unchanged(self):
        lan = bmc.bmc_lan(LAN_PRINT.replace("aaaaaaaaaaaXXXX", "XXaXXXXXXXaXXXX"))
        self.assertEqual(bmc.bmc_cipher_privs(lan, [3, 17]), lan["cipher_privs"])

    def test_a_suite_the_bmc_does_not_list_is_refused(self):
        with self.assertRaisesRegex(ValueError, r"\[0\]"):
            bmc.bmc_cipher_privs(bmc.bmc_lan(LAN_PRINT), [0, 3])

    def test_by_number(self):
        lan = bmc.bmc_lan(LAN_PRINT)
        self.assertEqual(bmc.bmc_cipher_privs(lan, [3, 12], "number"), "XXXaXXXXXXXXaXX")

    def test_by_number_a_suite_past_the_positions_is_refused(self):
        with self.assertRaisesRegex(ValueError, r"\[17\] have no position"):
            bmc.bmc_cipher_privs(bmc.bmc_lan(LAN_PRINT), [3, 17], "number")

    def test_an_unknown_index_is_refused(self):
        with self.assertRaisesRegex(ValueError, "entry"):
            bmc.bmc_cipher_privs(bmc.bmc_lan(LAN_PRINT), [3], "id")


class Addresses(unittest.TestCase):
    def test_hosts_with_a_bmc_address(self):
        hostvars = {"node-a": {"bmc_ipaddr": "192.0.2.11"}, "node-b": {"bmc_ipaddr": ""}, "node-c": {}}
        self.assertEqual(
            bmc.bmc_addresses(hostvars, ["node-a", "node-b", "node-c", "node-d"]), {"node-a": "192.0.2.11"}
        )


class Leg(unittest.TestCase):
    def test_a_leg_needs_its_interface_and_address(self):
        hostvars = {
            "head": {"bmc_mgmt_interface": "eth1", "bmc_mgmt_address": "192.0.2.1/24"},
            "half": {"bmc_mgmt_interface": "eth1", "bmc_mgmt_address": ""},
            "node": {},
        }
        self.assertEqual(
            [h for h in ("head", "half", "node", "gone") if bmc.bmc_has_leg(hostvars, h)], ["head"]
        )


class CipherReadback(unittest.TestCase):
    # The list written for [3, 17] by entry: under the number reading it opens 2 and 10.
    LAN = bmc.bmc_lan(LAN_PRINT.replace("aaaaaaaaaaaXXXX", "XXaXXXXXXXaXXXX"))

    def test_sessions_that_fit_the_entry_reading(self):
        usable = {0: False, 1: False, 2: False, 3: True, 17: True}
        self.assertEqual(bmc.bmc_cipher_readings(self.LAN, usable), {"entry": True, "number": False})

    def test_sessions_that_fit_the_number_reading(self):
        # 3 closed, 2 open (no encryption), 17 has no position by number: either way.
        usable = {0: False, 1: False, 2: True, 3: False, 17: True}
        self.assertEqual(bmc.bmc_cipher_readings(self.LAN, usable), {"entry": False, "number": True})
        self.assertEqual(bmc.bmc_cipher_unencrypted([s for s, ok in usable.items() if ok]), [2])

    def test_an_unlisted_suite_that_opens_fits_neither(self):
        usable = {0: True, 3: True, 17: True}
        self.assertEqual(bmc.bmc_cipher_readings(self.LAN, usable), {"entry": False, "number": False})

    def test_the_unencrypted_suites(self):
        self.assertEqual(bmc.bmc_cipher_unencrypted(range(20)), [0, 1, 2, 6, 7, 11, 15, 16])


if __name__ == "__main__":
    unittest.main()
