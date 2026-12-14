"""A BMC LAN channel as `ipmitool lan print` reports it, and the settings derived from it.

stdout | bmc_lan                                 -> {ipsrc, ipaddr, netmask, gateway, snmp,
                                                    auth_support: [type, ...],
                                                    auth: {level: [type, ...]} (every level),
                                                    auth_enables: ["0x04", ...] (5 bytes),
                                                    cipher_suites: [id, ...], cipher_privs}
lan | bmc_auth_enables(['md5'])                  -> the 5 bytes of LAN parameter 2 that leave
                                                    only those types at every level ([]: none,
                                                    IPMI 1.5 sessions off)
lan | bmc_cipher_privs([3, 17], 'entry')         -> the 15-character privilege list that
                                                    leaves exactly those suites open (ADMIN),
                                                    a position per list entry or per number
lan | bmc_cipher_reading([3, 17], 'auto')        -> the reading to write the list by: the one
                                                    declared; auto: number where the list is
                                                    already that one, else entry
lan | bmc_cipher_readings({3: true, 2: false})   -> {entry: bool, number: bool}: which
                                                    reading of the privilege list the
                                                    sessions that opened agree with
[0, 2, 3] | bmc_cipher_unencrypted               -> [0, 2]: the suites without encryption
hostvars | bmc_addresses(hosts)                  -> {host: bmc_ipaddr} of the hosts that have one
hostvars | bmc_targets(hosts, user, password)    -> {host: {address, user, password}} of the
                                                    hosts with a bmc_ipaddr: each its own
                                                    bmc_user_name and bmc_password where its
                                                    vars set them, else USER and PASSWORD
hostvars | bmc_has_leg(host)                     -> whether HOST has a leg on the BMC network:
                                                    it declares bmc_mgmt_interface and
                                                    bmc_mgmt_address (roles/bmc mgmt_network)
hostvars | bmc_networks(hosts)                   -> the BMC networks the inventory names: each
                                                    host's bmc_mgmt_address as its network, and
                                                    each bmc_ipaddr outside those as itself

`lan print` is the only readable source of the channel's settings: every change the role
makes is computed from it here, in one place.

Authentication Type Enables (LAN parameter 2, IPMI 2.0 table 23-4) are one byte per
level (callback, user, operator, admin, OEM), one bit per type. They are written whole
(Set LAN Configuration Parameters), the OEM level with the others: `ipmitool lan set <ch>
auth` cannot name it, and compares each level and type with strcasecmp against the rest
of its comma list, so of "callback,user,operator,admin" it sets admin alone and only warns
about the others (ipmitool 1.8.19 to master).

Cipher suite privileges (LAN parameter 24) are 15 levels as `lan print` shows and `lan
set <ch> cipher_privs` writes them (lib/ipmi_lanp.c: character i is nibble i of the
parameter). Which suite a position stands for is read two ways, and firmware differs:
- entry: position i is the i-th suite of the BMC's list (parameter 23). The IPMI 2.0
  specification (rev 1.1, table 23-4) numbers parameter 24's levels "1st ... 16th Cipher
  Suite", as parameter 23 numbers its "Cipher Suite ID entry A" to "entry P"; Intel's BMCs
  (TA-1143 opens suites 3 and 17 with XXaXXXXXXXaXXXX) and other firmware read it so.
- number: position i is suite i. ipmitool's man page ("the first character represents
  cipher suite 0"), FreeIPMI (ipmi-config: "index at [id] not [i]"), OpenBMC (CipherID0
  to 15) and other firmware (Launchpad bug 1916860) read it so; suites past 14 have no
  position.
Only a session tells which one a firmware applies (and an update may change it):
tasks/cipher_check.yml opens one with each listed suite from the management host and
names the reading the result fits (bmc_cipher_readings). With bmc_cipher_index auto
tasks/cipher_settle.yml then writes the list by that one; a host may declare one.
"""

import ipaddress
import re

# The privilege levels `lan set <ch> auth` takes (ipmitool lib/ipmi_lanp.c); lan print
# also shows OEM, which ipmitool cannot set.
AUTH_LEVELS = ("callback", "user", "operator", "admin")
# Bit of each type in a level's byte; "password" is the straight password/key type.
AUTH_BITS = {"none": 0, "md2": 1, "md5": 2, "password": 4, "oem": 5}
PRIVS_LENGTH = 15
# Suites whose confidentiality algorithm is none (IPMI 2.0 rev 1.1, table 22-20; ipmitool
# lanplus.c lanplus_get_requested_ciphers sets IPMI_CRYPT_NONE for the same ones).
UNENCRYPTED_SUITES = (0, 1, 2, 6, 7, 11, 15, 16)
CIPHER_INDEXES = ("entry", "number")


def _field(text, label):
    match = re.search(rf"^{re.escape(label)}\s*:\s*(\S*)", text, re.M)
    return match.group(1) if match else ""


def _auth_byte(types):
    """A level's byte as ipmitool raw takes it ("0x04")."""
    return f"0x{sum(1 << AUTH_BITS[t] for t in types if t in AUTH_BITS):02x}"


def bmc_lan(stdout):
    text = stdout or ""
    found = re.findall(
        r"^(?:Auth Type Enable)?\s*:\s*(Callback|User|Operator|Admin|OEM)\s*:(.*)$", text, re.M
    )
    auth = dict.fromkeys(AUTH_LEVELS + ("oem",), [])
    auth.update({level.lower(): [t.lower() for t in types.split()] for level, types in found})
    suites = _field(text, "RMCP+ Cipher Suites")
    support = re.search(r"^Auth Type Support\s*:(.*)$", text, re.M)
    return {
        "ipsrc": _field(text, "IP Address Source"),
        "ipaddr": _field(text, "IP Address"),
        "netmask": _field(text, "Subnet Mask"),
        "gateway": _field(text, "Default Gateway IP"),
        "snmp": _field(text, "SNMP Community String"),
        "auth_support": [t.lower() for t in support.group(1).split()] if support else [],
        "auth": auth,
        "auth_enables": [_auth_byte(auth[level]) for level in AUTH_LEVELS + ("oem",)],
        "cipher_suites": [int(s) for s in suites.split(",") if s.strip().isdigit()],
        "cipher_privs": _field(text, "Cipher Suite Priv Max"),
    }


def bmc_auth_enables(lan, types):
    """TYPES at every privilege level, the OEM one included; [] enables none."""
    types = [str(t).lower() for t in types or []]
    unknown = sorted(set(types) - set(AUTH_BITS))
    if unknown:
        raise ValueError(f"unknown IPMI 1.5 authentication types {unknown} (known: {list(AUTH_BITS)})")
    missing = sorted(set(types) - set(lan["auth_support"]))
    if missing:
        raise ValueError(
            f"the BMC does not support IPMI 1.5 authentication types {missing} (it supports"
            f" {lan['auth_support']}): set this host's bmc_auth_types to types it supports"
        )
    return [_auth_byte(types)] * (len(AUTH_LEVELS) + 1)


def bmc_cipher_privs(lan, allowed, index="entry"):
    """ADMIN for each suite in ALLOWED, unused (X) for every other position: a position per
    entry of the BMC's list (index entry) or per suite number (index number)."""
    allowed = {int(s) for s in allowed or []}
    suites = lan["cipher_suites"][:PRIVS_LENGTH]
    missing = sorted(allowed - set(suites))
    if missing:
        raise ValueError(
            f"the BMC does not offer cipher suites {missing} (it lists {suites}): its firmware"
            " predates them; update it, or set this host's bmc_cipher_suites to suites it lists"
        )
    if index == "entry":
        return "".join("a" if s in allowed else "X" for s in suites).ljust(PRIVS_LENGTH, "X")
    if index == "number":
        beyond = sorted(s for s in allowed if s >= PRIVS_LENGTH)
        if beyond:
            raise ValueError(
                f"cipher suites {beyond} have no position when the list is read by number"
                f" (positions 0 to {PRIVS_LENGTH - 1}): leave them out of bmc_cipher_suites"
            )
        return "".join("a" if s in allowed else "X" for s in range(PRIVS_LENGTH))
    raise ValueError(f"bmc_cipher_index is auto or one of {list(CIPHER_INDEXES)}, not {index!r}")


def bmc_cipher_reading(lan, allowed, declared="auto"):
    if declared != "auto":
        return declared
    try:
        written = bmc_cipher_privs(lan, allowed, "number")
    except ValueError:  # a suite without a position by number
        return "entry"
    return "number" if lan["cipher_privs"] == written else "entry"


def _open_by(lan, index):
    """{suite: open} as the privilege list says under INDEX, for the suites it places."""
    privs = (lan["cipher_privs"] or "").ljust(PRIVS_LENGTH, "X")
    if index == "entry":
        return {s: privs[i] not in "X" for i, s in enumerate(lan["cipher_suites"][:PRIVS_LENGTH])}
    return {s: privs[s] not in "X" for s in lan["cipher_suites"] if s < PRIVS_LENGTH}


def bmc_cipher_readings(lan, usable):
    """{entry: bool, number: bool}: whether each reading of the privilege list predicts
    every session tried (USABLE: {suite: opened}) on the suites it places; a suite the
    BMC does not list is closed under both."""
    usable = {int(k): bool(v) for k, v in (usable or {}).items()}
    out = {}
    for index in CIPHER_INDEXES:
        said = _open_by(lan, index)
        out[index] = all(
            said[s] == opened if s in said else (s in lan["cipher_suites"] or not opened)
            for s, opened in usable.items()
        )
    return out


def bmc_cipher_unencrypted(suites):
    return sorted({int(s) for s in suites or []} & set(UNENCRYPTED_SUITES))


def bmc_addresses(hostvars, hosts):
    out = {}
    for host in hosts or []:
        host_vars = hostvars[host] if host in hostvars else {}
        address = str(host_vars.get("bmc_ipaddr") or "").strip()
        if address:
            out[host] = str(ipaddress.ip_address(address))
    return out


def bmc_targets(hostvars, hosts, user, password):
    out = {}
    for host, address in bmc_addresses(hostvars, hosts).items():
        host_vars = hostvars[host] if host in hostvars else {}
        out[host] = {
            "address": address,
            "user": str(host_vars.get("bmc_user_name") or user),
            "password": str(host_vars.get("bmc_password") or password),
        }
    return out


def bmc_has_leg(hostvars, host):
    host_vars = hostvars[host] if host in hostvars else {}
    return bool(str(host_vars.get("bmc_mgmt_interface") or "").strip()) and bool(
        str(host_vars.get("bmc_mgmt_address") or "").strip()
    )


def bmc_networks(hostvars, hosts):
    nets, addresses = set(), set()
    for host in hosts or []:
        host_vars = hostvars[host] if host in hostvars else {}
        mgmt = str(host_vars.get("bmc_mgmt_address") or "").strip()
        if mgmt:
            nets.add(ipaddress.ip_network(mgmt, strict=False))
        bmc = str(host_vars.get("bmc_ipaddr") or "").strip()
        if bmc:
            addresses.add(ipaddress.ip_address(bmc))
    nets |= {
        ipaddress.ip_network(a) for a in addresses if not any(a in n for n in nets if n.version == a.version)
    }
    return [str(n) for n in sorted(nets, key=lambda n: (n.version, n))]


class FilterModule:
    def filters(self):
        return {
            "bmc_lan": bmc_lan,
            "bmc_auth_enables": bmc_auth_enables,
            "bmc_cipher_privs": bmc_cipher_privs,
            "bmc_cipher_reading": bmc_cipher_reading,
            "bmc_cipher_readings": bmc_cipher_readings,
            "bmc_cipher_unencrypted": bmc_cipher_unencrypted,
            "bmc_addresses": bmc_addresses,
            "bmc_targets": bmc_targets,
            "bmc_has_leg": bmc_has_leg,
            "bmc_networks": bmc_networks,
        }
